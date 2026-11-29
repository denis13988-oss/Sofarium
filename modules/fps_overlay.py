"""
Счётчик FPS в правом верхнем углу (включается кнопкой «FPS» в главном меню дивана).

Как считаем: каждый кадр игра вызывает Present() у DirectX. Windows сообщает об этом через ETW
(провайдеры Microsoft-Windows-DXGI — DX10/11/12 — и Microsoft-Windows-D3D9), так же делают
PresentMon, Xbox Game Bar и Steam. Мы считаем вызовы по процессам, а показываем FPS окна,
которое сейчас на экране (игра, браузер…).

Чтобы читать эти события без прав администратора, учётка должна быть в группе
«Пользователи журналов производительности» — один раз: tools\\setup_fps.cmd и перезагрузка.

Окошко — обычное окно Windows поверх всего: прозрачное для мыши, не забирает фокус у игры.
В игре в «эксклюзивном полноэкранном» режиме его может быть не видно (почти все игры сейчас
работают в «оконном без рамки» — там видно).
"""
import ctypes
import threading
import time
from collections import deque
from ctypes import wintypes

import psutil

SESSION = "GameMaster FPS"
SETUP_HINT = "Нужно один раз разрешить: на ПК запусти GameMaster\\tools\\setup_fps.cmd и перезагрузи ПК."

advapi32 = ctypes.WinDLL("advapi32")
kernel32 = ctypes.WinDLL("kernel32")
user32 = ctypes.WinDLL("user32")
gdi32 = ctypes.WinDLL("gdi32")

TRACEHANDLE = ctypes.c_uint64
INVALID_PROCESSTRACE_HANDLE = 0xFFFFFFFFFFFFFFFF


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s):
        import uuid
        u = uuid.UUID(s)
        g = cls()
        ctypes.memmove(ctypes.byref(g), u.bytes_le, 16)
        return g


DXGI = GUID.parse("{CA11C036-0102-4A2D-A6AD-F03CFED5D3C9}")
D3D9 = GUID.parse("{783ACA0A-790E-4D7F-8451-AA850511C6B9}")
# (Data1 провайдера, id события) — начало Present()
PRESENT_EVENTS = {(DXGI.Data1, 42), (DXGI.Data1, 55), (D3D9.Data1, 1)}


# ------------------------------------------------------------------ структуры ETW
class WNODE_HEADER(ctypes.Structure):
    _fields_ = [("BufferSize", wintypes.ULONG), ("ProviderId", wintypes.ULONG),
                ("HistoricalContext", ctypes.c_uint64), ("TimeStamp", ctypes.c_int64),
                ("Guid", GUID), ("ClientContext", wintypes.ULONG), ("Flags", wintypes.ULONG)]


class EVENT_TRACE_PROPERTIES(ctypes.Structure):
    _fields_ = [("Wnode", WNODE_HEADER), ("BufferSize", wintypes.ULONG), ("MinimumBuffers", wintypes.ULONG),
                ("MaximumBuffers", wintypes.ULONG), ("MaximumFileSize", wintypes.ULONG),
                ("LogFileMode", wintypes.ULONG), ("FlushTimer", wintypes.ULONG), ("EnableFlags", wintypes.ULONG),
                ("AgeLimit", wintypes.LONG), ("NumberOfBuffers", wintypes.ULONG), ("FreeBuffers", wintypes.ULONG),
                ("EventsLost", wintypes.ULONG), ("BuffersWritten", wintypes.ULONG),
                ("LogBuffersLost", wintypes.ULONG), ("RealTimeBuffersLost", wintypes.ULONG),
                ("LoggerThreadId", wintypes.HANDLE), ("LogFileNameOffset", wintypes.ULONG),
                ("LoggerNameOffset", wintypes.ULONG)]


class _PropsBuf(ctypes.Structure):
    _fields_ = [("p", EVENT_TRACE_PROPERTIES), ("name", ctypes.c_wchar * 256)]


class SYSTEMTIME(ctypes.Structure):
    _fields_ = [(n, wintypes.WORD) for n in ("y", "m", "dow", "d", "h", "mi", "s", "ms")]


