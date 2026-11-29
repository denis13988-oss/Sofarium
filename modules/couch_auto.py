"""
Диванный экран открывается сам:
  • при включении компьютера (когда GameMaster стартует после входа в Windows);
  • после выхода из сна (как только экран разблокирован);
  • когда включаешь геймпад или жмёшь на нём кнопку после долгого простоя —
    монитор просыпается, и сразу открывается диванный экран.

Не мешает играм: если на переднем плане игра, Big Picture, Xbox или браузер — экран не открываем,
только будим монитор.

Настройки в config.json: "couch_autostart": true/false, "couch_scale": 150 (0 — не менять масштаб).
"""
import ctypes
import json
import os
import threading
import time
from ctypes import wintypes

from modules import appconfig, couch
from modules.actions import windows, winput

CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json")
# couch_scale: число (проценты), 0 — масштаб Windows не трогать, "auto" — подобрать под экран (см. resolve_scale)
DEFAULTS = {"couch_autostart": True, "couch_scale": "auto", "doze_sleep_minutes": 360, "fps_overlay": False,
            "couch_theme": "classic",
            # профиль на диване: ник (пусто = имя пользователя Windows), аватар «e:<эмодзи>» или «f:<файл в web/avatars>»,
            # «сообщения от игроков» (шуточные уведомления в духе Xbox 360, когда долго сидишь в меню)
            "couch_nick": "", "couch_avatar": "e:🎮", "couch_fake_msgs": True,
            # цвет подсветки ("" = как у выбранного стиля, иначе #rrggbb) и авто-HDR, пока запущена игра
            "couch_accent": "", "couch_auto_hdr": False,
            # геймпад игрока (xbox / ps / steam / kbm; "" — по стилю), свои кнопки, гайд уже показывали
            "couch_pad": "", "couch_binds": {}, "couch_guide_seen": False,
            # фон главного экрана: "" — как раньше (фото плиток), иначе файл из web/wallpapers
            "couch_wallpaper": "",
            # геймпад как мышь вне GameMaster (браузер, лаунчеры) — по умолчанию выкл (мешал автодоводке в играх);
            # «мышь не сбивает геймпад в играх» — случайные движения мыши не доходят до игры, пока играешь с геймпада
            "gamepad_as_mouse": False, "mouse_guard": True,
            # «всё для игры»: пока идёт игра, запущенная через GameMaster, остальные программы на паузе (modules/game_focus.py)
            "couch_game_focus": False,
            # открывать экран сам при включении ПК (couch_autostart — общий: ещё после сна и когда берёшь геймпад).
            # По умолчанию выключено: на чужом компьютере экран во весь монитор при каждом включении — сюрприз.
            "couch_open_on_boot": False,
            # обновлять программу самой; язык: auto — как в Windows, иначе ru / en / uk
            "auto_update": True, "lang": "auto"}
PADS = ("", "xbox", "ps", "steam", "kbm")
# кнопки — номера стандартного геймпада браузера (0 A, 1 B, 2 X, 3 Y, 4 LB, 5 RB, 8 View, 9 Start, 10 LS, 11 RS, 12–15 крестовина)
BIND_DEFAULTS = {"menu": 9, "guide": 3, "music": 8, "prev": 4, "next": 5, "overlay": [4, 5, 9]}
BIND_BUTTONS = {0, 1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13, 14, 15}


def load_binds() -> dict:
    """Кнопки дивана и сочетание «меню поверх игры» — с учётом того, что переназначил игрок."""
    b = dict(BIND_DEFAULTS)
    user = load_settings().get("couch_binds") or {}
    for k, v in user.items():
        if (k == "overlay" and isinstance(v, list) and 2 <= len(v) <= 4
                and all(isinstance(x, int) and x in BIND_BUTTONS for x in v)):
            b[k] = sorted(set(v))
        elif k in BIND_DEFAULTS and k != "overlay" and isinstance(v, int) and v in BIND_BUTTONS:
            b[k] = v
    return b


def resolve_scale(value=None) -> int:
    """Масштаб Windows на время, пока открыт экран GameMaster. value=None — взять из настроек.
    "auto": экран рассчитан на картинку высотой ~720 точек (как у консолей на телевизоре):
    Full HD → 150 %, 2K → 200 %, 4K → 300 %. 0 — масштаб не трогать."""
    if value is None:
        value = load_settings().get("couch_scale", "auto")
    if value == "auto":
        try:
            from modules import display_scale
            h = display_scale.primary_height()
            if not h:
                return 0
            want = h / 720 * 100
            return min((100, 125, 150, 175, 200, 225, 250, 300, 350), key=lambda v: abs(v - want))
        except Exception:
            return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0
