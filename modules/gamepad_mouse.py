"""
Геймпад как мышь — для YouTube и сайтов в браузере.

Включается САМ, когда на переднем плане браузер (Firefox, Edge, Chrome...),
и выключается в играх, Steam Big Picture, Xbox и на диванном экране Sofarium.

Раскладка (Xbox-геймпад):
  Левый стик  — курсор (чем сильнее наклон, тем быстрее)
  Правый стик — прокрутка (вверх/вниз, влево/вправо)
  A — ЛКМ (держать = перетаскивание)      B — ПКМ
  Крестовина — стрелки (YouTube: ←/→ перемотка, ↑/↓ громкость)
  Start — пауза (пробел)    Y — полный экран (F)
  LB — назад (Alt+←)        RB — вперёд (Alt+→)
  View (Back) — Esc
  View + Start вместе (1 секунда) — выключить/включить режим вообще
  LB + RB + Start вместе (1 секунда) — мини-экран Sofarium поверх игры (в игру / Sofarium / музыка / закрыть игру)
"""
import ctypes
import os
import re
import threading
import time
from ctypes import wintypes

from modules import cursor_hider
from modules.actions import winput, windows


def _exe_path(pid: int) -> str:
    """Полный путь к exe процесса ('' — нет доступа)."""
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        k.CloseHandle(h)

BROWSERS = {"firefox.exe", "msedge.exe", "chrome.exe", "opera.exe", "opera_gx.exe", "brave.exe",
            "yandex.exe", "browser.exe", "vivaldi.exe"}
EXCLUDE_TITLES = ("sofarium · couch", "gamemaster — диван", "gamemaster — couch", "jarvis — диван")

# XInput кнопки
DPAD_UP, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT = 0x0001, 0x0002, 0x0004, 0x0008
START, BACK = 0x0010, 0x0020
LB, RB = 0x0100, 0x0200
BTN_A, BTN_B, BTN_X, BTN_Y = 0x1000, 0x2000, 0x4000, 0x8000
GUIDE = 0x0400  # кнопка Home/Xbox (видна только через XInputGetStateEx)
HOME_COMBO = 0x0100 | 0x0200 | 0x0010   # LB + RB + Start — мини-экран Sofarium поверх игры (по умолчанию)
# номер кнопки стандартного геймпада браузера → бит XInput (для сочетания, переназначенного в настройках дивана)
_PAD_TO_XI = {0: BTN_A, 1: BTN_B, 2: BTN_X, 3: BTN_Y, 4: LB, 5: RB, 8: BACK, 9: START, 10: 0x0040, 11: 0x0080,
              12: DPAD_UP, 13: DPAD_DOWN, 14: DPAD_LEFT, 15: DPAD_RIGHT}
_combo_cache = {"at": 0.0, "mask": HOME_COMBO}


def home_combo() -> int:
    """Сочетание «мини-экран поверх игры» (держать 1 с) — его можно поменять в ⚙ дивана; перечитываем раз в 3 с."""
    now = time.time()
    if now - _combo_cache["at"] > 3:
        _combo_cache["at"] = now
        try:
            from modules.couch_auto import load_binds
            mask = 0
            for i in load_binds().get("overlay") or []:
                mask |= _PAD_TO_XI.get(i, 0)
            _combo_cache["mask"] = mask if bin(mask).count("1") >= 2 else HOME_COMBO
        except Exception:
            _combo_cache["mask"] = HOME_COMBO
    return _combo_cache["mask"]

# Лаунчеры игр: окна, где сам геймпад не работает, — там стик становится медленной мышью
LAUNCHER_EXES = {"battle.net.exe", "eadesktop.exe", "ealauncher.exe", "origin.exe", "upc.exe", "ubisoftconnect.exe",
                 "epicgameslauncher.exe", "rockstarlauncher.exe", "launcher.exe", "paradox launcher.exe", "dowser.exe",
                 "2klauncher.exe", "launcherpatcher.exe", "bethesdanetlauncher.exe", "galaxyclient.exe",
                 "riotclientux.exe", "riotclientservices.exe", "playnite.desktopapp.exe"}
LAUNCHER_NAME = re.compile(r"launch|setup|config|settings|patcher|bootstrap|updater|crashreport", re.I)
LAUNCHER_SPEED = 4.5   # пикселей за такт при полном наклоне (≈540 пикс/с) — медленно и точно

