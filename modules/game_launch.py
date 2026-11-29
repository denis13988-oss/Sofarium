"""
Запуск игры с витрины «Недавно играли» — так, чтобы игрок всегда понимал, что происходит:

  • следим за процессами из папки игры (Steam / Xbox / Battle.net);
  • как только у игры появилось настоящее окно (хоть через 5 минут) — выводим его вперёд,
    и ещё минуту не даём лаунчерам / приложению Xbox / рабочему столу его перекрыть;
  • игра уже запущена — просто возвращаем её на экран («продолжить», как в Steam);
  • не запустилась — честно говорим почему (например, нет интернета: Xbox не может проверить лицензию).

Состояние уходит на диван через notify(state, text): starting / slow / running / failed.
"""
import ctypes
import os
import socket
import threading
import time
from ctypes import wintypes

from modules.actions import windows as w

try:
    import psutil
except ImportError:   # без psutil просто не следим (запуск всё равно работает)
    psutil = None

user32 = ctypes.windll.user32
GW_OWNER = 4

NO_PROCESS_TIMEOUT = 90      # процесс игры так и не появился — значит, не запустилась
WINDOW_TIMEOUT = 600         # процесс есть, а окна всё нет (огромная загрузка) — ждём до 10 минут
KEEP_FRONT = 60              # после появления окна — минуту не даём его перекрыть
LAUNCHER_EXES = {"xboxpcapp.exe", "applicationframehost.exe", "steam.exe", "steamwebhelper.exe",
                 "battle.net.exe", "gamelaunchhelper.exe", "explorer.exe", "epicgameslauncher.exe"}

_lock = threading.Lock()
_current = {"token": 0}