THEMES = ("classic", "xbox", "ps5", "ps4", "ps")   # ps — «PlayStation, всё на виду» (одноэкранный)   # оформление диванного экрана: GameMaster / в стиле Xbox / в стиле PlayStation

user32 = ctypes.WinDLL("user32")
kernel32 = ctypes.WinDLL("kernel32")
user32.OpenInputDesktop.restype = wintypes.HANDLE
user32.OpenInputDesktop.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
user32.GetUserObjectInformationW.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD))

# Где можно спокойно открыть диванный экран (рабочий стол / ничего не открыто)
CALM_EXE = {"", "explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe",
            "lockapp.exe", "textinputhost.exe"}


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def load_settings() -> dict:
    out = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k in DEFAULTS:
            if k in data:
                out[k] = data[k]
    except (OSError, ValueError):
        pass
    return out


def save_settings(**kw):
    appconfig.update({k: v for k, v in kw.items() if k in DEFAULTS})   # под замком и через временный файл


def is_locked() -> bool:
    """Экран блокировки Windows (или входа) сейчас на экране?"""
    h = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
    if not h:
        return True
    try:
        buf = ctypes.create_unicode_buffer(256)
        n = wintypes.DWORD()
        user32.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(n))  # UOI_NAME
        return buf.value.lower() != "default"
    finally:
        user32.CloseDesktop(h)


kernel32.GetTickCount.restype = wintypes.DWORD


