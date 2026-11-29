"""Мгновенный ввод текста: слово или фраза появляется целиком, а не по буквам.

Текст кладётся в буфер обмена и вставляется Ctrl+V, после чего прежнее содержимое буфера возвращается.
В журнал буфера (Win+V) и облачный буфер наш текст не попадает.
Где вставка не годится (игры, консоль, удалённый стол) или буфер нельзя сохранить без потерь — печатаем как раньше.
"""
import ctypes
import os
import threading
import time
from ctypes import wintypes

from modules.actions import winput

u = ctypes.WinDLL("user32", use_last_error=True)
k = ctypes.WinDLL("kernel32", use_last_error=True)
_P, _H = ctypes.c_void_p, wintypes.HANDLE
for _f, _res, _args in (
        (u.OpenClipboard, wintypes.BOOL, [wintypes.HWND]), (u.CloseClipboard, wintypes.BOOL, []),
        (u.EmptyClipboard, wintypes.BOOL, []), (u.EnumClipboardFormats, wintypes.UINT, [wintypes.UINT]),
        (u.GetClipboardData, _H, [wintypes.UINT]), (u.SetClipboardData, _H, [wintypes.UINT, _H]),
        (u.GetClipboardOwner, wintypes.HWND, []), (u.GetClipboardSequenceNumber, wintypes.DWORD, []),
        (u.GetClipboardFormatNameW, ctypes.c_int, [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]),
        (u.RegisterClipboardFormatW, wintypes.UINT, [wintypes.LPCWSTR]), (u.GetForegroundWindow, wintypes.HWND, []),
        (u.GetClassNameW, ctypes.c_int, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]),
        (u.GetWindowThreadProcessId, wintypes.DWORD, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]),
        (u.SendMessageTimeoutW, ctypes.c_ssize_t, [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
                                                   wintypes.UINT, wintypes.UINT, _P]),
        (k.GlobalAlloc, _H, [wintypes.UINT, ctypes.c_size_t]), (k.GlobalFree, _H, [_H]), (k.GlobalLock, _P, [_H]),
        (k.GlobalUnlock, wintypes.BOOL, [_H]), (k.GlobalSize, ctypes.c_size_t, [_H]),
        (k.OpenProcess, _H, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]), (k.CloseHandle, wintypes.BOOL, [_H]),
        (k.QueryFullProcessImageNameW, wintypes.BOOL, [_H, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)])):
    _f.restype, _f.argtypes = _res, _args

CF_UNICODETEXT = 13
MIN_LEN = 4                       # короче — одной пачкой нажатий: и так мгновенно
MAX_KEEP = 16 * 1024 * 1024       # больше не копируем: буфер важнее скорости
SKIP_IDS = {1, 2, 3, 7, 9, 14, 16}   # GDI-объекты и то, что Windows пересоздаст сама из Unicode-текста / DIB
SKIP_NAMES = {"dataobject", "ole private data"}
LOSSY_NAMES = {"filecontents", "filegroupdescriptorw", "filegroupdescriptor", "embed source", "embedded object", "link source"}
TYPE_CLASSES = {"consolewindowclass", "cascadia_hosting_window_class", "tscshellcontainerclass", "putty", "vmwareunity"}
GAME_PATHS = ("\\steamapps\\common\\", "\\xboxgames\\", "\\epic games\\", "\\call of duty", "\\ea games\\", "\\ubisoft game launcher\\games\\")
NO_HISTORY = ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")

_lock = threading.RLock()
_saved = None                     # содержимое буфера до нашей вставки
_our_seq = 0
_timer = None


def _open() -> bool:
    for _ in range(10):
        if u.OpenClipboard(None):
            return True
        time.sleep(0.01)
    return False


def _put(fmt: int, data: bytes):
    h = k.GlobalAlloc(0x0002, max(1, len(data)))
    if not h:
        return False
    p = k.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    k.GlobalUnlock(h)
    if not u.SetClipboardData(fmt, h):
        k.GlobalFree(h)
        return False
    return True


def _owner_alive() -> bool:
    """Владелец буфера отвечает? Если он завис или заморожен («Всё для игры»), чтение буфера повисло бы вместе с ним."""
    w = u.GetClipboardOwner()
    if not w:
        return True
    return bool(u.SendMessageTimeoutW(w, 0, 0, 0, 0x0002, 150, ctypes.byref(ctypes.c_size_t())))


