"""
Работа с окнами Windows для «режима Диван»:
- список открытых окон и переключение между ними;
- поиск всплывших диалогов/ошибок и нажатие в них OK;
- принудительное закрытие зависшей игры;
- питание ПК (сон, выключение, перезагрузка, блокировка).
"""
import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes

from modules.actions import winput

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = (WNDENUMPROC, wintypes.LPARAM)
user32.EnumChildWindows.argtypes = (wintypes.HWND, WNDENUMPROC, wintypes.LPARAM)
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsWindow.argtypes = (wintypes.HWND,)
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetWindow.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.BringWindowToTop.argtypes = (wintypes.HWND,)
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowLongW.restype = ctypes.c_long
user32.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                       wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD))
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
dwmapi.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)

GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WM_CLOSE = 0x0010
WM_GETTEXT = 0x000D
SW_RESTORE = 9
SW_SHOW = 5
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# Процессы, которые никогда нельзя «убивать» с телефона
PROTECTED_EXE = {"explorer.exe", "python.exe", "pythonw.exe", "dwm.exe", "csrss.exe",
                 "winlogon.exe", "svchost.exe", "searchhost.exe", "startmenuexperiencehost.exe",
                 "shellexperiencehost.exe", "textinputhost.exe", "lockapp.exe", "steam.exe",
                 "steamwebhelper.exe", "taskmgr.exe", "applicationframehost.exe"}

DIALOG_CLASSES = {"#32770"}


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _exe(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def _is_cloaked(hwnd) -> bool:
    val = ctypes.c_int(0)
    try:
        dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        return False
    return val.value != 0


def _enum_top_windows():
    result = []

    def cb(hwnd, _):
        result.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return result


def _is_app_window(hwnd) -> bool:
    if not user32.IsWindowVisible(hwnd) or _is_cloaked(hwnd):
        return False
    if user32.GetWindow(hwnd, GW_OWNER):
        return False
    if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
        return False
    title = _title(hwnd)
    if not title or title in ("Program Manager",):
        return False
    return True


def list_windows():
    """Окна в порядке Z (верхнее первым)."""
    fg = user32.GetForegroundWindow()
    out = []
    for hwnd in _enum_top_windows():
        if not _is_app_window(hwnd):
            continue
        pid = _pid(hwnd)
        out.append({
            "id": int(hwnd),
            "title": _title(hwnd),
            "exe": _exe(pid),
            "active": hwnd == fg,
        })
    return out


def focus_window(hwnd, allow_input: bool = True) -> bool:
    """
    Надёжно выводит окно на передний план. Обычный SetForegroundWindow из фонового
    процесса Windows часто блокирует, поэтому цепляемся к потоку активного окна.
    allow_input=False — без запасного нажатия Alt (для окон игр: игра увидела бы клавиатуру
    и переключилась бы с геймпада на мышь/клавиатуру — например, Call of Duty выключает автодоводку).
    """
    hwnd = wintypes.HWND(int(hwnd))
    if not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, SW_SHOW)

    fg = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    if fg_tid and fg_tid != cur_tid:
        attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)

    if user32.GetForegroundWindow() != hwnd.value and allow_input:
        # Запасной трюк: короткое нажатие Alt снимает блокировку смены фокуса
        winput.press_key("alt")
        user32.SetForegroundWindow(hwnd)
    time.sleep(0.05)
    return user32.GetForegroundWindow() == hwnd.value


def find_window(keywords, exact_class=None, include_hidden=False):
    """include_hidden=True — искать и среди спрятанных окон (например, XBOX mode прячет все окна)."""
    kws = [k.lower() for k in keywords]
    for hwnd in _enum_top_windows():
        if not include_hidden and (not user32.IsWindowVisible(hwnd) or _is_cloaked(hwnd)):
            continue
        if exact_class and _class(hwnd) != exact_class:
            continue
        t = _title(hwnd).lower()
        if t and any(k in t for k in kws):
            return hwnd
    return None


def close_window_by_id(hwnd) -> bool:
    hwnd = wintypes.HWND(int(hwnd))
    if not user32.IsWindow(hwnd):
        return False
    return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))