def idle_seconds() -> float:
    li = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    # оба счётчика 32-битные и раз в 49,7 суток переполняются — считаем разницу по модулю 2^32
    return ((kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0


def _session_age() -> float:
    """Сколько секунд назад вошли в Windows (по времени запуска explorer.exe). С «быстрым запуском»
    Windows аптайм не сбрасывается при выключении, поэтому смотрим именно на вход."""
    import subprocess
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "((Get-Date) - (Get-Process explorer | Sort-Object StartTime | Select-Object -First 1).StartTime).TotalSeconds"],
                           capture_output=True, text=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
        return float(r.stdout.strip().replace(",", "."))
    except Exception:
        return 1e9


def wake_display():
    """Будит погасший монитор (микро-движение мыши туда-обратно + «экран нужен»)."""
    ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x1, 0x2
    kernel32.SetThreadExecutionState(ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
    try:
        if not _foreground_is_calm():
            # на экране игра или программа: «мышиный» толчок игра приняла бы за переход на мышь с клавиатурой
            # (и отключила бы автодоводку для геймпада) — достаточно сигнала «экран нужен» выше
            return
    except Exception:
        pass
    winput.mouse_move(1, 0)
    time.sleep(0.05)
    winput.mouse_move(-1, 0)


def display_off():
    """Погасить монитор (компьютер продолжает работать)."""
    HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER = 0xFFFF, 0x0112, 0xF170
    time.sleep(0.5)  # чтобы отпускание кнопки/клика не разбудило экран сразу же
    user32.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)


def _foreground_is_calm() -> bool:
    fg = windows.user32.GetForegroundWindow()
    if not fg:
        return True
    if couch.find_couch_window() == fg:
        return True
    return windows._exe(windows._pid(fg)).lower() in CALM_EXE


# Программы из автозагрузки, которые после входа в Windows любят выскочить поверх всего
# (Firefox восстанавливает окна, Discord/Steam/EA показывают окна обновления и т.п.).
# msedge нет специально: окна сайтов дивана — тоже Edge.
BOOT_INTRUDERS = {"firefox.exe", "discord.exe", "steam.exe", "steamwebhelper.exe", "spotify.exe",
                  "ealauncher.exe", "eadesktop.exe", "eabackgroundservice.exe", "robloxplayerbeta.exe",
                  "macro deck 2.exe", "onedrive.exe", "onedrivesetup.exe", "audioswitcher.exe",
                  "hearingguard.exe", "systemsettings.exe", "epicgameslauncher.exe", "telegram.exe", "teams.exe",
                  "applicationframehost.exe", "securityhealthsystray.exe", "ecmds.exe", "egui.exe"}
BOOT_HOLD_SECONDS = 120


class CouchAuto:
    def __init__(self, open_func, launching=None):
        """open_func(scale) — открывает диванный экран (с масштабом).
        launching() → True, пока с дивана что-то запускается (тогда диван не перехватывает фокус)."""
        self.open_func = open_func
        self.launching = launching or (lambda: False)
        self._busy = threading.Lock()

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="couch-auto").start()
        threading.Thread(target=self._keep_awake_loop, daemon=True, name="couch-keep-awake").start()

    @staticmethod
    def _keep_awake_loop():
        """
        Пока открыт диван — компьютер не засыпает сам по таймеру (из настоящего сна геймпад не будит).
        Монитор при этом может гаснуть как обычно — его разбудит кнопка Home на геймпаде.
        Это не настройка Windows: запрет действует, только пока работает GameMaster и открыт диван.
        """
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        kernel32.SetThreadExecutionState.argtypes = (wintypes.DWORD,)
        kernel32.SetThreadExecutionState.restype = wintypes.DWORD
        state = None
        while True:
            try:
                path = os.path.join(os.path.dirname(CONFIG_PATH), "couch_state.json")
                with open(path, "r", encoding="utf-8") as f:
                    active = bool(json.load(f).get("active"))
            except (OSError, ValueError):
                active = False
            if active != state:
                state = active
                kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if active else 0))
                print(f"[Couch] {'Диван открыт — компьютер не уснёт сам' if active else 'Диван закрыт — обычный режим сна'}")
            time.sleep(15)

    def _open_when_ready(self, reason: str, force: bool = False):
        """Ждём разблокировки и открываем диванный экран, если это никому не помешает."""
        if not self._busy.acquire(blocking=False):
            return
        try:
            st = load_settings()
            if not st.get("couch_autostart", True):
                return
            if reason == "включение ПК" and not st.get("couch_open_on_boot", False):
                print("[Couch] Автооткрытие при включении ПК выключено в настройках")
                return
            deadline = time.time() + 600
            while is_locked() and time.time() < deadline:
                time.sleep(1.0)
            if is_locked():
                return
            time.sleep(2.0)  # даём рабочему столу прогрузиться
            if force or _foreground_is_calm():
                print(f"[Couch] Автооткрытие диванного экрана ({reason})")
                self.open_func(resolve_scale(st.get("couch_scale", "auto")))
                if reason == "включение ПК":
                    threading.Thread(target=self._boot_hold, daemon=True, name="couch-boot-hold").start()
            else:
                print(f"[Couch] Автооткрытие пропущено ({reason}): на экране игра/приложение")
        except Exception as e:
            print(f"[Couch] Автооткрытие: ошибка {e}")
        finally:
            self._busy.release()

    def _boot_hold(self):
        """Первые 2 минуты после включения: если программа из автозагрузки выскочила поверх дивана —
        возвращаем диван. Заканчиваем, как только ты сам что-то запустил или взялся за мышь/клавиатуру."""
        end = time.time() + BOOT_HOLD_SECONDS
        returned = 0
        while time.time() < end:
            time.sleep(0.5)
            try:
                if self.launching() or idle_seconds() < 3 or is_locked():
                    if self.launching() or idle_seconds() < 3:
                        break          # дальше решаешь ты
                    continue
                h = couch.find_couch_window()
                if not h:
                    break              # диван закрыли («Выйти»)
                fg = windows.user32.GetForegroundWindow()
                if not fg or fg == h:
                    continue
                exe = windows._exe(windows._pid(fg)).lower()
                if exe in BOOT_INTRUDERS or exe in CALM_EXE:
                    windows.focus_window(h)
                    couch.park_cursor()
                    returned += 1
                    print(f"[Couch] После включения поверх дивана вылез {exe} — вернул диван")
            except Exception as e:
                print(f"[Couch] Удержание дивана после включения: ошибка {e}")
                break
        if returned:
            print(f"[Couch] Удержание дивана после включения закончено (возвращал {returned} раз)")

    def on_gamepad(self, reason: str):
        """Вызывается модулем геймпада: включили геймпад / нажали кнопку после простоя."""
        wake_display()
        threading.Thread(target=self._open_when_ready, args=(reason,), daemon=True).start()

    def _loop(self):
        # 1) Включение компьютера: GameMaster стартует после входа в Windows.
        #    Только если ПК включён недавно — иначе экран выскакивал бы при каждом перезапуске GameMaster.
        kernel32.GetTickCount64.restype = ctypes.c_uint64
        uptime = kernel32.GetTickCount64() / 1000.0
        if uptime < 600 or _session_age() < 600:
            time.sleep(8)
            # при включении игр ещё нет: что бы ни было впереди (Firefox восстановил окна, Discord и т.п.) —
            # диван открываем всё равно, он должен быть первым, что видишь
            self._open_when_ready("включение ПК", force=True)
        # 2) Выход из сна: замечаем «скачок» часов (пока ПК спал, время ушло вперёд)
        last = time.time()
        while True:
            time.sleep(2)
            now = time.time()
            if now - last > 20:
                print(f"[Couch] ПК вышел из сна (спал ~{int(now - last)} с)")
                threading.Thread(target=self._open_when_ready, args=("выход из сна",), daemon=True).start()
            last = now