class TIME_ZONE_INFORMATION(ctypes.Structure):
    _fields_ = [("Bias", wintypes.LONG), ("StandardName", ctypes.c_wchar * 32), ("StandardDate", SYSTEMTIME),
                ("StandardBias", wintypes.LONG), ("DaylightName", ctypes.c_wchar * 32),
                ("DaylightDate", SYSTEMTIME), ("DaylightBias", wintypes.LONG)]


class TRACE_LOGFILE_HEADER(ctypes.Structure):
    _fields_ = [("BufferSize", wintypes.ULONG), ("Version", wintypes.ULONG), ("ProviderVersion", wintypes.ULONG),
                ("NumberOfProcessors", wintypes.ULONG), ("EndTime", ctypes.c_int64),
                ("TimerResolution", wintypes.ULONG), ("MaximumFileSize", wintypes.ULONG),
                ("LogFileMode", wintypes.ULONG), ("BuffersWritten", wintypes.ULONG), ("LogInstanceGuid", GUID),
                ("LoggerName", ctypes.c_void_p), ("LogFileName", ctypes.c_void_p),
                ("TimeZone", TIME_ZONE_INFORMATION), ("BootTime", ctypes.c_int64), ("PerfFreq", ctypes.c_int64),
                ("StartTime", ctypes.c_int64), ("ReservedFlags", wintypes.ULONG), ("BuffersLost", wintypes.ULONG)]


class EVENT_TRACE_HEADER(ctypes.Structure):
    _fields_ = [("Size", wintypes.USHORT), ("FieldTypeFlags", wintypes.USHORT), ("Version", wintypes.ULONG),
                ("ThreadId", wintypes.ULONG), ("ProcessId", wintypes.ULONG), ("TimeStamp", ctypes.c_int64),
                ("Guid", GUID), ("ProcessorTime", ctypes.c_uint64)]


class EVENT_TRACE(ctypes.Structure):
    _fields_ = [("Header", EVENT_TRACE_HEADER), ("InstanceId", wintypes.ULONG),
                ("ParentInstanceId", wintypes.ULONG), ("ParentGuid", GUID), ("MofData", ctypes.c_void_p),
                ("MofLength", wintypes.ULONG), ("ClientContext", wintypes.ULONG)]


EVENT_RECORD_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.c_void_p)


class EVENT_TRACE_LOGFILEW(ctypes.Structure):
    _fields_ = [("LogFileName", ctypes.c_wchar_p), ("LoggerName", ctypes.c_wchar_p),
                ("CurrentTime", ctypes.c_int64), ("BuffersRead", wintypes.ULONG),
                ("ProcessTraceMode", wintypes.ULONG), ("CurrentEvent", EVENT_TRACE),
                ("LogfileHeader", TRACE_LOGFILE_HEADER), ("BufferCallback", ctypes.c_void_p),
                ("BufferSize", wintypes.ULONG), ("Filled", wintypes.ULONG), ("EventsLost", wintypes.ULONG),
                ("EventRecordCallback", EVENT_RECORD_CALLBACK), ("IsKernelTrace", wintypes.ULONG),
                ("Context", ctypes.c_void_p)]


assert ctypes.sizeof(EVENT_TRACE_PROPERTIES) == 120
assert ctypes.sizeof(EVENT_TRACE_LOGFILEW) == 448

advapi32.StartTraceW.argtypes = (ctypes.POINTER(TRACEHANDLE), wintypes.LPCWSTR, ctypes.c_void_p)
advapi32.StartTraceW.restype = wintypes.ULONG
advapi32.ControlTraceW.argtypes = (TRACEHANDLE, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.ULONG)
advapi32.ControlTraceW.restype = wintypes.ULONG
advapi32.EnableTraceEx2.argtypes = (TRACEHANDLE, ctypes.POINTER(GUID), wintypes.ULONG, ctypes.c_ubyte,
                                    ctypes.c_uint64, ctypes.c_uint64, wintypes.ULONG, ctypes.c_void_p)
advapi32.EnableTraceEx2.restype = wintypes.ULONG
advapi32.OpenTraceW.argtypes = (ctypes.POINTER(EVENT_TRACE_LOGFILEW),)
advapi32.OpenTraceW.restype = TRACEHANDLE
advapi32.ProcessTrace.argtypes = (ctypes.POINTER(TRACEHANDLE), wintypes.ULONG, ctypes.c_void_p, ctypes.c_void_p)
advapi32.ProcessTrace.restype = wintypes.ULONG
advapi32.CloseTrace.argtypes = (TRACEHANDLE,)
advapi32.CloseTrace.restype = wintypes.ULONG