DOZE = threading.Event()   # «умный сон»: опрашиваем геймпад редко (10 раз/с) — только чтобы поймать Home

DEADZONE = 0.20
MAX_SPEED = 20.0       # пикселей за такт (≈120 тактов/с)
SCROLL_SPEED = 14.0    # единиц колеса за такт при полном наклоне (120 = щелчок)
TICK = 1 / 120


class _GP(ctypes.Structure):
    _fields_ = [("wButtons", wintypes.WORD), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]


class _STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", _GP)]


def _load_xinput():
    for name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
        try:
            return ctypes.WinDLL(name)
        except OSError:
            continue
    return None


_mm_cache = {"at": 0.0, "on": False}


def _mouse_mode_allowed() -> bool:
    """⚙ дивана → «Геймпад как мышь в браузере и лаунчерах» (config gamepad_as_mouse, по умолчанию выкл)."""
    now = time.time()
    if now - _mm_cache["at"] > 3:
        _mm_cache["at"] = now
        try:
            from modules.couch_auto import load_settings
            _mm_cache["on"] = bool(load_settings().get("gamepad_as_mouse"))
        except Exception:
            _mm_cache["on"] = False
    return _mm_cache["on"]


def _is_game_window(hwnd) -> bool:
    """Окно принадлежит запущенной игре с витрины (Steam / Xbox / Battle.net)."""
    try:
        from modules import now_playing
        g = now_playing.current(max_age=3.0)
        return bool(g) and windows._pid(hwnd) in set(g.get("pids") or [])
    except Exception:
        return False


def _axis(v: int) -> float:
    f = max(-1.0, v / 32767.0)
    a = abs(f)
    if a < DEADZONE:
        return 0.0
    a = (a - DEADZONE) / (1 - DEADZONE)
    return (a * a) * (1 if f > 0 else -1)  # квадратичная кривая: точно на малых наклонах, быстро на больших