def _norm_dir(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\") + "\\"


def game_pids(folder: str) -> set:
    if not folder or not psutil:
        return set()
    f = _norm_dir(folder)
    out = set()
    for p in psutil.process_iter(["pid", "exe"]):
        exe = p.info.get("exe")
        if exe and os.path.normcase(exe).startswith(f):
            out.add(p.info["pid"])
    return out


def game_window(pids: set) -> int:
    """Главное окно игры: самое большое видимое окно её процессов (не меньше 1/9 экрана —
    крошечные заставки и окна ошибок не считаем)."""
    if not pids:
        return 0
    sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    best, best_area = 0, 0
    for h in w._enum_top_windows():
        try:
            if w._pid(h) not in pids or not user32.IsWindowVisible(h) or w._is_cloaked(h) or user32.GetWindow(h, GW_OWNER):
                continue
            if user32.IsIconic(h):
                area = sw * sh   # свёрнутое окно игры — тоже наше (развернём)
            else:
                r = wintypes.RECT()
                user32.GetWindowRect(h, ctypes.byref(r))
                area = max(0, r.right - r.left) * max(0, r.bottom - r.top)
            if area > best_area:
                best, best_area = int(h), area
        except Exception:
            continue
    return best if best_area >= sw * sh / 9 else 0


def running_window(folder: str) -> int:
    """Игра уже запущена и у неё есть окно — вернуть его (для «продолжить»)."""
    return game_window(game_pids(folder))


def bring_front(h: int):
    """Окно игры — вперёд. Без нажатий клавиш и без движения курсора: игра не должна увидеть мышь/клавиатуру
    (иначе Call of Duty и др. переключаются с геймпада и выключают автодоводку). Курсор просто прячем."""
    if user32.IsIconic(h):
        user32.ShowWindow(h, 9)   # SW_RESTORE
    w.focus_window(h, allow_input=False)
    try:
        from modules import cursor_hider
        cursor_hider.hide()
    except Exception:
        pass


def internet_ok() -> bool:
    for host in (("www.microsoft.com", 443), ("1.1.1.1", 443)):
        try:
            with socket.create_connection(host, timeout=2.5):
                return True
        except OSError:
            continue
    return False


_home = {"at": 0.0}


def user_went_home():
    """Игрок сам ушёл в GameMaster (LB+RB+Start, кнопка «Диван» на телефоне) — игру больше не выталкиваем вперёд."""
    _home["at"] = time.time()


def _keep_front(h: int, pids: set, token: int):
    """Минуту присматриваем: лаунчер / приложение Xbox / рабочий стол / сам диван оказались поверх игры —
    игру обратно. Диван отпускаем, только если игрок сам ушёл в GameMaster (user_went_home)."""
    from modules import couch
    start = time.time()
    end = start + KEEP_FRONT
    while time.time() < end and _current["token"] == token:
        time.sleep(0.5)
        if _home["at"] >= start:
            return               # сам ушёл в GameMaster — это его выбор
        if not user32.IsWindow(h):
            return
        fg = user32.GetForegroundWindow()
        if fg == h or (fg and w._pid(fg) in pids):
            continue
        exe = w._exe(w._pid(fg)).lower() if fg else ""
        is_couch = bool(fg) and fg == couch.find_couch_window()
        if not fg or exe in LAUNCHER_EXES or is_couch:
            print(f"[Launch] Поверх игры вылезло «{w._title(fg)[:40] if fg else 'ничего'}» — возвращаю игру")
            bring_front(h)


def track(it: dict, notify):
    """Следим за запуском игры it (из showcase) в фоне; notify(state, text) — на диван."""
    with _lock:
        _current["token"] += 1
        token = _current["token"]
    folder = it.get("folder") or ""
    name = it["name"]
    t0 = time.time()
    seen_proc = False
    slow_sent = False
    net = None
    notify("starting", f"Запускаю {name}…")
    try:   # авто-HDR: включаем ещё до появления окна игры
        from modules.auto_hdr import AUTO
        threading.Thread(target=AUTO.game_starting, daemon=True).start()
    except Exception as e:
        print(f"[Launch] авто-HDR: {e}")
    try:   # «всё для игры»: остальные программы на паузу, память — игре (настройка в ⚙ дивана)
        from modules.game_focus import FOCUS
        threading.Thread(target=FOCUS.game_starting, args=(folder,), daemon=True).start()
    except Exception as e:
        print(f"[Launch] всё для игры: {e}")
    while _current["token"] == token:
        pids = game_pids(folder) if folder else set()
        seen_proc = seen_proc or bool(pids)
        h = game_window(pids)
        if h:
            print(f"[Launch] {name}: окно игры появилось через {time.time() - t0:.0f} с — вывожу вперёд")
            bring_front(h)
            notify("running", f"{name} запущена")
            _keep_front(h, pids, token)
            return
        el = time.time() - t0
        if el > 12 and not slow_sent:
            slow_sent = True
            if it["platform"] == "xbox" and net is None:
                net = internet_ok()
            if net is False:
                notify("slow", "Нет интернета — Xbox проверяет лицензию игры, запуск может не пройти.")
            else:
                notify("slow", "Игра загружается… как только окно откроется — она будет перед тобой.")
        if not folder and el > 20:
            notify("running", "")   # не знаем, где игра — дальше она сама
            return
        if not seen_proc and el > NO_PROCESS_TIMEOUT:
            if net is None:
                net = internet_ok()
            if it["platform"] == "xbox" and net is False:
                reason = "Игра не запустилась: нет интернета, и Xbox не может проверить лицензию. Подключи интернет и попробуй снова."
            elif it["platform"] == "battlenet":
                reason = "Battle.net не запустил игру — посмотри его окно (может, идёт обновление)."
            else:
                reason = "Игра не запустилась. Попробуй ещё раз."
            print(f"[Launch] {name}: не запустилась за {NO_PROCESS_TIMEOUT} с (интернет: {net})")
            notify("failed", reason)
            return
        if el > WINDOW_TIMEOUT:
            notify("failed", "Игра запустилась, но так и не открыла окно.")
            return
        time.sleep(1.0)


def cancel():
    _current["token"] += 1