def _qpc():
    v = ctypes.c_int64()
    kernel32.QueryPerformanceCounter(ctypes.byref(v))
    return v.value


def _qpf():
    v = ctypes.c_int64()
    kernel32.QueryPerformanceFrequency(ctypes.byref(v))
    return v.value


def _props():
    b = _PropsBuf()
    p = b.p
    p.Wnode.BufferSize = ctypes.sizeof(b)
    p.Wnode.Flags = 0x00020000            # WNODE_FLAG_TRACED_GUID
    p.Wnode.ClientContext = 1             # время событий — QueryPerformanceCounter
    p.LogFileMode = 0x00000100            # EVENT_TRACE_REAL_TIME_MODE
    p.BufferSize = 64                     # КБ
    p.MinimumBuffers = 4
    p.MaximumBuffers = 32
    p.FlushTimer = 1                      # с — события приходят не реже раза в секунду
    p.LoggerNameOffset = _PropsBuf.name.offset
    return b


def _stop_session():
    b = _props()
    return advapi32.ControlTraceW(0, SESSION, ctypes.byref(b), 1)   # EVENT_TRACE_CONTROL_STOP


class PresentCounter:
    """ETW-сессия реального времени: время каждого Present() по процессам."""

    def __init__(self):
        self.freq = _qpf()
        self.lock = threading.Lock()
        self.ts = {}            # pid -> deque[qpc]
        self.handle = None
        self.session = None
        self._cb = EVENT_RECORD_CALLBACK(self._on_event)
        self._logfile = None
        self.events = 0

    def start(self):
        h = TRACEHANDLE()
        b = _props()
        rc = advapi32.StartTraceW(ctypes.byref(h), SESSION, ctypes.byref(b))
        if rc == 183:                          # ERROR_ALREADY_EXISTS — осталась от прошлого запуска
            _stop_session()
            b = _props()
            rc = advapi32.StartTraceW(ctypes.byref(h), SESSION, ctypes.byref(b))
        if rc == 5:
            raise PermissionError(SETUP_HINT)
        if rc:
            raise OSError(f"StartTrace: ошибка {rc}")
        self.session = h.value
        for g in (DXGI, D3D9):
            rc = advapi32.EnableTraceEx2(self.session, ctypes.byref(g), 1, 5, 0xFFFFFFFFFFFFFFFF, 0, 0, None)
            if rc:
                print(f"[FPS] EnableTrace {g.Data1:08X}: ошибка {rc}")
        lf = EVENT_TRACE_LOGFILEW()
        lf.LoggerName = SESSION
        lf.ProcessTraceMode = 0x00000100 | 0x10000000   # REAL_TIME | EVENT_RECORD
        lf.EventRecordCallback = self._cb
        self._logfile = lf
        th = advapi32.OpenTraceW(ctypes.byref(lf))
        if th == INVALID_PROCESSTRACE_HANDLE:
            err = kernel32.GetLastError()
            self.stop()
            raise PermissionError(SETUP_HINT) if err == 5 else OSError(f"OpenTrace: ошибка {err}")
        self.handle = th
        threading.Thread(target=self._pump, daemon=True, name="fps-etw").start()

    def _pump(self):
        h = TRACEHANDLE(self.handle)
        rc = advapi32.ProcessTrace(ctypes.byref(h), 1, None, None)
        if rc not in (0, 1223):   # 1223 — нас закрыли
            print(f"[FPS] ProcessTrace завершился: {rc}")

    def _on_event(self, rec):
        try:
            pid = ctypes.c_uint32.from_address(rec + 12).value
            d1 = ctypes.c_uint32.from_address(rec + 24).value
            eid = ctypes.c_uint16.from_address(rec + 40).value
            if (d1, eid) not in PRESENT_EVENTS:
                return
            t = ctypes.c_int64.from_address(rec + 16).value
            self.events += 1
            with self.lock:
                q = self.ts.get(pid)
                if q is None:
                    q = self.ts[pid] = deque(maxlen=3000)
                q.append(t)
        except Exception:
            pass

    def rates(self):
        """pid -> FPS за последнюю секунду (только кто рисовал в последние ~2,5 с)."""
        now = _qpc()
        out = {}
        with self.lock:
            for pid in list(self.ts):
                q = self.ts[pid]
                if not q or now - q[-1] > 2.5 * self.freq:
                    del self.ts[pid]
                    continue
                last = q[-1]
                while q and last - q[0] > self.freq:
                    q.popleft()
                n = len(q)
                span = (last - q[0]) / self.freq if n > 1 else 0
                if n >= 2 and span > 0.25:
                    out[pid] = (n - 1) / span
                elif n:
                    out[pid] = float(n)
        return out

    def stop(self):
        if self.handle is not None:
            advapi32.CloseTrace(self.handle)
            self.handle = None
        if self.session is not None:
            _stop_session()
            self.session = None