class GamepadMouse:
    def __init__(self, on_wake=None):
        """on_wake(reason) — включили геймпад / нажали кнопку после простоя (будим монитор, открываем диван)."""
        self.on_wake = on_wake
        self._absent_since = time.time()
        self._last_wake = 0.0
        self._last_gp_active = time.time()   # когда геймпад последний раз трогали
        self._last_cursor = None
        self._doze_since = 0.0
        self.xi = _load_xinput()
        self.enabled = True          # общий выключатель (View+Start)
        self.active = False          # сейчас браузер на переднем плане
        self.tv = False              # это диванный браузер (управление «по квадратикам»)
        self.spotify = False         # впереди Spotify — своя раскладка (музыка)
        self._menu_open = False      # X открыл контекстное меню Spotify — B его закроет
        self._trig_at = 0.0          # автоповтор громкости на курках
        self._stick_at = 0.0         # когда на сайте последний раз двигали курсор стиком
        self.launcher = False        # впереди лаунчер игры — медленная мышь
        self._game_dirs = []
        self._lv, self._lpos = [0.0, 0.0], None
        self._hc_since = 0.0         # LB + RB + Start держат с этого момента
        self._hc_done = False
        self._rt_down = False
        self._menu_busy = False
        self._fg_checked = 0.0
        self._prev = 0
        self._held_dir = None
        self._repeat_at = 0.0
        self._combo_since = 0.0
        self._combo_done = False
        self._b_since = 0.0
        self._b_done = False
        self._home_busy = False

    def _go_home(self, close_tab_fallback=False):
        """Из YouTube и сайты — обратно на экран Sofarium (в фоне, чтобы не тормозить опрос).
        close_tab_fallback — если это обычный Edge (не диванный), закрыть вкладку (так раньше работала View)."""
        if self._home_busy:
            return
        self._home_busy = True
        fg = windows.user32.GetForegroundWindow()

        def run():
            try:
                from modules import couch
                if not couch.go_home_from_site(fg) and close_tab_fallback:
                    winput.press_combo(["ctrl", "w"])   # не наше окно Edge — просто закрыть вкладку
            except Exception as e:
                print(f"[Gamepad] Домой: {e}")
            finally:
                time.sleep(1.0)
                self._home_busy = False
        threading.Thread(target=run, daemon=True).start()

    def _bumper_tracks(self, b, pressed, released):
        """LB / RB — трек назад / вперёд, но по ОТПУСКАНИЮ и только если бампер жали один:
        когда зажимают LB + RB + Start (мини-экран), музыка не должна прыгать по трекам."""
        if pressed & (LB | RB) and not (b & START):
            if not getattr(self, "_bump_down", 0):
                self._bump_clean = True
            self._bump_down = b & (LB | RB)
        if (b & LB and b & RB) or (b & START and b & (LB | RB)):
            self._bump_clean = False
        out = []
        if released & (LB | RB) and not (b & (LB | RB)):
            if getattr(self, "_bump_clean", False):
                out.append("prev" if released & LB else "next")
            self._bump_clean = False
            self._bump_down = 0
        return out

    def _global_home(self):
        """LB + RB + Start (держать 1 с) — мини-экран Sofarium поверх игры (как Xbox Game Bar):
        «В игру · Sofarium · музыка · Закрыть игру». На сайте — меню сайта (как RT),
        в XBOX mode — выйти из него (Win+F11), впереди ничего нет — открыть Sofarium."""
        if self._home_busy:
            return
        if self.tv:
            print("[Gamepad] LB+RB+Start — меню сайта")
            self._site_menu()
            return
        self._home_busy = True
        try:
            from modules import game_launch
            game_launch.user_went_home()   # сам ушёл в Sofarium — игру за ним не выталкиваем
        except Exception:
            pass

        def run():
            try:
                import json
                import urllib.request
                from modules import couch
                self._release()
                if couch.couch_window_exists() and not couch.find_couch_window():
                    print("[Gamepad] LB+RB+Start — выхожу из XBOX mode в Sofarium")
                    winput.press_combo(["win", "f11"])   # диван вернёт сторож, как только XBOX mode закроется
                    return
                h = couch.find_couch_window()
                if h and windows.user32.GetForegroundWindow() == h:
                    return   # уже на экране Sofarium
                print("[Gamepad] LB+RB+Start — мини-экран поверх игры")
                req = urllib.request.Request("http://127.0.0.1:5050/api/couch/game_overlay", data=b"{}", method="POST",
                                             headers={"Content-Type": "application/json"})
                r = json.loads(urllib.request.urlopen(req, timeout=30).read() or b"{}")
                if r.get("ok") is False:
                    # не в игре (рабочий стол и т. п.) — просто Sofarium
                    if h:
                        windows.focus_window(h)
                        couch.park_cursor()
                    else:
                        req = urllib.request.Request("http://127.0.0.1:5050/api/couch/screen/open",
                                                     data=b"{}", method="POST",   # масштаб — из настроек
                                                     headers={"Content-Type": "application/json"})
                        urllib.request.urlopen(req, timeout=30).read()
            except Exception as e:
                print(f"[Gamepad] Мини-экран (LB+RB+Start): {e}")
            finally:
                time.sleep(1.0)
                self._home_busy = False
        threading.Thread(target=run, daemon=True).start()

    def _site_menu(self):
        """RT на сайте → Sofarium открывает меню Sofarium поверх сайта (через управление браузером)."""
        if self._menu_busy:
            return
        self._menu_busy = True

        def run():
            try:
                import urllib.request
                req = urllib.request.Request("http://127.0.0.1:5050/api/couch/site_menu", data=b"{}", method="POST",
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=5).read()
            except Exception as e:
                print(f"[Gamepad] Меню сайта: {e}")
            finally:
                self._menu_busy = False
        threading.Thread(target=run, daemon=True).start()

    def start(self):
        if not self.xi:
            print("[Gamepad] XInput не найден — геймпад как мышь недоступен.")
            return
        cursor_hider.force_restore()   # если прошлый Sofarium упал с невидимым курсором — вернуть
        threading.Thread(target=self._loop, daemon=True, name="gamepad-mouse").start()
        threading.Thread(target=self._refresh_game_dirs, daemon=True, name="gamepad-game-dirs").start()
        print("[Gamepad] Геймпад как мышь: включается сам в браузере (YouTube и сайты).")

    def status(self) -> dict:
        return {"available": bool(self.xi), "enabled": self.enabled, "active": self.active}

    # ------------------------------------------------------------------

    _slot = None        # в каком из 4 гнёзд XInput сидит геймпад
    _scan_at = 0.0

    def _read(self):
        """Опрос геймпада. Раньше 120 раз в секунду перебирались все 4 гнезда, а опрос пустого гнезда — самый медленный:
        без геймпада это была постоянная фоновая нагрузка. Теперь опрашиваем только занятое гнездо, а пустые
        перепроверяем раз в секунду."""
        st = _STATE()
        if self._slot is not None:
            if self._get_state(self._slot, ctypes.byref(st)) == 0:
                return st.Gamepad
            self._slot = None
        now = time.time()
        if now - self._scan_at < 1.0:
            return None
        self._scan_at = now
        for i in range(4):
            if self._get_state(i, ctypes.byref(st)) == 0:
                self._slot = i
                return st.Gamepad
        return None

    @property
    def _get_state(self):
        """XInputGetStateEx (скрытая функция №100) видит ещё и кнопку Home/Guide; если нет — обычная."""
        if not hasattr(self, "_gs"):
            try:
                f = self.xi[100]
                f.argtypes = (wintypes.DWORD, ctypes.POINTER(_STATE))
                f.restype = wintypes.DWORD
                self._gs = f
            except (AttributeError, OSError):
                self._gs = self.xi.XInputGetState
        return self._gs

    # ------------------------------------------------------------------ лаунчеры игр (геймпад их не видит)

    def _refresh_game_dirs(self):
        """Папки игр с витрины (раз в 2 минуты, в своём потоке — список собирается не мгновенно)."""
        while True:
            try:
                from modules import showcase
                self._game_dirs = [os.path.normcase(os.path.abspath(it["folder"])).rstrip("\\") + "\\"
                                   for it in showcase.list_items() if it.get("folder")]
            except Exception as e:
                print(f"[Gamepad] Папки игр: {e}")
            time.sleep(120)

    def _is_launcher(self, fg, exe: str, title: str) -> bool:
        """Окно лаунчера / настроек игры: сам геймпад там не работает — нужна мышь.
        Настоящую игру на весь экран не трогаем: там стик — это камера, а не курсор."""
        try:
            r = wintypes.RECT()
            windows.user32.GetWindowRect(fg, ctypes.byref(r))
            sw, sh = windows.user32.GetSystemMetrics(0), windows.user32.GetSystemMetrics(1)
            fullscreen = (r.right - r.left) >= sw * 0.97 and (r.bottom - r.top) >= sh * 0.97
            if exe in LAUNCHER_EXES or LAUNCHER_NAME.search(exe):
                return True
            if exe == "steamwebhelper.exe":
                # окна Steam при запуске игры (выбор режима, соглашения…), но не сам Big Picture
                return not fullscreen and "big picture" not in title
            if fullscreen or not self._game_dirs:
                return False
            path = os.path.normcase(_exe_path(windows._pid(fg)))
            return any(path.startswith(d) for d in self._game_dirs)   # окошко самой игры (лаунчер / настройки)
        except Exception:
            return False

    def _launcher_move(self, gp):
        """Медленный плавный курсор для лаунчеров: двигаем курсор сами (без «ускорения указателя» Windows),
        скорость нарастает и спадает мягко — без рывков."""
        tx, ty = _axis(gp.sThumbLX) * LAUNCHER_SPEED, -_axis(gp.sThumbLY) * LAUNCHER_SPEED
        self._lv[0] += (tx - self._lv[0]) * 0.15
        self._lv[1] += (ty - self._lv[1]) * 0.15
        if abs(self._lv[0]) < 0.02 and abs(self._lv[1]) < 0.02 and not (tx or ty):
            self._lv = [0.0, 0.0]
            self._lpos = None
            return
        pt = wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        if self._lpos is None or abs(self._lpos[0] - pt.x) > 2 or abs(self._lpos[1] - pt.y) > 2:
            self._lpos = [float(pt.x), float(pt.y)]   # курсор двинули чем-то ещё — продолжаем оттуда
        sw, sh = ctypes.windll.user32.GetSystemMetrics(0), ctypes.windll.user32.GetSystemMetrics(1)
        self._lpos[0] = min(max(self._lpos[0] + self._lv[0], 0), sw - 1)
        self._lpos[1] = min(max(self._lpos[1] + self._lv[1], 0), sh - 1)
        ctypes.windll.user32.SetCursorPos(int(round(self._lpos[0])), int(round(self._lpos[1])))

    def _launcher_keys(self, b, pressed, released, now):
        """Лаунчер: A — ЛКМ (держать — тянуть), B — ПКМ, X — Esc (назад/закрыть), Start — Enter,
        LB / RB — Tab назад / вперёд (по кнопкам), крестовина — стрелки, правый стик — прокрутка."""
        if pressed & BTN_A:
            winput.mouse_down("left")
        if released & BTN_A:
            winput.mouse_up("left")
        if pressed & BTN_B:
            winput.mouse_click("right")
        if pressed & BTN_X:
            winput.press_key("escape")
        if pressed & START:
            winput.press_key("enter")
        if pressed & LB:
            winput.press_combo(["shift", "tab"])
        if pressed & RB:
            winput.press_key("tab")
        self._dpad(b, now)

    def _browser_in_front(self):
        """None — не браузер; 'tv' — диванный браузер Sofarium (Edge); 'mouse' — обычный браузер (Firefox и др.)."""
        try:
            fg = windows.user32.GetForegroundWindow()
            if not fg:
                return None
            title = windows._title(fg).lower()
            if any(t in title for t in EXCLUDE_TITLES):
                return None
            exe = windows._exe(windows._pid(fg)).lower()
            # окно диванного экрана в первые секунды ещё без заголовка (или с адресом) — это не «браузер»
            if exe == "msedge.exe" and (not title.strip() or "localhost:5050" in title or "127.0.0.1:5050" in title):
                return None
            if exe == "msedge.exe":
                return "tv"   # YouTube TV и сайты в диванном браузере — управление «по квадратикам»
            if exe == "spotify.exe":
                return "spotify"
            # Дальше — «геймпад как мышь» вне Sofarium (браузер, лаунчеры игр). По умолчанию ВЫКЛ (⚙ дивана):
            # курсор и клики от геймпада игра видит как мышь — Call of Duty из-за этого выключал автодоводку.
            if not _mouse_mode_allowed():
                return None
            if _is_game_window(fg):
                return None   # окно запущенной игры — геймпад остаётся геймпадом, никакой мыши
            if exe in BROWSERS:
                return "mouse"
            return "launcher" if self._is_launcher(fg, exe, title) else None
        except Exception:
            return None

    def _fire_wake(self, reason: str):
        now = time.time()
        if not self.on_wake or now - self._last_wake < 30:
            return
        self._last_wake = now
        print(f"[Gamepad] {reason} — бужу монитор")
        try:
            self.on_wake(reason)
        except Exception as e:
            print(f"[Gamepad] on_wake: {e}")

    def _release(self):
        winput.mouse_up("left")
        winput.mouse_up("right")

    def _loop(self):
        while True:
            try:
                self._tick()
            except Exception as e:
                print(f"[Gamepad] Ошибка: {e}")
                time.sleep(1)
            # геймпада нет — незачем крутиться 120 раз в секунду
            time.sleep(0.1 if DOZE.is_set() else (TICK if self._slot is not None else 0.05))

    def _tick(self):
        now = time.time()
        if now - self._fg_checked > 0.4:
            self._fg_checked = now
            was = self.active
            was_spotify = self.spotify
            mode = self._browser_in_front() if self.enabled else None
            self.tv = mode == "tv"
            self.spotify = mode == "spotify"
            was_launcher = self.launcher
            self.launcher = mode == "launcher"
            if self.launcher and not was_launcher:
                self._center_cursor()   # курсор был спрятан у края — в середину окна
                self._lv, self._lpos = [0.0, 0.0], None
            self.active = mode is not None
            if was and not self.active:
                self._release()
            if self.spotify and not was_spotify:
                self._center_cursor()   # курсор спрятан в углу — ставим в центр, чтобы сразу было видно
                self._menu_open = False
            if was != self.active or was_spotify != self.spotify:
                kind = ('Spotify' if self.spotify else 'по квадратикам' if self.tv
                        else 'лаунчер игры (медленная мышь)' if self.launcher else 'как мышь')
                print(f"[Gamepad] Геймпад: {('включён, ' + kind) if self.active else 'выключен'}")

        # Курсор: двинули мышь (с телефона или настоящую) — показываем снова
        pt = wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        pos = (pt.x, pt.y)
        if pos != self._last_cursor:
            if cursor_hider.is_hidden() and not cursor_hider.is_expected(pos):
                cursor_hider.show()
            self._last_cursor = pos
        if self.active and not self.tv and not self.spotify and cursor_hider.is_hidden():
            cursor_hider.show()   # в Firefox геймпад — это мышь, курсор нужен

        gp = self._read()
        if gp is None:
            self._prev = 0
            if not self._absent_since:
                self._absent_since = now
            return
        # Геймпад только что включили (его не было > 10 с) — будим монитор и открываем диван
        if self._absent_since and now - self._absent_since > 10:
            self._fire_wake("геймпад включён")
        self._absent_since = 0.0
        b = gp.wButtons
        pressed = b & ~self._prev
        released = ~b & self._prev
        self._prev = b
        # Геймпад «проснулся»: приёмник виден всегда, поэтому смотрим на сами нажатия.
        # Кнопка Home (ей геймпад и включают) или любое действие после 2 минут тишины → будим монитор.
        moving = b or abs(gp.sThumbLX) > 12000 or abs(gp.sThumbLY) > 12000 or abs(gp.sThumbRX) > 12000 \
            or abs(gp.sThumbRY) > 12000 or gp.bLeftTrigger > 60 or gp.bRightTrigger > 60
        # «умный сон»: запоминаем, когда начался (первые 3 с нажатия не считаем — это тот же клик «Погасить»)
        if DOZE.is_set():
            if not self._doze_since:
                self._doze_since = now
        else:
            self._doze_since = 0.0
        # На сайтах (YouTube и сайты) левый стик — курсор мыши: двинул стик — курсор виден,
        # и A кликает там, где он; нажал крестовину — снова рамка «по квадратикам», курсор прячется
        nav_mode = self.tv or self.spotify
        if self.active and nav_mode and (abs(gp.sThumbLX) > 9000 or abs(gp.sThumbLY) > 9000):
            self._stick_at = now
            if cursor_hider.is_hidden():
                cursor_hider.show()
        if nav_mode and b & (DPAD_UP | DPAD_DOWN | DPAD_LEFT | DPAD_RIGHT):
            self._stick_at = 0.0
        pointer = self.active and nav_mode and now - self._stick_at < 4
        mouse_mode = self.active and not nav_mode   # обычный браузер (Firefox): геймпад = мышь
        if moving:
            try:   # «мышь не сбивает геймпад в играх»: играешь на геймпаде — случайные движения мыши не мешают
                from modules.mouse_guard import GUARD
                GUARD.note_gamepad()
            except Exception:
                pass
            # играешь на геймпаде — курсор не нужен нигде (кроме режима «геймпад как мышь» и наведения стиком)
            if not mouse_mode and not pointer and not cursor_hider.is_hidden():
                cursor_hider.hide()
            if self._doze_since and now - self._doze_since > 3 and pressed:
                self._last_wake = 0.0                      # из «Погасить» будит ЛЮБАЯ кнопка
                self._fire_wake("кнопка геймпада (экран был погашен)")
            elif pressed & GUIDE:
                self._fire_wake("кнопка Home на геймпаде")
            elif now - self._last_gp_active > 120:
                self._fire_wake("геймпад снова в руках")
            self._last_gp_active = now
        home_pressed = bool(pressed & GUIDE)
        if home_pressed:
            print("[Gamepad] Нажата кнопка Home (логотип на геймпаде)")
        b &= ~GUIDE  # дальше Home как обычную кнопку не используем

        # LB + RB + Start (держать 1 с) — мини-экран Sofarium поверх игры (как Xbox Game Bar), откуда угодно.
        # (Синяя кнопка RZTK компьютеру ничего не передаёт, поэтому «Домой» — комбинация.)
        combo = home_combo()
        if (b & combo) == combo:
            if not self._hc_since:
                self._hc_since = now
            elif not self._hc_done and now - self._hc_since >= 1.0:
                self._hc_done = True
                self._global_home()
            return   # пока держишь комбинацию — остальные нажатия не обрабатываем
        self._hc_since = 0.0
        self._hc_done = False

        # View + Start (держать 1 с) — общий выключатель режима
        if (b & BACK) and (b & START):
            if not self._combo_since:
                self._combo_since = now
            elif not self._combo_done and now - self._combo_since > 1.0:
                self._combo_done = True
                self.enabled = not self.enabled
                if not self.enabled:
                    self._release()
                print(f"[Gamepad] Режим «геймпад как мышь» {'включён' if self.enabled else 'выключен'} (View+Start)")
            return
        self._combo_since = 0.0
        self._combo_done = False

        if not self.active:
            return

        # Курсор и прокрутка (в лаунчерах — свой медленный плавный курсор)
        lx, ly = _axis(gp.sThumbLX), _axis(gp.sThumbLY)
        if self.launcher:
            self._launcher_move(gp)
        elif lx or ly:
            winput.mouse_move(lx * MAX_SPEED, -ly * MAX_SPEED)
        rx, ry = _axis(gp.sThumbRX), _axis(gp.sThumbRY)
        if ry:
            winput.mouse_wheel(ry * SCROLL_SPEED)
        if rx:
            winput.mouse_wheel(rx * SCROLL_SPEED, horizontal=True)

        # Лаунчер игры: медленная мышь и клики
        if self.launcher:
            self._launcher_keys(b, pressed, released, now)
            return

        # Spotify: стик — курсор, A — выбрать, ≡ — пауза, LB/RB — треки, крестовина — перемотка и громкость
        if self.spotify:
            self._spotify_keys(gp, b, pressed, released, home_pressed, now)
            return

        # Диванный браузер (YouTube TV и сайты): управление «по квадратикам», как на телевизоре
        if self.tv:
            # «Домой» в Sofarium: Home, View или удержать B — закрываем сайт, возвращаем диван
            if home_pressed or (pressed & BACK):
                self._go_home(close_tab_fallback=bool(pressed & BACK))
                return
            if pressed & BTN_B:
                self._b_since, self._b_done = now, False
            elif (b & BTN_B) and self._b_since and not self._b_done and now - self._b_since > 0.8:
                self._b_done = True
                self._go_home()
                return
            elif (released & BTN_B) and self._b_since:
                if not self._b_done:
                    if pointer:
                        winput.mouse_click("right")   # наводишь стиком: B — правая кнопка мыши
                    else:
                        winput.press_key("escape")    # рамкой: B — назад
                self._b_since = 0.0
            # RT — меню Sofarium: музыка, «В главное меню / Свернуть / Управление / Продолжить»
            rt = gp.bRightTrigger > 120
            if rt and not self._rt_down:
                self._site_menu()
            self._rt_down = rt
            # A — любое нажатие: ЛКМ там, где курсор (если наводил стиком), иначе — выделенное рамкой
            if pressed & BTN_A:
                if pointer:
                    winput.mouse_click("left")
                else:
                    winput.press_key("enter")
            if pressed & BTN_X:
                winput.press_key("escape")       # X — назад (всегда)
            # LB / RB — трек Spotify назад / вперёд (музыка в фоне)
            for cmd in self._bumper_tracks(b, pressed, released):
                self._music_async(cmd)
            if pressed & START:
                winput.press_key("space")        # пауза
            if pressed & BTN_Y:
                winput.press_key("f")            # полный экран плеера
            self._dpad(b, now)
            return

        # Кнопки мыши: держать = зажатая кнопка (можно перетаскивать)
        if pressed & BTN_A:
            winput.mouse_down("left")
        if released & BTN_A:
            winput.mouse_up("left")
        if pressed & BTN_B:
            winput.mouse_down("right")
        if released & BTN_B:
            winput.mouse_up("right")

        # Клавиши
        if pressed & START:
            winput.press_key("space")
        if pressed & BTN_Y:
            winput.press_key("f")
        if pressed & BACK:
            winput.press_key("escape")
        if pressed & LB:
            winput.press_combo(["alt", "left"])
        if pressed & RB:
            winput.press_combo(["alt", "right"])

        self._dpad(b, now)

    def _dpad(self, b, now, action=None, fast=0.09):
        """Крестовина = стрелки, с автоповтором при удержании (action(dir) — своя раскладка)."""
        dirs = ((DPAD_UP, "up"), (DPAD_DOWN, "down"), (DPAD_LEFT, "left"), (DPAD_RIGHT, "right"))
        cur = next((name for mask, name in dirs if b & mask), None)
        act = action or winput.press_key
        if cur != self._held_dir:
            self._held_dir = cur
            if cur:
                act(cur)
                self._repeat_at = now + 0.4
        elif cur and now >= self._repeat_at:
            act(cur)
            self._repeat_at = now + fast

    # ------------------------------------------------------------------ Spotify

    @staticmethod
    def _center_cursor():
        try:
            sw, sh = ctypes.windll.user32.GetSystemMetrics(0), ctypes.windll.user32.GetSystemMetrics(1)
            pt = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            # курсор «припаркован» у края экрана — возвращаем в середину
            if pt.x <= 2 or pt.y <= 2 or pt.x >= sw - 3 or pt.y >= sh - 3:
                ctypes.windll.user32.SetCursorPos(sw // 2, sh // 2)
        except Exception:
            pass

    def _spotify_home(self):
        """Из Spotify — на диван. Spotify не закрываем: музыка играет дальше, управлять можно с дивана."""
        if self._home_busy:
            return
        self._home_busy = True

        def run():
            try:
                from modules import couch
                self._release()
                h = couch.find_couch_window()
                if h:
                    windows.focus_window(h)
                    couch.park_cursor()
                elif not couch.couch_window_exists():
                    couch.open_couch_screen()
            except Exception as e:
                print(f"[Gamepad] Spotify → диван: {e}")
            finally:
                time.sleep(1.0)
                self._home_busy = False
        threading.Thread(target=run, daemon=True).start()

    def _music_async(self, cmd):
        """Через сервер: он ещё и обновит «что играет» на диване и в меню сайта."""
        def run():
            try:
                import urllib.request
                req = urllib.request.Request(f"http://127.0.0.1:5050/api/music/{cmd}", data=b"{}", method="POST",
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=5).read()
            except Exception as e:
                print(f"[Gamepad] Музыка {cmd}: {e}")
        threading.Thread(target=run, daemon=True).start()

    @staticmethod
    def _music(cmd):
        try:
            from modules import spotify
            if not spotify.command(cmd):
                winput.press_key({"playpause": "space", "next": "medianext", "prev": "mediaprev"}[cmd])
        except Exception as e:
            print(f"[Gamepad] Spotify {cmd}: {e}")

    def _spotify_keys(self, gp, b, pressed, released, home_pressed, now):
        # Домой: Home, View или удержать B
        if home_pressed or (pressed & BACK):
            self._spotify_home()
            return
        if pressed & BTN_B:
            self._b_since, self._b_done = now, False
        elif (b & BTN_B) and self._b_since and not self._b_done and now - self._b_since > 0.8:
            self._b_done = True
            self._spotify_home()
            return
        pointer = now - self._stick_at < 4   # только что наводил стиком — работаем как мышь
        if (released & BTN_B) and self._b_since:   # короткое нажатие B (отпустили до 0,8 с)
            if not self._b_done:
                if self._menu_open:
                    winput.press_key("escape")             # закрыть меню / окошко
                    self._menu_open = False
                elif pointer:
                    winput.mouse_click("right")            # B — ПКМ: меню трека (в очередь, в плейлист…)
                    self._menu_open = True
                else:
                    winput.press_combo(["alt", "left"])    # назад по страницам Spotify
            self._b_since = 0.0
        # A — любое нажатие: ЛКМ там, где курсор (держать = перетаскивание), иначе — выделенное рамкой
        if pressed & BTN_A:
            self._a_mouse = pointer
            if pointer:
                winput.mouse_down("left")
            else:
                winput.press_key("enter")
        if released & BTN_A and getattr(self, "_a_mouse", False):
            winput.mouse_up("left")
            self._a_mouse = False
            self._menu_open = False
        if pressed & BTN_X:
            winput.press_combo(["alt", "left"])            # X — назад
            self._menu_open = False
        # Музыка
        if pressed & START:
            self._music("playpause")
        for cmd in self._bumper_tracks(b, pressed, released):
            self._music(cmd)
        if pressed & BTN_Y:
            winput.press_combo(["alt", "shift", "b"])      # ♥ — в «Любимые треки»
        # Курки — громкость Spotify (держать — плавно)
        lt, rt = gp.bLeftTrigger > 90, gp.bRightTrigger > 90
        if (lt or rt) and now >= self._trig_at:
            winput.press_combo(["ctrl", "up" if rt else "down"])
            self._trig_at = now + 0.12
        elif not (lt or rt):
            self._trig_at = 0.0
        # Крестовина — выбор рамкой (как на сайтах); меню трека открыто — ходим по его пунктам
        self._dpad(b, now)