def _snapshot():
    """[(формат, байты)] или None, если сохранить без потерь нельзя. Буфер должен быть открыт."""
    out, total, fmt, seen_gdi, seen_mem = [], 0, 0, False, False
    while True:
        fmt = u.EnumClipboardFormats(fmt)
        if not fmt:
            break
        if fmt in SKIP_IDS or 0x80 <= fmt <= 0x8E or 0x200 <= fmt <= 0x3FF:
            seen_gdi = seen_gdi or fmt in (2, 3, 14)
            continue
        if fmt >= 0xC000:
            b = ctypes.create_unicode_buffer(128)
            u.GetClipboardFormatNameW(fmt, b, 128)
            n = b.value.lower()
            if n in SKIP_NAMES:
                continue
            if n in LOSSY_NAMES:
                return None
        h = u.GetClipboardData(fmt)
        size = k.GlobalSize(h) if h else 0
        if not size:
            continue
        total += size
        if total > MAX_KEEP:
            return None
        p = k.GlobalLock(h)
        if not p:
            continue
        try:
            out.append((fmt, ctypes.string_at(p, size)))
        finally:
            k.GlobalUnlock(h)
        seen_mem = True
    return None if seen_gdi and not seen_mem else out


def _front():
    """(класс окна, путь программы) у активного окна."""
    w = u.GetForegroundWindow()
    cls = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(w, cls, 128)
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(w, ctypes.byref(pid))
    path = ""
    h = k.OpenProcess(0x1000, False, pid.value)
    if h:
        b, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if k.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(n)):
            path = b.value
        k.CloseHandle(h)
    return cls.value.lower(), path.lower(), pid.value


def _paste_ok() -> bool:
    cls, path, pid = _front()
    if cls in TYPE_CLASSES or any(p in path for p in GAME_PATHS) or "virtualbox" in os.path.basename(path):
        return False
    try:
        from modules import now_playing
        g = now_playing._cache.get("game")           # без перебора процессов: последняя известная игра
        if g and pid in g.get("pids", ()):
            return False
    except Exception:
        pass
    return True


def restore():
    """Вернуть прежний буфер сейчас (если его за это время не поменял кто-то другой)."""
    global _saved, _timer
    with _lock:
        if _timer:
            _timer.cancel()
            _timer = None
        saved, _saved = _saved, None
        if saved is None or u.GetClipboardSequenceNumber() != _our_seq or not _open():
            return
        try:
            u.EmptyClipboard()
            for fmt, data in saved:
                _put(fmt, data)
        finally:
            u.CloseClipboard()


def _try_paste(text: str) -> bool:
    global _saved, _our_seq, _timer
    with _lock:
        if _timer:
            _timer.cancel()
            _timer = None
        if not _owner_alive() or not _open():
            restore()
            return False
        try:
            # предыдущая вставка ещё не вернула буфер — храним то, что было ДО неё
            if _saved is None or u.GetClipboardSequenceNumber() != _our_seq:
                snap = _snapshot()
                if snap is None:
                    _saved = None
                    return False
                _saved = snap
            u.EmptyClipboard()
            if not _put(CF_UNICODETEXT, text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le") + b"\0\0"):
                for fmt, data in _saved:
                    _put(fmt, data)
                _saved = None
                return False
            for name in NO_HISTORY:
                _put(u.RegisterClipboardFormatW(name), b"\0\0\0\0")
        finally:
            u.CloseClipboard()
        _our_seq = u.GetClipboardSequenceNumber()
        winput.press_combo(["ctrl", "v"])
        time.sleep(0.06)                              # программа успевает забрать текст
        _timer = threading.Timer(0.7, restore)
        _timer.daemon = True
        _timer.start()
        return True


def insert_text(text: str):
    """Напечатать текст: длинный — вставкой целиком, короткий — одной пачкой нажатий."""
    if not text:
        return
    if len(text) >= MIN_LEN:
        try:
            if _paste_ok() and _try_paste(text):
                return
        except Exception as e:
            print(f"[Text] вставка не вышла, печатаю: {e}")
    winput.type_unicode(text)