# ------------------------------------------------------------------ окошко в углу
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL), ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL), ("fIncUpdate", wintypes.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
user32.CreateWindowExW.restype = wintypes.HWND
user32.RegisterClassW.argtypes = (ctypes.POINTER(WNDCLASSW),)
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.UINT)
user32.SetLayeredWindowAttributes.argtypes = (wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD)
user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.BeginPaint.argtypes = (wintypes.HWND, ctypes.POINTER(PAINTSTRUCT))
user32.BeginPaint.restype = wintypes.HDC
user32.EndPaint.argtypes = (wintypes.HWND, ctypes.POINTER(PAINTSTRUCT))
user32.FillRect.argtypes = (wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH)
user32.DrawTextW.argtypes = (wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT),
                             wintypes.UINT)
user32.InvalidateRect.argtypes = (wintypes.HWND, ctypes.c_void_p, wintypes.BOOL)
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.DestroyWindow.argtypes = (wintypes.HWND,)
user32.GetDC.argtypes = (wintypes.HWND,)
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
gdi32.CreateFontW.argtypes = (ctypes.c_int,) * 5 + (wintypes.DWORD,) * 8 + (wintypes.LPCWSTR,)
gdi32.CreateFontW.restype = wintypes.HFONT
gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
gdi32.CreateSolidBrush.argtypes = (wintypes.COLORREF,)
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.SetTextColor.argtypes = (wintypes.HDC, wintypes.COLORREF)
gdi32.SetBkMode.argtypes = (wintypes.HDC, ctypes.c_int)
gdi32.GetTextExtentPoint32W.argtypes = (wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.SIZE))

WM_DESTROY, WM_PAINT, WM_CLOSE, WM_TIMER, WM_NCHITTEST = 0x0002, 0x000F, 0x0010, 0x0113, 0x0084
WS_POPUP = 0x80000000
WS_EX = 0x00000008 | 0x00000020 | 0x00000080 | 0x00080000 | 0x08000000   # TOPMOST TRANSPARENT TOOLWINDOW LAYERED NOACTIVATE
SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0010, 0x0040
HWND_TOPMOST = wintypes.HWND(-1)
CLASS_NAME = "GameMasterFps"


def _rgb(r, g, b):
    return r | (g << 8) | (b << 16)


def _fg_pid():
    h = user32.GetForegroundWindow()
    if not h:
        return 0, 0
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    return h, pid.value


