"""
Прячет курсор мыши ВО ВСЕЙ системе, пока играешь на геймпаде.

Как: временно подменяем стандартные курсоры Windows прозрачной картинкой (SetSystemCursor).
Ничего не сохраняется в настройках — вернуть обычные курсоры можно в любой момент
(SystemParametersInfo SPI_SETCURSORS), и GameMaster делает это:
  • как только мышь двигается (с телефона или настоящая);
  • при старте и при выходе GameMaster (на случай, если он упал с невидимым курсором).
"""
import atexit
import ctypes
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32")
kernel32 = ctypes.WinDLL("kernel32")
user32.CreateCursor.restype = wintypes.HANDLE
user32.CreateCursor.argtypes = (wintypes.HINSTANCE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_void_p, ctypes.c_void_p)
user32.SetSystemCursor.argtypes = (wintypes.HANDLE, wintypes.DWORD)
user32.SystemParametersInfoW.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

SPI_SETCURSORS = 0x0057
# стрелка, I-образный, ожидание, перекрестие, стрелка вверх, размеры, «нельзя», рука, фоновая работа, справка, перо
CURSOR_IDS = (32512, 32513, 32514, 32515, 32516, 32642, 32643, 32644, 32645, 32646, 32648, 32649, 32650, 32651, 32631)

_lock = threading.Lock()
_hidden = False
_and = (ctypes.c_ubyte * 128)(*([0xFF] * 128))   # прозрачный 32x32
_xor = (ctypes.c_ubyte * 128)(*([0x00] * 128))


def hide():
    global _hidden
    with _lock:
        if _hidden:
            return
        hinst = kernel32.GetModuleHandleW(None)
        for cid in CURSOR_IDS:
            blank = user32.CreateCursor(hinst, 0, 0, 32, 32, _and, _xor)
            if blank:
                user32.SetSystemCursor(blank, cid)   # Windows сама освобождает переданный курсор
        _hidden = True


def show():
    global _hidden
    with _lock:
        if not _hidden:
            return
        user32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)
        _hidden = False


def force_restore():
    """Вернуть обычные курсоры безусловно (старт/выход GameMaster)."""
    global _hidden
    with _lock:
        user32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)
        _hidden = False


def is_hidden() -> bool:
    return _hidden


atexit.register(force_restore)


# ---------- «ожидаемые» перемещения курсора самим GameMaster (парковка у края) не считаются движением мыши
_expected = {"pos": None, "until": 0.0}


def expect_position(x: int, y: int, seconds: float = 1.5):
    _expected["pos"] = (x, y)
    _expected["until"] = time.time() + seconds


def is_expected(pos) -> bool:
    return _expected["pos"] == tuple(pos) and time.time() < _expected["until"] + 5
