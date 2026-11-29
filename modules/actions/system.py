import os
import re
import subprocess
import ctypes
from ctypes import wintypes
import time
from typing import Tuple, List, Optional

# Windows virtual keys
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_SPACE = 0x20
VK_F = 0x46
VK_W = 0x57
VK_F4 = 0x73
VK_F11 = 0x7A
VK_K = 0x4B      # Play / Pause on YouTube
VK_J = 0x4A      # Rewind 10s on YouTube
VK_L = 0x4C      # Fast-forward 10s on YouTube
VK_N = 0x4E      # Next video (Shift+N)
VK_SHIFT = 0x10
VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_V = 0x56

# Mouse event constants
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.SetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

from modules.actions import winput

# ------------------------------------------------------------------ Мышь
# Обёртки над winput (SendInput) — старые имена сохранены для router.py

def move_mouse_relative(dx: float, dy: float):
    winput.mouse_move(dx, dy)

def mouse_click_left():
    winput.mouse_click("left")

def mouse_click_right():
    winput.mouse_click("right")

def mouse_double_click():
    winput.mouse_click("left", count=2)

def mouse_down(button: str = "left"):
    winput.mouse_down(button)

def mouse_up(button: str = "left"):
    winput.mouse_up(button)

def release_all_mouse_buttons():
    """
    Отпускает только реально зажатые через пульт кнопки
    (одиночный LEFTUP без нажатия Windows считает кликом).
    """
    try:
        winput.release_all()
    except Exception:
        pass

def mouse_scroll(steps: float = 0, delta: float = 0, horizontal: bool = False):
    """Скролл колесом: вверх > 0, вниз < 0. delta — в единицах Windows (120 = щелчок)."""
    val = delta if delta else steps * 120
    winput.mouse_wheel(val, horizontal=horizontal)

# ------------------------------------------------------------------ Клавиатура

def _send_key(vk_code):
    winput.press_key(vk_code)

def set_clipboard_text(text: str) -> bool:
    """
    Помещает текст в буфер обмена Windows в формате Unicode.
    """
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        user32.EmptyClipboard()
        encoded = text.encode("utf-16le") + b"\x00\x00"
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not h_mem:
            return False
        p_mem = kernel32.GlobalLock(h_mem)
        ctypes.memmove(p_mem, encoded, len(encoded))
        kernel32.GlobalUnlock(h_mem)
        user32.SetClipboardData(CF_UNICODETEXT, h_mem)
        return True
    except Exception:
        return False
    finally:
        user32.CloseClipboard()

def paste_text(text: str, press_enter_after: bool = False):
    """Вставка через буфер обмена + Ctrl+V (для очень длинных текстов)."""
    if text and set_clipboard_text(text):
        time.sleep(0.03)
        winput.press_combo(["ctrl", "v"])
    if press_enter_after:
        time.sleep(0.05)
        winput.press_key("enter")

def type_text_to_screen(text: str, press_enter_after: bool = False):
    """
    Печатает текст в активное окно (браузер, Steam, Telegram, игры...).
    Использует Unicode-ввод SendInput: работает с кириллицей при любой раскладке
    и НЕ портит буфер обмена. Очень длинный текст вставляется через буфер.
    """
    if text:
        from modules.actions import clip
        clip.insert_text(text)
    if press_enter_after:
        time.sleep(0.02)
        winput.press_key("enter")

def press_special_key(key_name: str) -> bool:
    """
    Нажимает служебную клавишу (enter, backspace, tab, escape, f5, стрелки...)
    или комбинацию через '+' (ctrl+c, alt+tab, win+d).
    """
    if not key_name:
        return False
    key_name = key_name.strip().lower()
    if "+" in key_name and len(key_name) > 1:
        return winput.press_combo(key_name)
    return winput.press_key(key_name)
def volume_up(steps: int = 5, user_name: str = "") -> str:
    for _ in range(steps):
        _send_key(VK_VOLUME_UP)
    return f"Прибавил громкость, {user_name}."

def volume_down(steps: int = 5, user_name: str = "") -> str:
    for _ in range(steps):
        _send_key(VK_VOLUME_DOWN)
    return f"Убавил громкость, {user_name}."

def volume_mute(user_name: str = "") -> str:
    _send_key(VK_VOLUME_MUTE)
    return f"Переключил звук, {user_name}."

def toggle_fullscreen(user_name: str = "") -> str:
    """
    Переключает полный экран (в YouTube и видеоплеерах клавиша 'F').
    """
    _send_key(VK_F)
    return f"Полный экран переключен, {user_name}."