class FpsOverlay:
    def __init__(self):
        self.enabled = False
        self.error = None
        self.counter = None
        self.hwnd = None
        self._thread = None
        self._lock = threading.Lock()
        self._text = "… FPS"
        self._color = _rgb(200, 200, 200)
        self._font = None
        self._font_px = 0
        self._tree = (0, 0.0, [])     # (pid, когда, потомки) — у браузеров рисует дочерний GPU-процесс
        self._proc = WNDPROC(self._wndproc)
        self._bg = gdi32.CreateSolidBrush(_rgb(12, 14, 18))

    # ------------------------------------------------ вкл / выкл
    def set_enabled(self, on: bool):
        """Возвращает None или текст ошибки (например, что нужен разовый setup)."""
        with self._lock:
            if on and not self.enabled:
                c = PresentCounter()
                try:
                    c.start()
                except Exception as e:
                    self.error = str(e)
                    print(f"[FPS] Не запустился: {e}")
                    return self.error
                self.counter, self.enabled, self.error = c, True, None
                self._thread = threading.Thread(target=self._window_loop, daemon=True, name="fps-overlay")
                self._thread.start()
                print("[FPS] Счётчик включён")
            elif not on and self.enabled:
                self.enabled = False
                if self.hwnd:
                    user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
                if self.counter:
                    self.counter.stop()
                    self.counter = None
                print("[FPS] Счётчик выключен")
            return None

    def status(self):
        return {"on": self.enabled, "error": self.error, "text": self._text}

    # ------------------------------------------------ что показывать
    def _measure(self):
        c = self.counter
        if not c:
            return None
        rates = c.rates()
        h, pid = _fg_pid()
        if h == self.hwnd:
            return None
        if pid in rates:
            return rates[pid]
        now = time.time()
        tp, tt, kids = self._tree
        if tp != pid or now - tt > 5:
            try:
                p = psutil.Process(pid)
                kids = [k.pid for k in p.children(recursive=True)]
                if p.name().lower() == "applicationframehost.exe":   # UWP-окно: рисует другой процесс
                    kids = None
            except Exception:
                kids = []
            self._tree = (pid, now, kids)
        if kids is None:
            return max(rates.values()) if rates else None
        vals = [rates[k] for k in kids if k in rates]
        return max(vals) if vals else None

    def _tick(self):
        fps = self._measure()
        if fps is None:
            self._text, self._color = "— FPS", _rgb(150, 156, 166)
        else:
            n = int(round(fps))
            self._text = f"{n} FPS"
            self._color = _rgb(80, 230, 120) if n >= 55 else _rgb(255, 210, 70) if n >= 30 else _rgb(255, 90, 80)
        # монитор, где сейчас окно на экране — в его правый верхний угол
        fg = user32.GetForegroundWindow() or self.hwnd
        mon = user32.MonitorFromWindow(fg, 1)
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return
        r = mi.rcMonitor
        mw, mh = r.right - r.left, r.bottom - r.top
        px = max(20, int(mh * 0.026))
        if px != self._font_px:
            if self._font:
                gdi32.DeleteObject(self._font)
            self._font = gdi32.CreateFontW(-px, 0, 0, 0, 800, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
            self._font_px = px
        dc = user32.GetDC(self.hwnd)
        old = gdi32.SelectObject(dc, self._font)
        sz = wintypes.SIZE()
        gdi32.GetTextExtentPoint32W(dc, "000 FPS", 7, ctypes.byref(sz))
        gdi32.SelectObject(dc, old)
        user32.ReleaseDC(self.hwnd, dc)
        w, h = sz.cx + px, sz.cy + px // 3
        margin = max(10, int(mh * 0.012))
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, r.right - w - margin, r.top + margin, w, h,
                            SWP_NOACTIVATE | SWP_SHOWWINDOW)
        user32.InvalidateRect(self.hwnd, None, True)

    # ------------------------------------------------ окно (свой поток с очередью сообщений)
    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_TIMER:
                if self.enabled:
                    self._tick()
                return 0
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                dc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                rc = wintypes.RECT()
                user32.GetClientRect(hwnd, ctypes.byref(rc))
                user32.FillRect(dc, ctypes.byref(rc), self._bg)
                if self._font:
                    old = gdi32.SelectObject(dc, self._font)
                    gdi32.SetBkMode(dc, 1)
                    gdi32.SetTextColor(dc, self._color)
                    user32.DrawTextW(dc, self._text, -1, ctypes.byref(rc), 0x1 | 0x4 | 0x20)  # CENTER VCENTER SINGLELINE
                    gdi32.SelectObject(dc, old)
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_NCHITTEST:
                return -1        # HTTRANSPARENT — мышь проходит насквозь
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception as e:
            print(f"[FPS] Окно: {e}")
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def _window_loop(self):
        try:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))   # пиксели как есть (4K-телевизор)
        except Exception:
            pass
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = CLASS_NAME
        user32.RegisterClassW(ctypes.byref(wc))    # повторно — просто ошибка «уже есть», это нормально
        hwnd = user32.CreateWindowExW(WS_EX, CLASS_NAME, "GameMaster FPS", WS_POPUP,
                                      0, 0, 10, 10, None, None, hinst, None)
        if not hwnd:
            print(f"[FPS] Окно не создалось: {kernel32.GetLastError()}")
            return
        self.hwnd = hwnd
        user32.SetLayeredWindowAttributes(hwnd, 0, 215, 0x2)      # LWA_ALPHA: чуть прозрачное
        self._tick()
        user32.SetTimer(hwnd, 1, 500, None)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self.hwnd = None
