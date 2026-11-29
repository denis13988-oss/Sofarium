"""Процесс-фильтр мыши для «мышь не сбивает геймпад в играх» (запускает modules/mouse_guard.py).
Ничего не делает, кроме перехвата мыши: байт в общей памяти «GameMasterMouseGuard» = 1 → движения и колёсико
физической мыши в игру не пропускаем; клик или заметное движение — мышь сразу работает 20 с.
Сам завершается, когда закрывается сервер GameMaster (pid в аргументе)."""
import ctypes
import mmap
import sys
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_MOUSE_LL = 14
WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x0200, 0x020A, 0x020E
CLICKS = {0x0201, 0x0204, 0x0207, 0x020B}
LLMHF_INJECTED = 0x01
UNLOCK_FOR = 20.0
INTENT_PX = 600


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = ctypes.c_ssize_t
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)

mem = mmap.mmap(-1, 1, tagname="GameMasterMouseGuard")
state = {"unlock": 0.0, "last": None, "moved": []}
hook = None


def proc(code, wparam, lparam):
    try:
        if code == 0 and mem[0]:
            ms = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if not ms.flags & LLMHF_INJECTED:          # «мышь» с телефона и программы — не трогаем
                now = time.monotonic()
                if wparam in CLICKS:
                    state["unlock"] = now + UNLOCK_FOR    # кликнул — взял мышь всерьёз
                elif wparam == WM_MOUSEMOVE:
                    pt = (ms.pt.x, ms.pt.y)
                    last = state["last"]
                    if last is not None:
                        d = abs(pt[0] - last[0]) + abs(pt[1] - last[1])
                        mv = [(t, p) for t, p in state["moved"] if now - t < 1.0]
                        mv.append((now, d))
                        state["moved"] = mv
                        if sum(p for _, p in mv) > INTENT_PX:
                            state["unlock"] = now + UNLOCK_FOR
                            state["moved"] = []
                    state["last"] = pt
                    if now >= state["unlock"]:
                        return 1
                elif wparam in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL) and now >= state["unlock"]:
                    return 1
        else:
            state["last"] = None
    except Exception:
        pass
    return user32.CallNextHookEx(hook, code, wparam, lparam)


_proc = HOOKPROC(proc)


def parent_watch(pid):
    SYNCHRONIZE = 0x00100000
    h = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if h:
        kernel32.WaitForSingleObject(h, 0xFFFFFFFF)
    mem[0] = 0
    # сервер могли «убить» из диспетчера задач, пока курсор был спрятан — возвращаем обычные курсоры Windows,
    # иначе стрелка оставалась бы невидимой до перезагрузки
    try:
        user32.SystemParametersInfoW(0x0057, 0, None, 0)      # SPI_SETCURSORS
    except Exception:
        pass
    # и размораживаем программы, если сервер упал посреди игры в режиме «всё для игры»
    try:
        import os
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from modules import game_focus
        game_focus.thaw_from_state("сервер GameMaster остановлен")
    except Exception:
        pass
    kernel32.ExitProcess(0)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        threading.Thread(target=parent_watch, args=(int(sys.argv[1]),), daemon=True).start()
    hook = user32.SetWindowsHookExW(WH_MOUSE_LL, _proc, kernel32.GetModuleHandleW(None), 0)
    if not hook:
        sys.exit(1)
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