def click_current_target(user_name: str = "") -> str:
    """
    Производит надежный клик левой кнопкой мыши в текущей позиции курсора:
    находит окно под курсором, активирует его и делает клик.
    Позволяет пользователю навести мышь на видео или фильм и сказать "Хал, выбери это видео".
    """
    try:
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        hwnd = user32.WindowFromPoint(pt)
        if hwnd:
            root_hwnd = user32.GetAncestor(hwnd, 2)  # GA_ROOT = 2
            target = root_hwnd if root_hwnd else hwnd
            user32.SetForegroundWindow(target)
            time.sleep(0.04)

        winput.mouse_click("left")
        return f"Открываю выбранное, {user_name}."
    except Exception as e:
        return f"Не удалось выполнить выбор: {e}"

def close_tab(user_name: str = "") -> str:
    """
    Закрывает активную вкладку (Ctrl + W).
    """
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_W, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_W, 0, 2, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_CONTROL, 0, 2, 0)
    return f"Вкладка закрыта, {user_name}."

def close_window(user_name: str = "") -> str:
    """
    Закрывает активное окно (Alt + F4).
    """
    user32.keybd_event(VK_MENU, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_F4, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_F4, 0, 2, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_MENU, 0, 2, 0)
    return f"Окно закрыто, {user_name}."

def find_and_activate_window(keywords: list) -> bool:
    """
    Находит окно, содержащее любое из ключевых слов, разворачивает его и переводит на передний план.
    """
    found_hwnd = []

    def enum_cb(hwnd, extra):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buff = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buff, length + 1)
                title = buff.value.lower()
                for kw in keywords:
                    if kw.lower() in title:
                        found_hwnd.append(hwnd)
                        break
        return True

    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

    if found_hwnd:
        target_hwnd = found_hwnd[0]
        user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(target_hwnd)
        time.sleep(0.1)
        return True
    return False

def close_target_tab(keywords: list, user_name: str = "") -> str:
    """
    Находит окно/вкладку с заданным именем (YouTube и т.д.) и закрывает её через Ctrl+W.
    """
    activated = find_and_activate_window(keywords)
    close_tab(user_name=user_name)
    name = keywords[0].capitalize()
    return f"{name} закрыт, {user_name}." if activated else f"Закрыл текущую вкладку, {user_name}."

def close_youtube(user_name: str = "") -> str:
    return close_target_tab(["youtube", "ютуб", "тюп"], user_name=user_name)

def close_browser(user_name: str = "") -> str:
    """
    Находит окно браузера (Firefox, Edge, Chrome и т.д.) и закрывает его.
    """
    found = find_and_activate_window(["firefox", "mozilla", "edge", "chrome", "браузер", "browser"])
    if found:
        close_window(user_name=user_name)
        return f"Браузер закрыт, {user_name}."
    else:
        close_window(user_name=user_name)
        return f"Окно закрыто, {user_name}."

def close_steam(user_name: str = "") -> str:
    """
    Закрывает Steam или выходит из режима Big Picture.
    """
    try:
        steam_window_found = find_and_activate_window(["steam", "стим", "big picture"])
        if steam_window_found:
            close_window(user_name=user_name)
            time.sleep(0.2)

        subprocess.run(["taskkill", "/IM", "steam.exe"], capture_output=True, check=False)
        return f"Steam закрыт, {user_name}."
    except Exception as e:
        return f"Не удалось закрыть Steam: {e}"

def toggle_pause(user_name: str = "") -> str:
    """
    Ставит видео на паузу или снимает с паузы.
    """
    find_and_activate_window(["firefox", "youtube", "chrome", "edge", "браузер"])
    time.sleep(0.05)
    _send_key(VK_K)
    return f"Пауза, {user_name}."

def press_play(user_name: str = "") -> str:
    """
    Нажимает Play / Продолжить воспроизведение.
    Активирует окно браузера и нажимает K на YouTube.
    """
    find_and_activate_window(["firefox", "youtube", "chrome", "edge", "браузер"])
    time.sleep(0.08)
    _send_key(VK_K)
    return f"Включаю, {user_name}."

def press_pause(user_name: str = "") -> str:
    """
    Ставит видео на паузу (K).
    """
    find_and_activate_window(["firefox", "youtube", "chrome", "edge", "браузер"])
    time.sleep(0.08)
    _send_key(VK_K)
    return f"Ставлю на паузу, {user_name}."

def seek_forward(user_name: str = "") -> str:
    """
    Перемотка вперед на 10 сек (L).
    """
    find_and_activate_window(["firefox", "youtube", "chrome", "edge", "браузер"])
    time.sleep(0.05)
    _send_key(VK_L)
    return f"Перемотал вперед, {user_name}."

def seek_backward(user_name: str = "") -> str:
    """
    Перемотка назад на 10 сек (J).
    """
    find_and_activate_window(["firefox", "youtube", "chrome", "edge", "браузер"])
    time.sleep(0.05)
    _send_key(VK_J)
    return f"Перемотал назад, {user_name}."

