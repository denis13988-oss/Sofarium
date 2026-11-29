"""
Низкоуровневый ввод Windows через SendInput.

- Мышь: относительное движение, клики, колесо (вертикальное и горизонтальное).
- Клавиатура: виртуальные клавиши, комбинации (Ctrl+C, Alt+Tab, Win+D...),
  и печать любого Unicode-текста (кириллица, эмодзи) напрямую, без буфера обмена
  и независимо от текущей раскладки.

Все функции быстрые (без sleep внутри событий одной операции), поэтому
их можно вызывать прямо из обработчиков WebSocket.
"""
import ctypes
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT

_lock = threading.Lock()


_DEBUG_FLAG = __import__("os").path.join(__import__("os").path.dirname(__import__("os").path.dirname(
    __import__("os").path.dirname(__import__("os").path.abspath(__file__)))), "debug_input.flag")
_dbg = {"t": 0.0, "counts": {}}


_dbg_flag = {"at": 0.0, "on": False}


def _debug_track():
    """Отладка: кто отправляет ввод (включается файлом debug_input.flag в папке GameMaster)."""
    import os, traceback
    # наличие файла проверяем раз в 5 с, а не на каждое движение мыши (их сотни в секунду)
    now = time.time()
    if now - _dbg_flag["at"] > 5:
        _dbg_flag["at"] = now
        _dbg_flag["on"] = os.path.exists(_DEBUG_FLAG)
    if not _dbg_flag["on"]:
        return
    stack = traceback.extract_stack(limit=6)[:-2]
    who = " < ".join(f"{os.path.basename(f.filename)}:{f.name}:{f.lineno}" for f in reversed(stack[-3:]))
    _dbg["counts"][who] = _dbg["counts"].get(who, 0) + 1
    now = time.time()
    if now - _dbg["t"] > 3:
        _dbg["t"] = now
        for k, v in sorted(_dbg["counts"].items(), key=lambda kv: -kv[1])[:5]:
            print(f"[InputDebug] {v}x  {k}")
        _dbg["counts"].clear()


def _send(inputs):
    if not inputs:
        return 0
    _debug_track()
    arr = (INPUT * len(inputs))(*inputs)
    with _lock:
        return user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags, dx=0, dy=0, data=0):
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx, dy, ctypes.c_uint32(data).value, flags, 0, 0)
    return inp


def _key(vk=0, scan=0, flags=0):
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return inp


# ---------------------------------------------------------------- Мышь

_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}
_held = set()
_acc_x = 0.0
_acc_y = 0.0
_acc_wheel = 0.0
_acc_hwheel = 0.0


def mouse_move(dx: float, dy: float):
    """Относительное движение с накоплением дробных долей (плавность на малых скоростях)."""
    global _acc_x, _acc_y
    # одно «бесконечное» или нечисловое значение от клиента раньше навсегда ломало движение мыши (до перезапуска)
    try:
        dx, dy = float(dx), float(dy)
    except (TypeError, ValueError):
        return
    if dx != dx or dy != dy:                 # NaN
        return
    dx, dy = max(-3000.0, min(3000.0, dx)), max(-3000.0, min(3000.0, dy))
    _acc_x += dx
    _acc_y += dy
    ix, iy = int(_acc_x), int(_acc_y)
    if ix or iy:
        _acc_x -= ix
        _acc_y -= iy
        _send([_mouse(MOUSEEVENTF_MOVE, ix, iy)])


def mouse_click(button: str = "left", count: int = 1):
    down, up = _BUTTONS.get(button, _BUTTONS["left"])
    for i in range(max(1, count)):
        _send([_mouse(down), _mouse(up)])
        if i + 1 < count:
            time.sleep(0.04)


def mouse_down(button: str = "left"):
    if button in _BUTTONS and button not in _held:
        _held.add(button)
        _send([_mouse(_BUTTONS[button][0])])


def mouse_up(button: str = "left"):
    if button in _held:
        _held.discard(button)
        _send([_mouse(_BUTTONS[button][1])])


def release_all():
    """
    Отпускает ТОЛЬКО реально зажатые через пульт кнопки.
    Лишний LEFTUP без нажатия Windows воспринимает как клик под курсором.
    """
    for b in list(_held):
        mouse_up(b)


def is_held(button: str) -> bool:
    return button in _held