def _kill_pid(pid: int, exe: str):
    if not pid or exe.lower() in PROTECTED_EXE or pid == os.getpid():
        return False, f"Процесс {exe or pid} защищён, не трогаю."
    r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode == 0:
        return True, f"Закрыл {exe} принудительно."
    return False, f"Не удалось завершить {exe}: {(r.stderr or r.stdout).strip()}"


def kill_window_process(hwnd):
    hwnd = wintypes.HWND(int(hwnd))
    if not user32.IsWindow(hwnd):
        return False, "Окно уже закрыто."
    pid = _pid(hwnd)
    return _kill_pid(pid, _exe(pid))


def kill_foreground():
    fg = user32.GetForegroundWindow()
    if not fg:
        return False, "Нет активного окна."
    pid = _pid(fg)
    exe = _exe(pid)
    return _kill_pid(pid, exe)


def _dialog_text(hwnd) -> str:
    texts = []

    def cb(child, _):
        if _class(child) == "Static":
            t = _title(child).strip()
            if t:
                texts.append(t)
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    return " ".join(texts)[:300]


def find_dialogs():
    """Стандартные диалоги Windows (MessageBox, ошибки игр, 'Программа не отвечает'...)."""
    out = []
    for hwnd in _enum_top_windows():
        if not user32.IsWindowVisible(hwnd) or _is_cloaked(hwnd):
            continue
        cls = _class(hwnd)
        title = _title(hwnd)
        if cls in DIALOG_CLASSES or (cls == "Ghost" and title):
            pid = _pid(hwnd)
            out.append({
                "id": int(hwnd),
                "title": title,
                "text": _dialog_text(hwnd),
                "exe": _exe(pid),
                "class": cls,
            })
    return out


def dismiss_dialog(key: str = "enter"):
    """
    Находит верхний всплывший диалог, активирует его и нажимает кнопку по умолчанию (Enter = OK).
    Если стандартных диалогов нет — нажимает клавишу в активном окне.
    """
    dialogs = find_dialogs()
    if dialogs:
        d = dialogs[0]
        focus_window(d["id"])
        time.sleep(0.05)
        winput.press_key(key)
        name = d["title"] or d["exe"] or "диалог"
        extra = f" ({d['text'][:80]})" if d["text"] else ""
        return True, f"Нажал OK в окне «{name}»{extra}."
    winput.press_key(key)
    return False, "Всплывающих ошибок не найдено — нажал Enter в активном окне."


# ------------------------------------------------------------------ Steam / Диван

def focus_steam_big_picture() -> bool:
    hwnd = find_window(["big picture", "steam big picture mode"])
    if hwnd:
        return focus_window(hwnd)
    return False


def wait_and_focus_big_picture(timeout: float = 30.0):
    """В фоне ждёт появления окна Big Picture и выводит его на передний план."""
    def worker():
        end = time.time() + timeout
        while time.time() < end:
            if focus_steam_big_picture():
                return
            time.sleep(1.0)
    threading.Thread(target=worker, daemon=True).start()


# ------------------------------------------------------------------ Питание

def power_action(action: str):
    flags = subprocess.CREATE_NO_WINDOW
    if action == "sleep":
        # SetSuspendState(hibernate=False) — обычный сон
        threading.Timer(1.0, lambda: ctypes.WinDLL("powrprof").SetSuspendState(False, False, False)).start()
        return True, "Отправляю ПК в сон..."
    if action == "shutdown":
        subprocess.run(["shutdown", "/s", "/t", "15"], creationflags=flags)
        return True, "ПК выключится через 15 секунд. «Отмена» — отменить."
    if action == "reboot":
        subprocess.run(["shutdown", "/r", "/t", "15"], creationflags=flags)
        return True, "ПК перезагрузится через 15 секунд. «Отмена» — отменить."
    if action == "cancel":
        subprocess.run(["shutdown", "/a"], creationflags=flags)
        return True, "Выключение отменено."
    if action == "lock":
        user32.LockWorkStation()
        return True, "ПК заблокирован."
    if action == "display_off":
        from modules.couch_auto import display_off
        threading.Thread(target=display_off, daemon=True).start()
        return True, "Экран погашен. Включи геймпад или двинь мышкой — проснётся."
    return False, "Неизвестное действие."