def next_video(user_name: str = "") -> str:
    """
    Следующее видео (Shift+N).
    """
    find_and_activate_window(["firefox", "youtube", "chrome", "edge", "браузер"])
    time.sleep(0.05)
    user32.keybd_event(VK_SHIFT, 0, 0, 0)
    time.sleep(0.02)
    user32.keybd_event(VK_N, 0, 0, 0)
    time.sleep(0.02)
    user32.keybd_event(VK_N, 0, 2, 0)
    time.sleep(0.02)
    user32.keybd_event(VK_SHIFT, 0, 2, 0)
    return f"Следующее видео, {user_name}."

def navigate_back(user_name: str = "") -> str:
    """
    Возвращается назад (Alt + Left).
    """
    user32.keybd_event(VK_MENU, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_LEFT, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_LEFT, 0, 2, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_MENU, 0, 2, 0)
    return f"Назад, {user_name}."

def navigate_forward(user_name: str = "") -> str:
    """
    Переходит вперед (Alt + Right).
    """
    user32.keybd_event(VK_MENU, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_RIGHT, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_RIGHT, 0, 2, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_MENU, 0, 2, 0)
    return f"Вперед, {user_name}."

def get_installed_shortcuts() -> dict:
    """
    Сканирует ярлыки с Рабочего стола и меню Пуск.
    Возвращает словарь {clean_name: full_path}.
    """
    search_dirs = [
        os.path.expanduser(r"~\Desktop"),
        r"C:\Users\Public\Desktop",
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
        r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs"
    ]
    shortcuts = {}
    for sdir in search_dirs:
        if not os.path.exists(sdir):
            continue
        for root, dirs, files in os.walk(sdir):
            for file in files:
                if file.lower().endswith((".lnk", ".url")):
                    name = os.path.splitext(file)[0].lower().strip()
                    full_path = os.path.join(root, file)
                    if name not in shortcuts:
                        shortcuts[name] = full_path
    return shortcuts

def launch_app_or_shortcut(query: str, user_name: str = "") -> Tuple[bool, str]:
    """
    Находит и запускает приложение или ярлык на ПК.
    Только при строгом и надежном совпадении, исключая ложные срабатывания игр.
    """
    q = query.lower().strip()
    q = re.sub(r"^(?:открой|запусти|включи|сыграй\s+в|поиграй\s+в|зайди\s+в|приложение|программу|игру|ярлык)\s+", "", q).strip()
    if not q or len(q) < 3:
        return False, f"Какое приложение или ярлык запустить, {user_name}?"

    # 1. Известные системные утилиты
    known_system = {
        "калькулятор": "calc.exe",
        "calc": "calc.exe",
        "блокнот": "notepad.exe",
        "notepad": "notepad.exe",
        "проводник": "explorer.exe",
        "диспетчер задач": "taskmgr.exe",
        "паинт": "mspaint.exe",
        "пейнт": "mspaint.exe",
        "paint": "mspaint.exe",
        "терминал": "wt.exe",
        "консоль": "cmd.exe",
    }
    for k, exe in known_system.items():
        if q == k or q == f"открой {k}":
            try:
                subprocess.Popen([exe])
                return True, f"Открываю {k}, {user_name}."
            except Exception as e:
                pass

    # 2. Поиск по ярлыкам на ПК
    shortcuts = get_installed_shortcuts()
    
    # Строгое точное совпадение
    if q in shortcuts:
        try:
            os.startfile(shortcuts[q])
            return True, f"Запускаю {q.capitalize()}, {user_name}."
        except Exception as e:
            return False, f"Ошибка запуска {q}: {e}"

    # Фильтруем стоп-слова
    stop_words = {"the", "of", "and", "in", "on", "for", "with", "a", "an", "game", "игра", "игру", "программа", "ярлык"}
    q_words = [w for w in re.findall(r"\w+", q) if len(w) > 2 and w not in stop_words]
    if not q_words:
        return False, f"Не удалось найти приложение «{query}», {user_name}."

    best_match = None
    best_score = 0
    for s_name, path in shortcuts.items():
        s_words = [w for w in re.findall(r"\w+", s_name) if len(w) > 2 and w not in stop_words]
        if not s_words:
            continue
        # Считаем количество совпавших значимых слов
        matched_words = sum(1 for w in q_words if w in s_words or any(w == sw for sw in s_words))
        # Требуем, чтобы совпало хотя бы 70% слов запроса или ярлыка
        score = matched_words / max(len(q_words), 1)
        if matched_words >= 2 and score >= 0.7:
            if score > best_score:
                best_score = score
                best_match = (s_name, path)
        elif matched_words == 1 and len(q_words) == 1 and len(q_words[0]) >= 5:
            # Одно длинное слово полностью совпало
            if q_words[0] in s_words:
                best_score = 1.0
                best_match = (s_name, path)
                break

    if best_match and best_score >= 0.7:
        s_name, path = best_match
        try:
            os.startfile(path)
            return True, f"Запускаю {s_name.capitalize()}, {user_name}."
        except Exception as e:
            return False, f"Ошибка запуска {s_name}: {e}"

    return False, f"Я не нашел ярлык или программу «{query}» на вашем компьютере, {user_name}."