def mouse_wheel(delta: float, horizontal: bool = False):
    """delta в единицах Windows (120 = один щелчок колеса). Копит дробные значения."""
    global _acc_wheel, _acc_hwheel
    try:
        delta = float(delta)
    except (TypeError, ValueError):
        return
    if delta != delta:
        return
    delta = max(-12000.0, min(12000.0, delta))
    if horizontal:
        _acc_hwheel += delta
        val = int(_acc_hwheel)
        if val:
            _acc_hwheel -= val
            _send([_mouse(MOUSEEVENTF_HWHEEL, data=val)])
    else:
        _acc_wheel += delta
        val = int(_acc_wheel)
        if val:
            _acc_wheel -= val
            _send([_mouse(MOUSEEVENTF_WHEEL, data=val)])


# ---------------------------------------------------------------- Клавиатура

VK = {
    "backspace": 0x08, "back": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12, "pause": 0x13,
    "capslock": 0x14, "escape": 0x1B, "esc": 0x1B, "space": 0x20,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "apps": 0x5D, "menu": 0x5D,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "medianext": 0xB0, "mediaprev": 0xB1, "mediastop": 0xB2, "mediaplaypause": 0xB3,
}
for _i in range(1, 13):
    VK[f"f{_i}"] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK[_c] = ord(_c.upper())
for _d in "0123456789":
    VK[_d] = ord(_d)

# Клавиши, которым нужен флаг EXTENDEDKEY (стрелки, навигация, правые модификаторы...)
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
             0x5B, 0x5D, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}


def _vk_events(vk: int, up: bool):
    flags = KEYEVENTF_KEYUP if up else 0
    if vk in _EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = user32.MapVirtualKeyW(vk, 0) & 0xFF
    return _key(vk=vk, scan=scan, flags=flags)


def resolve_key(name: str):
    if not name:
        return None
    n = name.strip().lower()
    return VK.get(n)


def press_key(name_or_vk, repeat: int = 1) -> bool:
    vk = name_or_vk if isinstance(name_or_vk, int) else resolve_key(name_or_vk)
    if not vk:
        return False
    events = []
    for _ in range(max(1, min(int(repeat), 500))):
        events.append(_vk_events(vk, False))
        events.append(_vk_events(vk, True))
    _send(events)
    return True


def press_combo(keys) -> bool:
    """Комбинация клавиш: ["ctrl", "c"], "alt+tab", ["win", "d"] ..."""
    if isinstance(keys, str):
        keys = [k for k in keys.replace(" ", "").split("+") if k]
    vks = [resolve_key(k) for k in keys]
    if not vks or any(v is None for v in vks):
        return False
    down = [_vk_events(v, False) for v in vks]
    up = [_vk_events(v, True) for v in reversed(vks)]
    _send(down)
    time.sleep(0.02)
    _send(up)
    return True


def type_unicode(text: str):
    """
    Печатает текст как Unicode-символы (VK_PACKET).
    Переводы строк превращаются в Enter, табуляция — в Tab.
    """
    if not text:
        return
    events = []

    def flush():
        if events:
            _send(events)
            events.clear()

    raw = text.encode("utf-16-le")
    units = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
    for u in units:
        if u == 0x0A:  # \n
            events.append(_vk_events(0x0D, False))
            events.append(_vk_events(0x0D, True))
            continue
        if u == 0x0D:  # \r — пропускаем (\r\n -> один Enter)
            continue
        if u == 0x09:
            events.append(_vk_events(0x09, False))
            events.append(_vk_events(0x09, True))
            continue
        events.append(_key(scan=u, flags=KEYEVENTF_UNICODE))
        events.append(_key(scan=u, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        # Обычный текст уходит одной пачкой (мгновенно); очень длинный — частями, чтобы приложение успевало
        if len(events) >= 800:
            flush()
            time.sleep(0.004)
    flush()


def live_edit(back: int = 0, text: str = "", left: int = 0):
    """
    Применяет правку от «живой клавиатуры» телефона:
    left  — на сколько символов курсор стоит левее конца набранного текста
            (правка в середине строки),
    back  — сколько символов стереть Backspace'ом,
    text  — что напечатать на их место.
    """
    left = max(0, min(int(left), 2000))
    back = max(0, min(int(back), 2000))
    if left:
        press_key("left", left)
    if back:
        press_key("backspace", back)
    if text:
        from modules.actions import clip
        clip.insert_text(text)      # слово целиком — сразу, без «печатания по буквам»
    if left:
        press_key("right", left)
