import asyncio
import html as html_mod
import ctypes
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from aiohttp import web

from modules import appconfig, audio_output, couch, display_scale, i18n, spotify, tiles
from modules.pin_guard import PinGuard, from_home
from modules.actions import clip, media, system, tv, windows, winput

VERSION = "3.5"
APK_VERSION = "4.5"      # версия приложения для телефона (versionName в build.gradle.kts): сборка сверяет
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX_HTML_PATH = os.path.join(ROOT_DIR, "GameMasterAndroid", "app", "src", "main", "assets", "index.html")
COUCH_HTML_PATH = os.path.join(ROOT_DIR, "web", "couch.html")
DISCOVERY_PORT = 5052

MANIFEST_JSON = {
    "name": "Sofarium",
    "short_name": "Sofarium",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#070b14",
    "theme_color": "#070b14",
    "orientation": "portrait",
    "icons": [{"src": "/gamemaster.png", "sizes": "192x192 512x512", "type": "image/png", "purpose": "any maskable"}],
}

SERVICE_WORKER_JS = """
self.addEventListener('install', (e) => { self.skipWaiting(); });
self.addEventListener('activate', (e) => { e.waitUntil(clients.claim()); });
self.addEventListener('fetch', (e) => {});
"""

COUCH_STATE_PATH = os.path.join(ROOT_DIR, "couch_state.json")
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

# Плитки диванного экрана: платформы + наша «экосистема»
COUCH_TILES = tiles.BUILTIN      # панель редактируется: modules/tiles.py


# Полноэкранный «XBOX mode» есть не в каждой Windows. None — ещё не знаем, True — работал, False — на этом ПК его нет:
# тогда не ждём по 8 секунд после Win+F11 и не ищем кнопку режима, а сразу открываем обычное приложение Xbox.
_XBOX_MODE = {"supported": None, "misses": 0}


def _xbox_mode_hotkey() -> bool:
    """Win+F11 — системный вход в полноэкранный XBOX mode. Успех = Windows спрятала окна (и диван)."""
    if couch.couch_window_exists() and not couch.find_couch_window():
        return True   # уже в XBOX mode
    if not couch.find_couch_window():
        return False  # не по чему проверить, что режим включился — идём старым путём
    if _XBOX_MODE["supported"] is False:
        return False
    winput.press_combo(["win", "f11"])
    for _ in range(16):
        time.sleep(0.5)
        if not couch.find_couch_window() and couch.couch_window_exists():
            print("[Couch] XBOX mode: включён (Win+F11)")
            _XBOX_MODE.update(supported=True, misses=0)
            return True
    print("[Couch] XBOX mode: Win+F11 не сработал — открываю Xbox и жму кнопку")
    return False


def _enter_xbox_mode():
    """Ждёт окно Xbox и нажимает «XBOX mode» (scripts/xbox_mode.ps1, через UI Automation)."""
    import subprocess
    script = os.path.join(ROOT_DIR, "scripts", "xbox_mode.ps1")
    u = windows.user32

    def xbox_frame():
        for h in windows._enum_top_windows():
            if windows._class(h) == "ApplicationFrameWindow" and windows._title(h).strip().upper() == "XBOX":
                return h
        return None

    if couch.couch_window_exists() and not couch.find_couch_window():
        print("[Couch] XBOX mode: уже включён")   # XBOX mode прячет все окна, и диван тоже
        return
    # Xbox часто открывается свёрнутым (или за диваном) — у свёрнутого окна UI Automation
    # не видит кнопок, поэтому сначала разворачиваем и выводим вперёд, потом жмём кнопку.
    deadline = time.time() + 30
    for attempt in range(3):
        h = None
        while time.time() < deadline and not h:
            h = xbox_frame()
            if not h:
                time.sleep(0.5)
        if not h:
            break
        if u.IsIconic(h):
            u.ShowWindow(h, 9)   # SW_RESTORE
        windows.focus_window(h)
        time.sleep(1.5)
        left = max(5, int(deadline - time.time()))
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
                                "-TimeoutSec", str(min(left, 12))],
                               capture_output=True, timeout=left + 15, creationflags=subprocess.CREATE_NO_WINDOW)
            out = (r.stdout or r.stderr).decode("utf-8", "replace").strip()
        except Exception as e:
            out = f"ошибка {e}"
        print(f"[Couch] XBOX mode: {out}")
        if out.startswith(("invoked", "already")):
            _XBOX_MODE.update(supported=True, misses=0)
            return
        if time.time() >= deadline:
            break
    else:
        # окно Xbox было, кнопки режима в нём не нашлось ни разу — после двух таких раз считаем, что режима тут нет
        if _XBOX_MODE["supported"] is None:
            _XBOX_MODE["misses"] += 1
            if _XBOX_MODE["misses"] >= 2:
                _XBOX_MODE["supported"] = False
                print("[Couch] XBOX mode на этом компьютере не найден — дальше открываю обычное приложение Xbox.")
        return
    print("[Couch] XBOX mode: окно Xbox так и не появилось")


def _load_couch_state() -> dict:
    try:
        with open(COUCH_STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_couch_state_lock = threading.Lock()


def _save_couch_state(st: dict):
    """Пишем атомарно (временный файл + замена): файл читают сразу несколько потоков."""
    try:
        with _couch_state_lock:
            if st:
                tmp = COUCH_STATE_PATH + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(st, f)
                os.replace(tmp, COUCH_STATE_PATH)
            elif os.path.exists(COUCH_STATE_PATH):
                os.remove(COUCH_STATE_PATH)
    except OSError as e:
        print(f"[Couch] Не удалось сохранить состояние: {e}")


# Эндпоинты, доступные без PIN
PUBLIC_PATHS = {"/", "/i18n.js", "/manifest.json", "/sw.js", "/gamemaster.png", "/download/gamemaster.apk",
                "/jarvis.png", "/download/jarvis.apk", "/api/status",   # старые адреса — для уже установленных телефонов
                "/api/pair", "/api/pair/status"}   # подключение без PIN: телефон просит, на ПК жмут «Да»
PAIR_TTL = 60.0          # столько ждём ответа на компьютере
PAIR_DENY_PAUSE = 300.0  # после «Нет» этот телефон 5 минут не может спросить снова (чтобы не засыпали окнами)
PAIR_RETRY_PAUSE = 15.0  # после «не ответили» — новая просьба не раньше чем через 15 с
PAIR_TITLE = {"ru": "Sofarium — подключение телефона", "uk": "Sofarium — підключення телефону",
              "en": "Sofarium — phone connection"}
# Статичные картинки (логотипы Steam/Xbox, фоны дивана): приложение грузит их тегом <img> — без заголовка
# с PIN-кодом, и раньше каждое подключение телефона выглядело для ПК как «чужой» и всплывало окно с PIN.
# Своё (аватарка, обои) сюда не входит: личные картинки — только самому компьютеру и телефону с PIN.
PUBLIC_PREFIXES = ("/couch/assets/", "/couch/bg/", "/couch/chars/")
USB_PORT = 5053      # сюда (только 127.0.0.1) приходит телефон по кабелю: отдельно от своих запросов компьютера
AVATAR_DIR = os.path.join(ROOT_DIR, "web", "avatars")   # свои картинки для аватара (можно просто положить файл сюда)
CHARS_DIR = os.path.join(ROOT_DIR, "web", "chars")      # культовые персонажи (tools/build_char_avatars.py)


def get_local_ip() -> str:
    """IP компьютера в домашней сети (тот, через который идёт трафик в роутер)."""
    # UDP-«соединение» ничего не отправляет — Windows просто выбирает сетевой адаптер по таблице маршрутов.
    # Сначала спрашиваем путь к обычным домашним подсетям (так не попадаем в адаптер VPN), потом — в интернет.
    best = ""
    for target in ("192.168.0.1", "192.168.1.1", "10.0.0.1", "8.8.8.8"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 80))
            ip = s.getsockname()[0]
        except OSError:
            continue
        finally:
            s.close()
        if ip.startswith(("192.168.", "10.")) or (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31):
            return ip
        best = best or ip
    return best or "127.0.0.1"


def get_mac_for_ip(ip: str) -> str:
    """MAC адаптера с этим IP — нужен телефону для Wake-on-LAN."""
    try:
        import subprocess
        cmd = f"(Get-NetIPAddress -IPAddress '{ip}' | Get-NetAdapter).MacAddress"
        r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                           timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        return r.stdout.strip().replace("-", ":")
    except Exception:
        return ""


def quick_ack(transport) -> bool:
    """Подтверждать каждый пришедший пакет сразу, а не «через 40 мс или после второго пакета».
    Телефон шлёт движения тачпада мелкими пакетами 60 раз в секунду и придерживает следующий, пока не подтверждён
    предыдущий. Из-за задержки подтверждения в Windows движения приходили пачками по 2–3 штуки раз в 40–45 мс —
    курсор шёл рывками. (SIO_TCP_SET_ACK_FREQUENCY = 1 для этого соединения.)"""
    try:
        sock = transport.get_extra_info("socket")
        if sock is None:
            return False
        ws2 = ctypes.WinDLL("ws2_32")
        ws2.WSAIoctl.argtypes = [ctypes.c_size_t, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                                 ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p, ctypes.c_void_p]
        ws2.WSAIoctl.restype = ctypes.c_int
        val, ret = ctypes.c_int(1), ctypes.c_ulong(0)
        return ws2.WSAIoctl(sock.fileno(), 0x98000017, ctypes.byref(val), 4, None, 0, ctypes.byref(ret), None, None) == 0
    except Exception:
        return False


def show_pin_popup(pin: str, who: str):
    """Показывает PIN на мониторе ПК (окно само закроется через 20 секунд)."""
    text = {
        "ru": f"Телефон ({who}) пытается подключиться к Sofarium.\n\nPIN-код:   {pin}\n\nВведи его в приложении: вкладка «Настройки» → PIN.\n"
              f"(PIN всегда можно посмотреть на экране Sofarium: ⚙ Настройки → Телефон.)",
        "uk": f"Телефон ({who}) намагається підключитися до Sofarium.\n\nPIN-код:   {pin}\n\nВведи його в застосунку: вкладка «Налаштування» → PIN.\n"
              f"(PIN завжди можна подивитися на екрані Sofarium: ⚙ Налаштування → Телефон.)",
        "en": f"A phone ({who}) is trying to connect to Sofarium.\n\nPIN code:   {pin}\n\nEnter it in the app: Settings tab → PIN.\n"
              f"(You can always see the PIN on the Sofarium screen: ⚙ Settings → Phone.)"}[i18n.lang()]
    title = {"ru": "Sofarium — подключение телефона", "uk": "Sofarium — підключення телефону", "en": "Sofarium — phone connection"}[i18n.lang()]
    flags = 0x40 | 0x40000  # ICONINFO | TOPMOST — видно поверх окон, но фокус у игры не отбирает

    def run():
        u = ctypes.windll.user32
        try:
            u.MessageBoxTimeoutW(0, text, title, flags, 0, 20000)
        except Exception:
            u.MessageBoxW(0, text, title, flags)

    threading.Thread(target=run, daemon=True).start()


class WebRemoteServer:
    def __init__(self, router, user_name: str = "", steam_path: str = "",
                 pin: str = "", audio=None, usb=None, guard=None):
        self.router = router
        self.guard = guard or PinGuard(pin)
        self.usb = usb
        self.user_name = user_name or appconfig.windows_user_name()
        self.steam_path = steam_path
        self.pin = str(pin or "").strip()
        self.audio = audio
        self._ip = get_local_ip()
        self._ip_at = time.time()
        self.mac = ""
        self.hostname = socket.gethostname()
        self._last_pin_popup = 0.0
        import collections
        self._move_log = collections.deque(maxlen=8000)   # когда приходили движения тачпада с телефона (диагностика лагов)
        self.trusted_phones = self._load_trusted()
        self.guard.trusted = self.trusted_phones
        self._pairs, self._pair_cool, self._pair_lock = {}, {}, threading.Lock()   # просьбы телефонов о подключении
        self.couch_sockets = set()   # открытые диванные экраны
        self.remote_count = 0        # подключённые телефоны (WS пульта)
        self.input_sockets = set()   # те же соединения — чтобы ПК мог дать телефону команду
        from modules.couch_browser import CouchBrowser
        self.couch_browser = CouchBrowser()
        self.couch_browser.on_home = self._couch_focus_home
        # витрина «Недавно играли»: собираем заранее (обложки и новости догрузятся в фоне)
        threading.Thread(target=self._warm_showcase, daemon=True).start()
        self._state_task = None
        # Один поток для клавиатуры/кликов — сохраняет порядок нажатий и не блокирует сервер
        self.input_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="input")
        self.app = web.Application(middlewares=[self.cors_middleware, self.auth_middleware])
        self.app.on_startup.append(self._on_startup)
        self._setup_routes()
        threading.Thread(target=self._detect_mac, daemon=True).start()
        threading.Thread(target=self._discovery_server, daemon=True).start()

    # ------------------------------------------------------------------ infra

    @property
    def local_ip(self) -> str:
        """Адрес в домашней сети. Перечитывается раз в минуту: при автозапуске сеть поднимается позже сервера,
        а роутер может выдать компьютеру новый адрес."""
        if time.time() - self._ip_at > 60 or self._ip == "127.0.0.1":
            self._ip_at = time.time()
            ip = get_local_ip()
            if ip != self._ip:
                self._ip = ip
                threading.Thread(target=self._detect_mac, daemon=True).start()
        return self._ip

    def _detect_mac(self):
        mac = get_mac_for_ip(self._ip)
        self.mac = mac.splitlines()[0].strip() if mac else ""

    def _discovery_server(self):
        """Отвечает на широковещательный поиск ПК из приложения (без ввода IP вручную)."""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1" if os.environ.get("GAMEMASTER_LOCAL_ONLY") == "1" else "0.0.0.0", DISCOVERY_PORT))
        except OSError as e:
            print(f"[Discovery] Не удалось открыть порт {DISCOVERY_PORT}: {e}")
            return
        while True:
            try:
                data, addr = s.recvfrom(256)
            except ConnectionResetError:
                continue
            except OSError:
                time.sleep(0.2)     # сеть легла — не крутим пустой цикл на весь процессор
                continue
            if data.startswith(b"JARVIS_DISCOVER") and from_home(addr[0]):
                reply = json.dumps({"jarvis": VERSION, "name": self.hostname,
                                    "ip": self.local_ip, "port": 5050}).encode("utf-8")
                try:
                    s.sendto(reply, addr)
                except OSError:
                    pass

    def _request_pin(self, request) -> str:
        return request.headers.get("X-Jarvis-Pin") or request.query.get("pin", "")

    LOCAL_HOSTS = ("localhost:5050", "127.0.0.1:5050", "[::1]:5050")
    LOCAL_ORIGINS = ("http://localhost:5050", "http://127.0.0.1:5050")

    @staticmethod
    def _via_usb(request) -> bool:
        try:
            return request.transport.get_extra_info("sockname")[1] == USB_PORT
        except (AttributeError, TypeError, IndexError):
            return False

    def _origin_ok(self, request) -> bool:
        """Запрос не со страницы чужого сайта. Приложение — это file:// (Origin «null» или «file://»), браузер на телефоне —
        страница с этого же адреса. Host обязан быть адресом или именем этого ПК: иначе сайт, чьё имя подменили
        на адрес компьютера (DNS rebinding), сошёл бы за «свою» страницу."""
        host = request.headers.get("Host", "").lower()
        name = host.rsplit(":", 1)[0].strip("[]") if not host.endswith("]") else host.strip("[]")
        try:
            ipaddress.ip_address(name)
        except ValueError:
            if name not in ("localhost", self.hostname.lower(), self.hostname.lower() + ".local", self.hostname.lower() + ".lan"):
                return False
        origin = request.headers.get("Origin")
        return origin is None or origin.lower() in ("null", "file://", "http://" + host)

    def _is_local(self, request) -> bool:
        """Запрос с самого компьютера И от своих: экран Sofarium (страница с этого же адреса) или сам сервер.
        Раньше хватало адреса 127.0.0.1 — но тогда ЛЮБАЯ веб-страница, открытая в браузере на этом ПК
        (в том числе реклама на сайтах с фильмами), могла без PIN слать сюда команды: печатать, запускать, выключать."""
        if request.remote not in ("127.0.0.1", "::1"):
            return False
        if self._via_usb(request):
            return False                                    # это телефон по кабелю: выглядит как 127.0.0.1, но без PIN нельзя
        if request.headers.get("Host", "").lower() not in self.LOCAL_HOSTS:
            return False                                    # чужое имя, указывающее на 127.0.0.1 (DNS rebinding)
        origin = request.headers.get("Origin")
        if origin is not None and origin.lower() not in self.LOCAL_ORIGINS:
            return False                                    # запрос со страницы другого сайта
        site = request.headers.get("Sec-Fetch-Site", "same-origin").lower()
        if site in ("same-origin", "none"):
            return True
        # переход на сам экран из вкладки другого сайта (безвредная страница, действий не выполняет)
        return (request.method == "GET" and request.headers.get("Sec-Fetch-Mode") == "navigate"
                and request.path in ("/couch", "/loading"))

    # ---------- защита PIN от перебора — modules/pin_guard.py, общая со звуком
    def _auth_id(self, request):
        """(адрес, отдельный счётчик): у телефона по кабелю адрес 127.0.0.1 — считаем его отдельно."""
        return request.remote or "", ("usb:" if self._via_usb(request) else "")

    def _pin_locked(self, request) -> bool:
        return self.guard.locked(*self._auth_id(request))

    def is_authorized(self, request) -> bool:
        if self._is_local(request):
            return True
        if not self.pin:
            return True
        pin = self._request_pin(request)
        if not pin:
            return False
        cached = request.get("pin_ok")                      # /api/status спрашивает дважды — сверяем один раз
        if cached is None:
            ip, ch = self._auth_id(request)
            cached = request["pin_ok"] = self.guard.check(ip, pin, ch)
            if cached and ip and not ch and ip not in self.trusted_phones:
                self._trust(ip)   # телефон один раз ввёл верный PIN — запоминаем
        return cached

    # ---------- телефоны, которые уже подключались с верным PIN («инициализация была»)
    def _load_trusted(self) -> set:
        try:
            return set(appconfig.read().get("trusted_phones") or [])
        except Exception:
            return set()

    def _trust(self, ip: str):
        self.trusted_phones.add(ip)
        try:
            appconfig.update(trusted_phones=sorted(self.trusted_phones)[-20:])
            print(f"[Auth] Телефон {ip} запомнен — окно с PIN для него больше не появится.")
        except Exception as e:
            print(f"[Auth] Не удалось сохранить телефон: {e}")

    # ---------- подключение без ввода PIN: телефон просит, на компьютере отвечают «Да» (геймпадом на диване или в окне)
    # PIN отдаётся телефону только после «Да» на самом компьютере, так что чужой в той же сети без разрешения не войдёт.
    # Защита от подбора PIN (pin_guard) остаётся как была.
    def _pair_gc(self, now: float):
        for pid, p in list(self._pairs.items()):
            if p["state"] == "wait" and now - p["at"] > PAIR_TTL:
                p["state"] = "expired"
                self._pair_cool[p["src"]] = max(self._pair_cool.get(p["src"], 0.0), now + PAIR_RETRY_PAUSE)
                self._pair_closed(pid)
            if now - p["at"] > PAIR_TTL + 120:
                self._pairs.pop(pid, None)            # телефон так и не забрал ответ
        for src, until in list(self._pair_cool.items()):
            if until < now:
                self._pair_cool.pop(src, None)

    def _pair_closed(self, pid: str):
        """Ответили (или время вышло): закрыть окно на диване и окно Windows, если оно ещё висит."""
        if getattr(self, "_loop", None):
            asyncio.run_coroutine_threadsafe(self._couch_broadcast({"type": "pair_done", "id": pid}), self._loop)
        title = PAIR_TITLE.get(i18n.lang(), PAIR_TITLE["en"])
        u = ctypes.windll.user32
        hwnd = u.FindWindowW("#32770", title)
        pid_out = ctypes.c_ulong(0)
        if hwnd:
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_out))
            if pid_out.value == os.getpid():
                u.PostMessageW(hwnd, 0x0111, 7, 0)    # WM_COMMAND «Нет»: ответ уже записан, этот нажим ничего не изменит

    def pair_answer(self, pid: str, yes: bool, how: str = "") -> bool:
        with self._pair_lock:
            p = self._pairs.get(pid)
            if not p or p["state"] != "wait":
                return False
            now = time.time()
            if now - p["at"] > PAIR_TTL:
                return False
            p["state"] = "yes" if yes else "no"
            if yes:
                if not p["usb"]:
                    self._trust(p["ip"])
            else:
                self._pair_cool[p["src"]] = now + PAIR_DENY_PAUSE
        print(f"[Auth] Телефон «{p['device']}» ({p['ip']}): {'разрешено' if yes else 'отказано'}{' — ' + how if how else ''}.")
        self._pair_closed(pid)
        return True

    def _pair_dialog(self, pid: str, device: str, ip: str):
        """Окно Windows «Подключить телефон?» — когда экран дивана не впереди (игра, рабочий стол, сайт).
        По умолчанию выбрано «Нет»: случайный Enter не пустит чужого."""
        text = {"ru": f"Телефон «{device}» ({ip}) просит подключиться к Sofarium.\n\n"
                      f"Подключить? После этого он сможет управлять компьютером и слушать его звук.",
                "uk": f"Телефон «{device}» ({ip}) просить підключитися до Sofarium.\n\n"
                      f"Підключити? Після цього він зможе керувати комп'ютером і слухати його звук.",
                "en": f"The phone “{device}” ({ip}) wants to connect to Sofarium.\n\n"
                      f"Allow it? It will be able to control this PC and hear its sound."}[i18n.lang()]
        title = PAIR_TITLE.get(i18n.lang(), PAIR_TITLE["en"])
        flags = 0x4 | 0x20 | 0x100 | 0x40000   # Да/Нет · вопрос · «Нет» по умолчанию · поверх окон (фокус у игры не отбирает)

        def run():
            u = ctypes.windll.user32
            try:
                r = u.MessageBoxTimeoutW(0, text, title, flags, 0, int(PAIR_TTL * 1000))
            except Exception:
                r = u.MessageBoxW(0, text, title, flags)
            if r in (6, 7):
                self.pair_answer(pid, r == 6, "в окне Windows")

        threading.Thread(target=run, daemon=True).start()

    async def handle_pair(self, request):
        """Телефон просит подключения. Ответ: id просьбы; дальше телефон спрашивает /api/pair/status."""
        if not self.pin:
            return web.json_response({"ok": True, "state": "yes", "pin": "", "pc": self.hostname})
        ip, ch = self._auth_id(request)
        if not ip or (ip in ("127.0.0.1", "::1") and not ch):
            return web.json_response({"ok": False, "state": "no"}, status=403)
        if self._pin_locked(request):
            return web.json_response({"ok": False, "state": "locked"})
        body = await self._body(request)
        device = re.sub(r"[^\w .,()+\-]", "", str(body.get("device") or ""))[:40].strip() or ip
        src, now = ch + ip, time.time()
        with self._pair_lock:
            self._pair_gc(now)
            for pid, p in self._pairs.items():
                if p["src"] == src and p["state"] == "wait":
                    return web.json_response({"ok": True, "id": pid, "state": "wait", "ttl": PAIR_TTL})
            wait = self._pair_cool.get(src, 0.0) - now
            if wait > 0:
                return web.json_response({"ok": False, "state": "denied", "wait": int(wait) + 1})
            if any(p["state"] == "wait" for p in self._pairs.values()):
                return web.json_response({"ok": False, "state": "busy"})   # на ПК уже висит другая просьба
            pid = secrets.token_urlsafe(18)
            self._pairs[pid] = {"src": src, "ip": ip, "usb": bool(ch), "device": device, "state": "wait", "at": now}
        print(f"[Auth] Телефон «{device}» ({ip}) просит подключения — спрашиваю на компьютере.")
        await self._couch_broadcast({"type": "pair", "id": pid, "device": device, "ttl": PAIR_TTL})
        couch_front = False
        try:
            home = couch.find_couch_window()
            couch_front = bool(home) and int(home) == int(windows.user32.GetForegroundWindow() or 0)
        except Exception:
            pass
        if not couch_front:
            self._pair_dialog(pid, device, ip)
        return web.json_response({"ok": True, "id": pid, "state": "wait", "ttl": PAIR_TTL})

    async def handle_pair_status(self, request):
        ip, ch = self._auth_id(request)
        pid = str((await self._body(request)).get("id") or "")
        with self._pair_lock:
            self._pair_gc(time.time())
            p = self._pairs.get(pid)
            if not p or p["src"] != ch + ip:
                return web.json_response({"ok": False, "state": "gone"})
            if p["state"] == "wait":
                return web.json_response({"ok": True, "state": "wait"})
            self._pairs.pop(pid, None)                # ответ отдаём один раз
        if p["state"] == "yes":
            return web.json_response({"ok": True, "state": "yes", "pin": self.pin, "pc": self.hostname})
        return web.json_response({"ok": False, "state": p["state"],
                                  "wait": int(PAIR_DENY_PAUSE) if p["state"] == "no" else int(PAIR_RETRY_PAUSE)})

    async def handle_couch_pair(self, request):
        """Ответ с экрана дивана (A — да, B — нет). Только с самого компьютера."""
        if not self._is_local(request):
            return web.json_response({"ok": False}, status=403)
        body = await self._body(request)
        ok = await self._run(self.pair_answer, str(body.get("id") or ""), bool(body.get("yes")), "на экране дивана")
        return web.json_response({"ok": ok})

    @web.middleware
    async def cors_middleware(self, request, handler):
        if not from_home(request.remote):                   # не из своей сети — не отвечаем даже «нужен PIN»
            return web.Response(status=403)
        if not self._origin_ok(request):
            return web.json_response({"ok": False, "message": "Запрос с чужой страницы."}, status=403)
        if request.method == "OPTIONS":
            response = web.Response(status=200)
        else:
            try:
                response = await handler(request)
            except web.HTTPException as ex:
                response = ex
            except Exception as e:
                print(f"[WebRemote] Ошибка {request.path}: {e}")
                response = web.json_response({"ok": False, "message": f"Ошибка: {e}"}, status=500)
        if not isinstance(response, web.WebSocketResponse):
            response.headers["Access-Control-Allow-Origin"] = request.headers.get("Origin") or "null"
            response.headers["Vary"] = "Origin"
            response.headers["X-Frame-Options"] = "DENY"    # наш экран нельзя спрятать внутри чужой страницы
            response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Jarvis-Pin, X-Sofarium-Pair"
        return response

    @web.middleware
    async def auth_middleware(self, request, handler):
        if (request.method == "OPTIONS" or request.path in PUBLIC_PATHS or request.path.startswith(PUBLIC_PREFIXES)
                or self.is_authorized(request)):
            return await handler(request)
        now = time.time()
        ip = request.remote or ""
        if self._pin_locked(request):
            return web.json_response({"ok": False, "auth": False, "locked": True,
                                      "message": "Слишком много неверных PIN — подожди немного и попробуй снова."}, status=401)
        # знакомый телефон (уже вводил PIN) — окно с PIN на мониторе не показываем; он просто получит 401
        if ip in self.trusted_phones:
            return web.json_response({"ok": False, "auth": False, "message": "Нужен PIN-код."}, status=401)
        # Окно с PIN — только нашему приложению (оно всегда шлёт заголовок X-Jarvis-Pin, пусть и пустой) и не с самого ПК:
        # иначе его вызывал бы любой сканер сети или значок сайта в браузере. И не чаще раза в 2 минуты.
        # Новое приложение (X-Sofarium-Pair) само просит подключения через /api/pair — окно с PIN ему не нужно.
        from_app = ("X-Jarvis-Pin" in request.headers or "pin" in request.query) and "X-Sofarium-Pair" not in request.headers
        if from_app and ip not in ("127.0.0.1", "::1") and now - self._last_pin_popup > 120:
            self._last_pin_popup = now
            print(f"[Auth] Телефон {ip} без PIN — показываю PIN на экране ПК.")
            show_pin_popup(self.pin, ip)
        return web.json_response({"ok": False, "auth": False,
                                  "message": "Нужен PIN-код: он на экране ПК (Sofarium → ⚙ Настройки → Телефон)."},
                                 status=401)

    async def _body(self, request) -> dict:
        try:
            if request.can_read_body:
                data = await request.json()
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    async def _run(self, func, *args, **kwargs):
        """Блокирующие действия (запуск программ, поиск окон) — в фоновом потоке."""
        return await asyncio.to_thread(func, *args, **kwargs)

    async def _run_input(self, func, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.input_exec, func, *args)

    @staticmethod
    def ok(message: str = "", **extra):
        return web.json_response({"ok": True, "message": message, **extra})

    # ------------------------------------------------------------------ routes

    def _setup_routes(self):
        r = self.app.router
        r.add_get("/", self.handle_index)
        r.add_get("/manifest.json", lambda req: web.json_response(MANIFEST_JSON))
        r.add_get("/sw.js", lambda req: web.Response(text=SERVICE_WORKER_JS, content_type="application/javascript"))
        r.add_get("/gamemaster.png", self.handle_icon)
        r.add_get("/i18n.js", self.handle_i18n)
        r.add_get("/download/gamemaster.apk", self.handle_download_apk)
        r.add_get("/jarvis.png", self.handle_icon)
        r.add_get("/download/jarvis.apk", self.handle_download_apk)
        r.add_get("/api/status", self.handle_status)
        r.add_post("/api/pair", self.handle_pair)
        r.add_post("/api/pair/status", self.handle_pair_status)
        r.add_post("/api/couch/pair", self.handle_couch_pair)
        r.add_post("/api/command", self.handle_command)

        # ТВ и экраны
        r.add_post("/api/tv/on", self.handle_tv_on)
        r.add_post("/api/tv/off", self.simple(tv.turn_off_tv))
        r.add_post("/api/tv/clone", self.simple(lambda user_name: tv.turn_on_tv(mode="clone", user_name=user_name)))

        # Приложения
        r.add_post("/api/open/youtube", self.handle_open_query(media.play_youtube_video))
        r.add_post("/api/open/steam", self.handle_open_steam)
        r.add_post("/api/app/launch", self.handle_app_launch)

        # Медиа и звук
        r.add_post("/api/media/play_pause", self.simple(system.press_play))
        r.add_post("/api/media/fullscreen", self.simple(system.toggle_fullscreen))
        r.add_post("/api/media/forward", self.simple(system.seek_forward))
        r.add_post("/api/media/backward", self.simple(system.seek_backward))
        r.add_post("/api/media/next", self.simple(system.next_video))
        r.add_post("/api/media/back", self.simple(system.navigate_back))
        r.add_post("/api/media/volume/up", self.handle_volume("up"))
        r.add_post("/api/media/volume/down", self.handle_volume("down"))
        r.add_post("/api/media/volume/mute", self.simple(system.volume_mute))
        r.add_post("/api/media/key", self.handle_media_key)
        r.add_post("/api/media/close_tab", self.simple(system.close_tab))
        r.add_post("/api/media/close_window", self.simple(system.close_window))

        # Диван / окна / ошибки
        r.add_post("/api/couch/start", self.handle_couch_start)
        r.add_post("/api/steam/focus", self.handle_steam_focus)
        r.add_get("/api/windows", self.handle_windows_list)
        r.add_post("/api/windows/focus", self.handle_window_action("focus"))
        r.add_post("/api/windows/close", self.handle_window_action("close"))
        r.add_post("/api/windows/kill", self.handle_window_action("kill"))
        r.add_post("/api/windows/kill_foreground", self.handle_kill_foreground)
        r.add_get("/api/dialogs", self.handle_dialogs)
        r.add_post("/api/dialogs/dismiss", self.handle_dismiss)
        r.add_post("/api/power/{action}", self.handle_power)
        r.add_get("/api/audio/status", self.handle_audio_status)
        r.add_get("/api/diag/moves", self.handle_diag_moves)

        # Мышь (HTTP — запасной вариант, основной — WebSocket)
        r.add_post("/api/mouse/move", self.handle_mouse_move)
        r.add_post("/api/mouse/click", self.handle_mouse_click)
        r.add_post("/api/mouse/down", self.handle_mouse_btn(True))
        r.add_post("/api/mouse/up", self.handle_mouse_btn(False))
        r.add_post("/api/mouse/scroll", self.handle_mouse_scroll)
        r.add_post("/api/mouse/release", self.handle_mouse_release)

        # Клавиатура
        r.add_post("/api/keyboard/type", self.handle_keyboard_type)
        r.add_post("/api/keyboard/key", self.handle_keyboard_key)
        r.add_post("/api/keyboard/edit", self.handle_keyboard_edit)

        # Диванный экран на мониторе
        r.add_get("/couch", self.handle_couch_page)
        r.add_get("/loading", self.handle_loading_page)
        r.add_get("/couch/assets/{name}", self.handle_couch_file("assets"))
        r.add_get("/couch/bg/{name}", self.handle_couch_file("backgrounds"))
        r.add_get("/couch/avatars/{name}", self.handle_couch_file("avatars"))
        r.add_get("/couch/chars/{name}", self.handle_couch_file("chars"))
        r.add_get("/couch/wall/{name}", self.handle_couch_file("wallpapers"))
        r.add_get("/couch/wallthumb/{name}", self.handle_couch_file(os.path.join("wallpapers", "thumbs")))
        r.add_post("/api/couch/wallpaper", self.handle_couch_wallpaper_upload)
        r.add_post("/api/couch/wallpaper/delete", self.handle_couch_wallpaper_delete)
        r.add_post("/api/couch/avatar", self.handle_couch_avatar_upload)
        r.add_get("/api/couch/backgrounds", self.handle_couch_backgrounds)
        r.add_get("/ws/couch", self.handle_couch_ws)
        r.add_get("/api/couch/data", self.handle_couch_data)
        r.add_get("/api/couch/tiles", self.handle_couch_tiles)
        r.add_post("/api/couch/tiles", self.handle_couch_tiles)
        r.add_get("/api/couch/art/{appid}", self.handle_couch_art)
        r.add_get("/api/couch/icon/{sid}", self.handle_couch_icon)
        r.add_post("/api/couch/launch", self.handle_couch_launch)
        r.add_post("/api/couch/home", self.handle_couch_home)
        r.add_post("/api/music/{cmd}", self.handle_music)
        r.add_post("/api/couch/site_menu", self.handle_site_menu)
        r.add_post("/api/couch/game_overlay", self.handle_game_overlay)
        r.add_get("/api/couch/overlay_shot", self.handle_overlay_shot)
        r.add_post("/api/couch/resume_game", self.handle_resume_game)
        r.add_post("/api/couch/close_game", self.handle_close_game)
        r.add_get("/api/couch/games", self.handle_couch_games)
        r.add_get("/api/couch/game_art/{key}/{kind}", self.handle_couch_game_art)
        r.add_post("/api/couch/game", self.handle_couch_game)
        r.add_post("/api/couch/open_news", self.handle_couch_open_news)
        r.add_post("/api/couch/screen/open", self.handle_couch_screen_open)
        r.add_post("/api/couch/screen/close", self.handle_couch_screen_close)
        r.add_post("/api/couch/nav", self.handle_couch_nav)
        r.add_post("/api/couch/hdr", self.handle_couch_hdr)
        r.add_get("/api/couch/settings", self.handle_couch_settings)
        r.add_post("/api/couch/settings", self.handle_couch_settings)
        r.add_get("/api/update", self.handle_update)
        r.add_post("/api/update", self.handle_update)
        r.add_get("/api/audio/outputs", self.handle_audio_outputs)
        r.add_post("/api/audio/output", self.handle_audio_output_set)
        r.add_get("/api/volume", self.handle_volume_get)
        r.add_post("/api/volume/set", self.handle_volume_set)

        # Быстрый канал ввода
        r.add_get("/ws/input", self.handle_input_ws)
        r.add_get("/ws/mouse", self.handle_input_ws)  # совместимость со старым приложением

    # ------------------------------------------------------------------ generic

    def simple(self, func):
        async def handler(request):
            reply = await self._run(func, user_name=self.user_name)
            return self.ok(reply)
        return handler

    # ------------------------------------------------------------------ static

    async def handle_index(self, request):
        try:
            with open(INDEX_HTML_PATH, "r", encoding="utf-8") as f:
                html = f.read()
        except OSError:
            html = "<h1>Sofarium</h1>"
        return web.Response(text=html, content_type="text/html", charset="utf-8")

    async def handle_i18n(self, request):
        """Словарь и переводчик страниц (modules/i18n.py пользуется тем же файлом)."""
        if not os.path.isfile(i18n.PATH):
            return web.Response(text="", content_type="application/javascript")
        return web.FileResponse(i18n.PATH, headers={"Content-Type": "application/javascript; charset=utf-8", "Cache-Control": "no-cache"})

    async def handle_icon(self, request):
        icon_path = next((p for p in (os.path.join(ROOT_DIR, "gamemaster.png"), os.path.join(ROOT_DIR, "jarvis.png")) if os.path.isfile(p)), "")
        if os.path.exists(icon_path):
            return web.FileResponse(icon_path)
        return web.Response(status=404)

    async def handle_download_apk(self, request):
        candidates = [
            os.path.join(ROOT_DIR, "gamemaster.apk"),
            os.path.join(ROOT_DIR, "jarvis.apk"),
            os.path.join(ROOT_DIR, "GameMasterAndroid", "app", "build", "outputs", "apk", "debug", "app-debug.apk"),
        ]
        existing = [p for p in candidates if os.path.exists(p)]
        if not existing:
            return web.Response(status=404, text="APK файл не найден.")
        newest = max(existing, key=os.path.getmtime)
        return web.FileResponse(newest, headers={
            "Content-Type": "application/vnd.android.package-archive",
            "Content-Disposition": 'attachment; filename="Sofarium.apk"',
        })

    async def handle_status(self, request):
        authorized = self.is_authorized(request)
        out = {
            "status": "online",
            "assistant": "GameMaster",
            "version": VERSION,
            "pc": self.hostname,
            "ip": self.local_ip,
            "auth_required": bool(self.pin),
            "authorized": authorized,
            "locked": self._pin_locked(request),
            "pair": True,       # умеет подключать телефон по «Да» на компьютере, без ввода PIN
            "apk": APK_VERSION,
        }
        if authorized:      # имя, MAC, состояние звука и экрана — только своим
            out.update(user=self.user_name, mac=self.mac, tv=tv.configured(),
                       tiles=[{k: t[k] for k in ("id", "title", "color", "icon")} for t in await self._run(self._tiles_sync)],
                       audio=self.audio.status() if self.audio else {"available": False},
                       usb=self.usb.status() if self.usb else {"available": False},
                       couch={"open": couch.couch_window_exists(), "active": bool(_load_couch_state().get("active"))})
        return web.json_response(out)

    async def handle_update(self, request):
        """Автообновление: состояние; POST {"action": "now"} — проверить и поставить сразу (только с самого компьютера)."""
        up = getattr(self, "updater", None)
        if not up or not up.enabled():
            return web.json_response({"ok": True, "enabled": False, "current": VERSION})
        if request.method == "POST":
            if not self._is_local(request):
                return web.json_response({"ok": False}, status=403)
            up.request()
        return web.json_response({"ok": True, **up.status()})

    def update_busy(self) -> str:
        """Почему сейчас нельзя перезапускать сервер ради обновления ("" — можно)."""
        if self.remote_count or self.couch_sockets or couch.couch_window_exists():
            return "Sofarium используется"
        if self.audio and self.audio.has_clients():
            return "звук идёт на телефон"
        from modules import now_playing
        if now_playing.current(max_age=20.0):
            return "идёт игра"
        from modules.game_focus import FOCUS
        return "программы на паузе" if FOCUS.frozen else ""

    async def handle_diag_moves(self, request):
        """Диагностика «лагает курсор с телефона»: времена прихода движений тачпада (только для самого компьютера)."""
        if not self._is_local(request):
            return web.json_response({"ok": False}, status=403)
        data = list(self._move_log)
        if request.query.get("clear"):
            self._move_log.clear()
        return web.json_response({"ok": True, "now": time.perf_counter(), "moves": data})

    async def handle_command(self, request):
        data = await self._body(request)
        cmd = str(data.get("command", "")).strip()
        if not cmd:
            return web.json_response({"ok": False, "message": "Пустая команда."})
        print(f"[WebRemote] Команда: '{cmd}'")
        ok, reply = await self._run(self.router.route, cmd)
        return web.json_response({"ok": ok, "message": reply})

    # ------------------------------------------------------------------ TV / apps

    async def handle_tv_on(self, request):
        mode = (await self._body(request)).get("mode", "clone")
        print(f"[WebRemote] Экран/ТВ: mode={mode}")
        reply = await self._run(tv.turn_on_tv, mode=mode, user_name=self.user_name)
        return self.ok(reply)

    def handle_open_query(self, func):
        async def handler(request):
            q = str((await self._body(request)).get("query", "")).strip()
            print(f"[WebRemote] {func.__name__}: '{q}'")
            reply = await self._run(func, query=q, user_name=self.user_name)
            return self.ok(reply)
        return handler

    async def handle_open_steam(self, request):
        self._steam_launch_at = time.time()   # сторож не закроет стартовое окно Steam
        self._launch_grace_until = time.time() + 25
        reply = await self._run(media.open_steam_bigpicture, steam_path=self.steam_path, user_name=self.user_name)
        windows.wait_and_focus_big_picture(timeout=30)
        return self.ok(reply)

    async def handle_app_launch(self, request):
        name = str((await self._body(request)).get("name", "")).strip()
        self._launch_grace_until = time.time() + 25   # пока приложение стартует, диван не лезет вперёд
        ok, reply = await self._run(system.launch_app_or_shortcut, name, user_name=self.user_name)
        return web.json_response({"ok": ok, "message": reply})

    # ------------------------------------------------------------------ media

    def handle_volume(self, direction: str):
        async def handler(request):
            steps = int((await self._body(request)).get("steps", 5))
            steps = max(1, min(steps, 50))
            func = system.volume_up if direction == "up" else system.volume_down
            reply = await self._run_input(lambda: func(steps=steps, user_name=self.user_name))
            vol = await self._run(couch.get_volume)
            await self._couch_broadcast({"type": "volume", "volume": vol})
            if vol.get("level") is not None:
                reply = f"Громкость ПК: {vol['level']}%"
            return self.ok(reply)
        return handler

    async def handle_media_key(self, request):
        key = str((await self._body(request)).get("key", "")).lower()
        allowed = {"mediaplaypause", "medianext", "mediaprev", "mediastop", "volumeup", "volumedown", "volumemute"}
        if key not in allowed:
            return web.json_response({"ok": False, "message": "Неизвестная медиа-клавиша."})
        await self._run_input(winput.press_key, key)
        return self.ok()

    # ------------------------------------------------------------------ couch / windows

    async def handle_couch_start(self, request):
        """Кнопка «Режим Диван» на телефоне: диванный экран на мониторе (+ крупный масштаб)."""
        return await self.handle_couch_screen_open(request)

    async def handle_steam_focus(self, request):
        ok = await self._run(windows.focus_steam_big_picture)
        if ok:
            return self.ok("Big Picture на переднем плане.")
        return web.json_response({"ok": False, "message": "Окно Big Picture не найдено. Нажмите «Steam», чтобы запустить."})

    async def handle_windows_list(self, request):
        items = await self._run(windows.list_windows)
        return web.json_response({"ok": True, "windows": items})

    def handle_window_action(self, action: str):
        async def handler(request):
            wid = (await self._body(request)).get("id")
            if not wid:
                return web.json_response({"ok": False, "message": "Не указано окно."})
            if action == "focus":
                ok = await self._run(windows.focus_window, wid)
                return web.json_response({"ok": ok, "message": "Переключил окно." if ok else "Windows не дал переключить окно."})
            if action == "close":
                ok = await self._run(windows.close_window_by_id, wid)
                return web.json_response({"ok": ok, "message": "Окно закрыто." if ok else "Окно не найдено."})
            ok, msg = await self._run(windows.kill_window_process, wid)
            print(f"[WebRemote] Kill: {msg}")
            return web.json_response({"ok": ok, "message": msg})
        return handler

    async def handle_kill_foreground(self, request):
        ok, msg = await self._run(windows.kill_foreground)
        print(f"[WebRemote] Kill foreground: {msg}")
        return web.json_response({"ok": ok, "message": msg})

    async def handle_dialogs(self, request):
        items = await self._run(windows.find_dialogs)
        return web.json_response({"ok": True, "dialogs": items})

    async def handle_dismiss(self, request):
        key = str((await self._body(request)).get("key", "enter")).lower()
        if key not in ("enter", "escape", "space"):
            key = "enter"
        ok, msg = await self._run(windows.dismiss_dialog, key)
        print(f"[WebRemote] Dismiss: {msg}")
        return web.json_response({"ok": ok, "message": msg})

    async def handle_power(self, request):
        action = request.match_info["action"]
        print(f"[WebRemote] Питание: {action}")
        if action in ("doze", "display_off") and getattr(self, "doze", None):
            msg = await self._run(self.doze.enter)   # «умный сон»: экран + экономия + авто-сон
            return self.ok(msg)
        ok, msg = await self._run(windows.power_action, action)
        return web.json_response({"ok": ok, "message": msg})

    async def handle_audio_status(self, request):
        return web.json_response(self.audio.status() if self.audio else {"available": False})

    # ------------------------------------------------------------------ диванный экран

    # --- вызовы из других потоков (умный сон и т.п.)
    def call_soon(self, msgs: dict):
        """Разослать сообщения телефонам/диванному экрану из любого потока."""
        loop = getattr(self, "_loop", None)
        if not loop:
            return
        if msgs.get("phones"):
            asyncio.run_coroutine_threadsafe(self._phones_broadcast(msgs["phones"]), loop)
        if msgs.get("couch"):
            asyncio.run_coroutine_threadsafe(self._couch_broadcast(msgs["couch"]), loop)

    def pause_couch_videos(self):
        loop = getattr(self, "_loop", None)
        if loop:
            asyncio.run_coroutine_threadsafe(self.couch_browser.pause_all(), loop)

    async def _on_startup(self, app):
        self._loop = asyncio.get_running_loop()
        # Windows шумит ConnectionResetError, когда телефон/браузер резко рвёт соединение — это норма
        loop = asyncio.get_running_loop()
        default = loop.get_exception_handler()

        def quiet_handler(lp, ctx):
            if isinstance(ctx.get("exception"), (ConnectionResetError, ConnectionAbortedError)):
                return
            if default:
                default(lp, ctx)
            else:
                lp.default_exception_handler(ctx)

        loop.set_exception_handler(quiet_handler)
        await self._run(self._restore_scale_if_stale)
        self._state_task = asyncio.create_task(self._couch_loop())

    def _restore_scale_if_stale(self):
        """Если сервер падал, пока был открыт диванный экран: сессия активна — сторож вернёт экран,
        иначе возвращаем масштаб."""
        st = _load_couch_state()
        if st.get("active"):
            return
        if st.get("original_scale") and not couch.find_couch_window():
            res = display_scale.set_scale(int(st["original_scale"]))
            print(f"[Couch] Восстановил масштаб экрана после перезапуска: {res}%")
            _save_couch_state({})

    def _couch_open_sync(self, scale):
        msg = couch.open_couch_screen()
        st = _load_couch_state()
        st["active"] = True   # диван «держится», пока не нажмут «Выйти»
        if scale:
            if not st.get("original_scale"):
                cur = display_scale.get_scale()
                if cur:
                    st["original_scale"] = cur
            applied = display_scale.set_scale(int(scale))
            if applied:
                st["couch_scale"] = applied
                msg += f" Масштаб {applied}%."
        _save_couch_state(st)
        threading.Timer(2.5, couch.park_cursor).start()
        return msg

    def _couch_restore_scale(self):
        """Кнопка «Выйти»: сессия дивана закончена, масштаб возвращаем."""
        st = _load_couch_state()
        _save_couch_state({})
        if st.get("original_scale"):
            res = display_scale.set_scale(int(st["original_scale"]))
            print(f"[Couch] Диванный экран закрыт — масштаб возвращён: {res}%")
            return res
        return None

    # --- сторож: диван не даёт «вывалиться» на пустой рабочий стол
    _guard_calm = 0
    _guard_missing = 0
    _guard_blank = 0
    _steam_launch_at = 0.0
    _launch_grace_until = 0.0
    _was_hidden = False

    _scale_checked = 0.0

    def _guard_fix_scale(self, st):
        """XBOX mode (и некоторые игры) сбрасывают масштаб Windows на 100% — диван становится мелким.
        Когда диван снова на экране — возвращаем его масштаб (не чаще раза в 20 с)."""
        want = st.get("couch_scale")
        if not want or time.time() - self._scale_checked < 20:
            return
        self._scale_checked = time.time()
        try:
            cur = display_scale.get_scale()
            if cur and int(cur) != int(want):
                res = display_scale.set_scale(int(want))
                print(f"[Couch] Сторож: масштаб сбился ({cur}%) — вернул {res}%")
        except Exception as e:
            print(f"[Couch] Сторож: масштаб: {e}")

    def _fast_unhide(self):
        """Вышли из XBOX mode — диван появился: сразу вперёд (не ждём следующего хода сторожа)."""
        if not _load_couch_state().get("active"):
            return
        h = couch.find_couch_window()
        if not h:
            return
        if self._was_hidden:
            # только что вышли из XBOX mode: Windows ещё ~1 с может вывести вперёд рабочий стол —
            # 2 с следим и сразу возвращаем диван
            self._was_hidden = False
            self._unhide_watch_until = time.time() + 2.0
            self._launch_grace_until = 0.0   # запуск Xbox давно закончился — его «отсрочка» больше не нужна
            if windows.user32.GetForegroundWindow() != h:
                windows.focus_window(h)
                couch.park_cursor()
            return
        fg = windows.user32.GetForegroundWindow()
        if fg != h and couch.is_desktop_window(fg):
            windows.focus_window(h)

    _unhide_watch_until = 0.0

    @staticmethod
    def _game_running_cached() -> bool:
        try:
            from modules import now_playing
            return bool(now_playing.current(max_age=5.0))
        except Exception:
            return False

    def _couch_guard_sync(self):
        from modules.couch_auto import is_locked
        st = _load_couch_state()
        if not st.get("active") or is_locked():
            self._guard_calm = self._guard_missing = 0
            return
        h = couch.find_couch_window()
        if not h and couch.couch_window_exists():
            # окно есть, но спрятано (XBOX mode прячет все окна) — не мешаем, пока ты в XBOX mode / в игре.
            # Но если впереди уже голый рабочий стол — XBOX mode закрыт, а Windows забыла показать диван
            self._guard_missing = 0
            self._was_hidden = True
            fg = windows.user32.GetForegroundWindow()
            tray = couch.taskbar_shown()
            xbox_left = couch.is_xbox_app_window(fg) and tray and not couch.is_fullscreen_window(fg)
            diag = (windows._exe(windows._pid(fg)) if fg else "-", windows._title(fg) if fg else "", tray)
            if diag != getattr(self, "_hidden_diag", None):   # для разбора: что на экране, пока диван спрятан
                self._hidden_diag = diag
                print(f"[Couch] Диван спрятан: впереди {diag[0]} «{diag[1]}», панель задач {'видна' if tray else 'скрыта'}")
            if xbox_left and time.time() >= self._launch_grace_until:
                # XBOX mode закрыли, а впереди осталось обычное окно приложения Xbox — сворачиваем его, диван вперёд
                self._guard_xbox = getattr(self, "_guard_xbox", 0) + 1
                if self._guard_xbox >= 3:   # ~1,5 с
                    self._guard_xbox = 0
                    print("[Couch] Сторож: XBOX mode закрыт, впереди осталось окно Xbox — сворачиваю, возвращаю Sofarium")
                    windows.user32.ShowWindow(fg, 6)   # SW_MINIMIZE
                    time.sleep(0.3)
                    couch.recover_hidden_couch()
                return
            self._guard_xbox = 0
            if couch.is_desktop_window(fg) and time.time() >= self._launch_grace_until:
                self._guard_calm += 1
                # настоящий рабочий стол — ~1,5 с; «никто не в фокусе» бывает и внутри XBOX mode
                # (игра запускается) — тогда ждём дольше, ~10 с
                if self._guard_calm >= (3 if fg else 20):
                    self._guard_calm = 0
                    couch.recover_hidden_couch()
            else:
                self._guard_calm = 0
            return
        if h and self._was_hidden:
            # вышли из XBOX mode — диван сразу вперёд, чтобы не мелькал рабочий стол (+2 с присмотра)
            self._fast_unhide()
            return
        if not h:
            # окно дивана закрылось само (или его закрыли не кнопкой «Выйти») — открываем заново
            self._guard_missing += 1
            if self._guard_missing >= 6:   # ~3 с (шаг сторожа — 0,5 с)
                self._guard_missing = 0
                print("[Couch] Сторож: диванный экран пропал — открываю заново")
                couch.open_couch_screen()
                threading.Timer(2.5, couch.park_cursor).start()
            return
        self._guard_missing = 0
        fg = windows.user32.GetForegroundWindow()
        if fg == h:
            self._guard_calm = 0
            self._guard_fix_scale(st)
            return
        blank_title = windows._title(fg).strip().lower() if fg else "x"
        if couch.is_couch_site_window(fg) and (not blank_title or blank_title.startswith(("about:blank", "новая вкладка", "new tab"))):
            # из YouTube TV вышли его собственным «Выход» — осталось пустое окно браузера на весь экран
            self._guard_blank += 1
            if self._guard_blank >= 16:   # ~8 с (сайт при открытии тоже секунду-две пустой)
                self._guard_blank = 0
                print("[Couch] Сторож: пустое окно сайта — закрываю, возвращаю Sofarium")
                couch.go_home_from_site(fg)
            return
        self._guard_blank = 0
        if self._steam_launch_at and windows.find_window(["big picture"]):
            self._steam_launch_at = 0.0   # Big Picture запустился — дальше окно магазина после выхода убираем как обычно
        if couch.is_steam_desktop_window(fg) and time.time() - self._steam_launch_at < 60:
            # Steam только что запускали: при старте он сам показывает окно магазина, а потом
            # открывает Big Picture — если закрыть окно сейчас, Big Picture не запустится
            self._guard_calm = 0
            return
        if couch.is_steam_desktop_window(fg) and (time.time() < self._launch_grace_until or self._game_running_cached()):
            # игра запускается или уже идёт — окна Steam не трогаем (там бывают вопросы о запуске игры)
            self._guard_calm = 0
            return
        if couch.is_steam_desktop_window(fg):
            # вышли из Big Picture, а вылез магазин Steam — прячем его в трей и возвращаем диван
            print("[Couch] Сторож: после Big Picture вылез магазин Steam — убираю, возвращаю диван")
            windows.close_window_by_id(fg)
            time.sleep(0.4)
            windows.focus_window(h)
            couch.park_cursor()
            self._guard_calm = 0
            return
        if couch.is_desktop_window(fg):
            if time.time() < self._launch_grace_until:
                self._guard_calm = 0     # игра/приложение ещё запускается (лаунчер → игра, заставки, UAC)
                return
            if not fg:
                # «Никто не в фокусе», но сверху уже чьё-то окно (игра запустилась из фона и не получила
                # фокус) — отдаём фокус ей, а не дивану
                top = next((x for x in windows.list_windows()
                            if x["exe"].lower() not in ("explorer.exe", "claude.exe")), None)
                if top and top["id"] != int(h):
                    self._guard_calm += 1
                    if self._guard_calm >= 6:   # ~3 с
                        self._guard_calm = 0
                        print(f"[Couch] Сторож: окно «{top['title']}» без фокуса — отдаю ему фокус")
                        windows.focus_window(top["id"], allow_input=False)   # это может быть игра — без нажатий
                    return
            self._guard_calm += 1
            # ~1 с на пустом рабочем столе; «никакого окна» (NULL) бывает при переключениях — ждём ~3 с
            if self._guard_calm >= (2 if fg else 6):
                self._guard_calm = 0
                print("[Couch] Сторож: вы на рабочем столе — возвращаю диванный экран")
                windows.focus_window(h)
                couch.park_cursor()
        else:
            self._guard_calm = 0

    async def _couch_loop(self):
        """Сторож — дважды в секунду (быстро убирает мелькнувший рабочий стол / магазин Steam);
        раз в 2 с — состояние на экран; масштаб — если диван закрыт насовсем."""
        missing = 0
        tick = 0
        while True:
            # пока диван спрятан XBOX mode — каждые 0,1 с проверяем, не вышли ли из него
            # (иначе на выходе до полсекунды виден рабочий стол); полный сторож — как раньше, раз в 0,5 с
            for _ in range(5):
                await asyncio.sleep(0.1)
                if self._was_hidden or time.time() < self._unhide_watch_until:
                    try:
                        await self._run(self._fast_unhide)
                    except Exception as e:   # раньше любая ошибка здесь навсегда останавливала сторожа
                        print(f"[Couch] Сторож (выход из XBOX mode): {e}")
            tick += 1
            try:
                await self._run(self._couch_guard_sync)
                if tick % 4:
                    continue
                st = _load_couch_state()
                if st.get("original_scale") and not st.get("active"):
                    exists = await self._run(couch.find_couch_window)
                    missing = 0 if exists else missing + 1
                    if missing >= 2:
                        await self._run(self._couch_restore_scale)
                        missing = 0
                if self.couch_sockets:
                    await self._push_couch_state()
            except Exception as e:
                print(f"[Couch] Ошибка фонового цикла: {e}")

    async def _couch_state(self):
        vol = await self._run(couch.get_volume)
        audio = self.audio.status() if self.audio else {}
        try:
            outputs = await self._run(self._outputs_sync)
        except Exception:
            outputs = None
        doze = getattr(self, "doze", None)
        try:
            music = await self._run(spotify.status)
        except Exception:
            music = None
        try:
            from modules import now_playing
            playing = now_playing.public(await self._run(now_playing.current))
        except Exception:
            playing = None
        return {"type": "state", "volume": vol, "audio_clients": audio.get("clients", 0),
                "remotes": self.remote_count, "user": self.user_name, "outputs": outputs,
                "doze": bool(doze and doze.active), "music": music, "playing": playing,
                "overlay": self._overlay_public() if time.time() - self._overlay.get("at", 0) < 20 else None}

    # ------------------------------------------------------------------ мини-экран поверх игры (LB + RB + Start)
    _overlay = {}

    def _overlay_public(self):
        return {k: v for k, v in self._overlay.items() if k not in ("hwnd", "pids")}

    async def handle_game_overlay(self, request):
        """LB + RB + Start в игре: снимок экрана (игра «уходит в тень»), диван вперёд с панелью
        «В игру · Sofarium · музыка · Закрыть игру»."""
        from modules import now_playing, game_launch
        game_launch.user_went_home()
        fg = windows.user32.GetForegroundWindow()
        couch_h = await self._run(couch.find_couch_window)
        if not fg or fg == couch_h or couch.is_desktop_window(fg):
            return web.json_response({"ok": False, "message": "Сейчас не в игре"})
        g = await self._run(now_playing.current, 0)
        pid = windows._pid(fg)
        if g and (g["hwnd"] == fg or pid in g["pids"]):
            info = {"name": g["name"], "platform": g["platform"], "hwnd": g["hwnd"] or fg, "pids": g["pids"],
                    **{k: g[k] for k in ("session_min", "total_min", "ach", "ach_total", "last_ach", "bg", "logo") if k in g}}
        else:   # что-то не с витрины (игра из другого места, Spotify…) — работаем с его окном
            title = windows._title(fg).split(" — ")[0].strip() or windows._exe(pid)
            info = {"name": title, "platform": "", "hwnd": fg, "pids": [pid]}
        shot_id = int(time.time() * 1000)
        await self._run(self._grab_overlay_shot)
        self._overlay = {**info, "at": time.time(), "id": shot_id,
                         "shot": f"/api/couch/overlay_shot?v={shot_id}"}
        print(f"[Overlay] Мини-экран поверх «{info['name']}»")
        # диван вперёд (если закрыт — открываем); панель он покажет сам по сообщению / по состоянию
        if couch_h:
            await self._run(windows.focus_window, couch_h)
        else:
            from modules import couch_auto
            await self._run(self._couch_open_sync, couch_auto.resolve_scale())
        await self._couch_broadcast({"type": "overlay", **self._overlay_public()})
        return self.ok("Мини-экран")

    def _grab_overlay_shot(self):
        try:
            from PIL import ImageGrab
            from modules import showcase
            img = ImageGrab.grab()
            img.thumbnail((1600, 900))
            os.makedirs(showcase.ART_DIR, exist_ok=True)
            img.convert("RGB").save(os.path.join(showcase.ART_DIR, "overlay_shot.jpg"), quality=72)
        except Exception as e:
            print(f"[Overlay] Снимок экрана: {e}")

    async def handle_overlay_shot(self, request):
        from modules import showcase
        p = os.path.join(showcase.ART_DIR, "overlay_shot.jpg")
        if not os.path.isfile(p):
            return web.Response(status=404)
        return web.FileResponse(p, headers={"Cache-Control": "no-store"})

    def _game_target(self):
        """Окно / процессы игры: из мини-экрана, а если его не открывали — то, что сейчас запущено."""
        from modules import now_playing
        h = self._overlay.get("hwnd")
        if h and windows.user32.IsWindow(h) and time.time() - self._overlay.get("at", 0) < 3600:
            return h, self._overlay.get("pids") or [windows._pid(h)], self._overlay.get("name", "")
        g = now_playing.current(0)
        if g and g.get("hwnd"):
            return g["hwnd"], g["pids"], g["name"]
        return 0, [], ""

    async def handle_resume_game(self, request):
        from modules import game_launch
        h, _, name = await self._run(self._game_target)
        self._overlay = {}
        if not h:
            return web.json_response({"ok": False, "message": "Игра уже закрыта"})
        await self._run(game_launch.bring_front, h)
        return self.ok(f"Возвращаю в {name}")

    async def handle_close_game(self, request):
        """Закрыть игру: сначала по-хорошему (как крестик окна), force — принудительно."""
        d = await self._body(request)
        force = bool(d.get("force"))
        h, pids, name = await self._run(self._game_target)
        if not h and not pids:
            return web.json_response({"ok": True, "closed": True, "message": "Игра уже закрыта"})
        ok = await self._run(self._close_game_sync, h, pids, force)
        if ok:
            self._overlay = {}
            from modules import now_playing
            now_playing._cache["at"] = 0
            await self._push_couch_state()
        print(f"[Overlay] Закрыть «{name}» ({'принудительно' if force else 'обычно'}): {'закрыта' if ok else 'не закрылась'}")
        return web.json_response({"ok": True, "closed": ok,
                                  "message": f"{name} закрыта" if ok else f"{name} не закрывается"})

    @staticmethod
    def _close_game_sync(h, pids, force):
        import psutil
        safe = {"explorer.exe", "msedge.exe", "python.exe", "pythonw.exe", "claude.exe", "csrss.exe", "winlogon.exe",
                "dwm.exe", "svchost.exe", "lsass.exe", "services.exe"}
        if not force:
            if h and windows.user32.IsWindow(h):
                windows.user32.PostMessageW(h, 0x0010, 0, 0)   # WM_CLOSE — как крестик окна
            for _ in range(24):
                time.sleep(0.25)
                if not h or not windows.user32.IsWindow(h):
                    return True
            return False
        for pid in pids:
            try:
                p = psutil.Process(pid)
                if p.name().lower() in safe or pid == os.getpid():
                    continue
                for ch in p.children(recursive=True):
                    if ch.name().lower() not in safe:
                        ch.kill()
                p.kill()
            except Exception:
                pass
        time.sleep(1.0)
        return not (h and windows.user32.IsWindow(h))

    async def handle_music(self, request):
        """Spotify с дивана / телефона: playpause, next, prev — без фокуса и без всплывашек Windows."""
        cmd = request.match_info["cmd"]
        ok = await self._run(spotify.command, cmd)
        if not ok:
            # Spotify не запущен — обычная мультимедийная клавиша (вдруг играет что-то другое)
            key = {"playpause": "mediaplaypause", "next": "medianext", "prev": "mediaprev"}.get(cmd)
            if key:
                await self._run(winput.press_key, key)
        await asyncio.sleep(0.35)   # Spotify успевает сменить заголовок — сразу показываем новый трек
        st = await self._run(spotify.status)
        if self.couch_sockets:
            await self._push_couch_state()
        try:
            await self.couch_browser.push_music(st)   # открытое меню на сайте — сразу новый трек
        except Exception:
            pass
        return web.json_response({"ok": True, "music": st})

    async def _push_couch_state(self):
        await self._couch_broadcast(await self._couch_state())

    async def _couch_broadcast(self, payload: dict):
        data = json.dumps(payload, ensure_ascii=False)
        for ws in list(self.couch_sockets):
            try:
                await ws.send_str(data)
            except Exception:
                self.couch_sockets.discard(ws)

    async def handle_loading_page(self, request):
        """Тёмная заставка, пока грузится YouTube или сайт (вместо белого пустого окна)."""
        names = {"youtube": ("YouTube", "#ff3b4f")}
        own = tiles.find_site(request.query.get("s", ""))
        name, color = names.get(request.query.get("s", ""), ("Sofarium", "#1a9fff"))
        if own:
            name, color = html_mod.escape(own["title"]), own["color"]
        html = f"""<!DOCTYPE html><html lang="{i18n.lang()}"><head><meta charset="utf-8"><title>{name}</title><style>
html,body{{margin:0;height:100%;background:#05080f;color:#f2f6ff;overflow:hidden;cursor:none;
font-family:"Segoe UI Variable Display","Segoe UI",Arial,sans-serif}}
body{{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:28px;
background:radial-gradient(ellipse 70% 60% at 50% 110%,{color}33 0%,transparent 70%),#05080f}}
.n{{font-size:clamp(34px,4vw,72px);font-weight:800;color:{color};letter-spacing:.5px;animation:in .5s ease-out}}
.b{{font-size:clamp(12px,.9vw,16px);font-weight:800;letter-spacing:4px;color:#1a9fff}}
.s{{width:54px;height:54px;border-radius:50%;border:5px solid rgba(255,255,255,.12);border-top-color:{color};animation:r .8s linear infinite}}
@keyframes r{{to{{transform:rotate(360deg)}}}} @keyframes in{{from{{opacity:0;transform:translateY(12px)}}}}
</style></head><body><div class="b">SOFARIUM</div><div class="n">{name}</div><div class="s"></div></body></html>"""
        return web.Response(text=html, content_type="text/html", charset="utf-8", headers={"Cache-Control": "no-store"})

    async def handle_couch_page(self, request):
        try:
            with open(COUCH_HTML_PATH, "r", encoding="utf-8") as f:
                html = f.read()
        except OSError:
            html = "<h1>couch.html не найден</h1>"
        html = html.replace('data-lang=""', f'data-lang="{i18n.lang()}"', 1)
        return web.Response(text=html, content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "no-store"})

    def handle_couch_file(self, folder: str):
        """Картинки диванного экрана: web/assets (логотипы) и web/backgrounds (фото для фона)."""
        base = os.path.join(ROOT_DIR, "web", folder)

        async def handler(request):
            name = os.path.basename(request.match_info["name"])
            path = os.path.join(base, name)
            if os.path.splitext(name)[1].lower() not in IMAGE_EXT or not os.path.isfile(path):
                return web.Response(status=404)
            return web.FileResponse(path, headers={"Cache-Control": "max-age=300"})
        return handler

    async def handle_couch_backgrounds(self, request):
        folder = os.path.join(ROOT_DIR, "web", "backgrounds")
        try:
            files = sorted((f for f in os.listdir(folder) if os.path.splitext(f)[1].lower() in IMAGE_EXT),
                           key=str.lower)
        except OSError:
            files = []
        # mtime в ссылке — чтобы заменённое фото сразу обновлялось
        url = lambda f: f"/couch/bg/{f}?v={int(os.path.getmtime(os.path.join(folder, f)))}"
        # Фото с именем плитки (steam.jpg, xbox.jpg, youtube.jpg…) — фон этой плитки; для своего сайта — его номер (s:1a2b3c4d → 1a2b3c4d.jpg)
        tile_ids = {t["id"].removeprefix("s:"): t["id"] for t in COUCH_TILES + tiles.layout()}
        per_tile = {tile_ids[os.path.splitext(f)[0].lower()]: url(f) for f in files
                    if os.path.splitext(f)[0].lower() in tile_ids}
        others = [url(f) for f in files if os.path.splitext(f)[0].lower() not in tile_ids]
        return web.json_response({"ok": True, "tiles": per_tile, "backgrounds": others})

    async def handle_couch_ws(self, request):
        ws = web.WebSocketResponse(heartbeat=15)
        await ws.prepare(request)
        self.couch_sockets.add(ws)
        try:
            await ws.send_str(json.dumps(await self._couch_state(), ensure_ascii=False))
            async for _ in ws:
                pass
        finally:
            self.couch_sockets.discard(ws)
        return ws

    _tiles_cache = (0.0, None)

    def _tiles_sync(self):
        """Плитки только для того, что на этом компьютере есть: нет Steam / Xbox / Spotify — нет и плитки
        (иначе нажатие открывало бы системное окно «выберите приложение», которое геймпадом не закрыть)."""
        at, shown = self._tiles_cache
        if shown is not None and time.time() - at < 300:
            return shown
        have = {"steam": bool(self.steam_path and os.path.isfile(self.steam_path)),
                "xbox": os.path.isdir(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Packages",
                                                   "Microsoft.GamingApp_8wekyb3d8bbwe")),
                "spotify": True}
        try:
            have["spotify"] = bool(spotify.installed())
        except Exception:
            pass
        shown = tiles.visible(have)
        type(self)._tiles_cache = (time.time(), shown)
        return shown

    async def handle_couch_tiles(self, request):
        """Редактор панели: GET — все плитки; POST {"tiles": [...]} — новый состав и порядок (свои сайты — с title и url)."""
        if request.method == "POST":
            d = await self._body(request)
            try:
                await self._run(tiles.save, d.get("tiles"))
            except ValueError as e:
                return web.json_response({"ok": False, "message": str(e)})
            type(self)._tiles_cache = (0.0, None)
            await self._couch_broadcast({"type": "tiles"})
        return web.json_response({"ok": True, "colors": tiles.COLORS, "max": tiles.MAX_TILES,
                                  "tiles": [tiles.view(t) for t in await self._run(tiles.layout)]})

    async def handle_couch_data(self, request):
        return web.json_response({"ok": True, "user": self.user_name, "tiles": await self._run(self._tiles_sync)})

    async def handle_couch_art(self, request):
        path = await self._run(couch.steam_art_path, request.match_info["appid"],
                               request.query.get("kind", "portrait"), self.steam_path)
        if not path:
            return web.Response(status=404)
        return web.FileResponse(path, headers={"Cache-Control": "max-age=86400"})

    async def handle_couch_icon(self, request):
        sid = request.match_info["sid"]
        items = await self._run(couch.list_shortcuts)
        item = next((x for x in items if x["id"] == sid), None)
        if not item:
            return web.Response(status=404)
        png = await self._run(couch.shortcut_icon_png, item["path"])
        if not png:
            return web.Response(status=404)
        return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "max-age=3600"})

    async def handle_couch_launch(self, request):
        d = await self._body(request)
        tid = str(d.get("id", ""))
        print(f"[Couch] Запуск плитки: {tid}")
        if tid != "exit":
            self._launch_grace_until = time.time() + 20
            try:   # открывают другую программу — она не должна оказаться «на паузе» из-за идущей игры
                from modules.game_focus import FOCUS
                await self._run(FOCUS.release, f"открыта плитка «{tid}»")
            except Exception as e:
                print(f"[Couch] всё для игры: {e}")
        if tid == "steam":
            self._steam_launch_at = time.time()
            # заставка на весь экран ~2 с (web/assets/steam_splash.webp), потом Big Picture
            if self.couch_sockets:
                await self._couch_broadcast({"type": "splash", "src": "/couch/assets/steam_splash.webp", "ms": 2000}) if os.path.isfile(
                    os.path.join(ROOT_DIR, "web", "assets", "steam_splash.webp")) else None
                await asyncio.sleep(1.8)
            reply = await self._run(media.open_steam_bigpicture, steam_path=self.steam_path, user_name=self.user_name)
            windows.wait_and_focus_big_picture(timeout=40)
        elif tid == "xbox":
            # Плавно: сразу полноэкранный XBOX mode системной комбинацией Win+F11 (как на консоли),
            # без окна приложения. Не сработало — старый путь: открыть Xbox и нажать «XBOX mode».
            ok = await self._run(_xbox_mode_hotkey)
            reply = "Открываю Xbox в режиме XBOX mode."
            if not ok:
                try:
                    await self._run(os.startfile, r"shell:AppsFolder\Microsoft.GamingApp_8wekyb3d8bbwe!Microsoft.Xbox.App")
                except OSError:
                    return web.json_response({"ok": False, "message": "Приложение Xbox не установлено на этом компьютере."})
                if _XBOX_MODE["supported"] is not False:
                    threading.Thread(target=_enter_xbox_mode, daemon=True).start()
                else:
                    reply = "Открываю Xbox."
        elif tid == "youtube" or tiles.find_site(tid):
            # «Диванный браузер»: на весь экран, управление стрелками/геймпадом
            own = tiles.find_site(tid)
            names = {"youtube": "YouTube (TV)"}
            if own:
                names[tid] = own["title"]
            if not await self.couch_browser.available():
                # поднимаем диванный браузер с портом управления (перезапуск — только если он правда не отвечает)
                await self._run(couch.ensure_couch_browser)
            try:
                ok = await self.couch_browser.open_site(tid, own["url"] if own else "")
            except Exception as e:
                print(f"[CouchBrowser] Не открылся {tid}: {e}")
                ok = False
            if ok:
                reply = f"Открываю {names[tid]} — стрелки/геймпад: выбор, A — открыть, B — назад."
            else:
                # запасной вариант — обычный браузер
                func = (lambda query="", user_name="": (media.open_url_safely(own["url"]), f"Открываю {own['title']}.")[1]) if own else media.play_youtube_video
                reply = await self._run(func, query="", user_name=self.user_name)
        elif tid == "spotify":
            # десктопный Spotify на весь монитор поверх дивана; музыка играет и после возврата в Sofarium
            reply = await self._run(spotify.open_fullscreen, couch.find_couch_window())
        elif tid == "exit":
            reply = await self._run(couch.close_couch_screen)
            await self._run(self._couch_restore_scale)
            await self._run(spotify.restore_window)
        else:
            return web.json_response({"ok": False, "message": "Неизвестная плитка."})
        if tid != "exit":
            threading.Timer(3.0, couch.park_cursor).start()   # курсор — с глаз долой
        await self._couch_broadcast({"type": "toast", "text": reply})
        return self.ok(reply)

    @staticmethod
    def _warm_showcase():
        try:
            from modules import showcase
            showcase.list_items()
        except Exception as e:
            print(f"[Showcase] {e}")

    def _couch_focus_home(self):
        """После закрытия сайта: диван — вперёд, курсор — с глаз долой (если дивана нет — открываем)."""
        for _ in range(10):
            h = couch.find_couch_window()
            if h:
                windows.focus_window(h)
                couch.park_cursor()
                return
            time.sleep(0.2)
        if _load_couch_state().get("active") or not couch.couch_window_exists():
            couch.open_couch_screen()

    async def handle_couch_home(self, request):
        """«⌂ В Sofarium»: закрыть все открытые сайты (YouTube и сайты) и показать диван."""
        n = 0
        if await self.couch_browser.available():
            n = await self.couch_browser.go_home()
        else:
            await self._run(self._couch_focus_home)
        msg = f"Закрыл сайты ({n}) — ты в Sofarium." if n else "Ты в Sofarium."
        return self.ok(msg)

    async def handle_site_menu(self, request):
        """RT на геймпаде на сайте (YouTube и сайты): меню «В главное меню / Свернуть / Управление»."""
        fg = windows.user32.GetForegroundWindow()
        title = windows._title(fg) if fg else ""
        ok = await self.couch_browser.toggle_menu(title)
        return web.json_response({"ok": ok})

    async def handle_couch_games(self, request):
        from modules import showcase
        force = request.query.get("force") == "1"   # диван открылся / вернулись из игры — пересобрать
        items = await self._run(showcase.public_items, force)
        return web.json_response({"ok": True, "items": items})

    async def handle_couch_open_news(self, request):
        """Новость игры с витрины — в окне дивана. Ссылку берём из своих данных (Steam API), а не из запроса."""
        from modules import showcase
        key = str((await self._body(request)).get("key", ""))
        items = await self._run(showcase.public_items)
        it = next((x for x in items if x["key"] == key), None)
        url = ((it or {}).get("news") or {}).get("url", "")
        if not url.startswith("https://"):
            return web.json_response({"ok": False, "message": "У этой новости нет ссылки"})
        print(f"[Couch] Новость «{it['name']}»: {url}")
        if not await self._run(couch._cdp_new_window, url):
            await self._run(media.open_url_safely, url)
        return self.ok("Открываю новость")

    async def handle_couch_game_art(self, request):
        from modules import showcase
        path, png = await self._run(showcase.art_file, request.match_info["key"], request.match_info["kind"])
        if path and os.path.isfile(path):
            return web.FileResponse(path, headers={"Cache-Control": "max-age=3600"})
        if png:
            return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "max-age=3600"})
        return web.Response(status=404)

    async def handle_couch_game(self, request):
        from modules import game_launch, showcase
        d = await self._body(request)
        key = str(d.get("key", ""))
        it = await self._run(showcase.find, key)
        # Игра уже запущена — просто возвращаем её на экран («продолжить»)
        if it and it.get("folder"):
            h = await self._run(game_launch.running_window, it["folder"])
            if h:
                await self._run(game_launch.bring_front, h)
                try:   # «всё для игры»: вернулись в игру — остальные программы снова на паузу
                    from modules.game_focus import FOCUS
                    threading.Thread(target=FOCUS.game_starting, args=(it["folder"], 20.0), daemon=True).start()
                except Exception as e:
                    print(f"[Couch] всё для игры: {e}")
                return self.ok(f"Возвращаю в {it['name']}")
        if key.startswith("steam:"):
            self._steam_launch_at = time.time()   # Steam может показать своё окно — сторож его не тронет
        # пока игра запускается (лаунчеры, заставки, проверка лицензии) — сторож не тянет диван вперёд
        self._launch_grace_until = time.time() + game_launch.WINDOW_TIMEOUT
        name = await self._run(showcase.launch, key)
        if not name or name == "-":
            self._launch_grace_until = 0.0
            msg = "Этой игры больше нет на компьютере — убрал с витрины." if name == "-" else "Игра не найдена."
            await self._couch_broadcast({"type": "games_changed"})
            return web.json_response({"ok": False, "message": msg})
        base = {"type": "launch", "key": key, "name": name, "platform": it["platform"] if it else ""}
        loop = asyncio.get_running_loop()

        def notify(state, text):
            if state in ("running", "failed"):
                self._launch_grace_until = time.time() + 5   # дальше сторож снова на посту
            asyncio.run_coroutine_threadsafe(self._couch_broadcast({**base, "state": state, "text": text}), loop)

        if it:
            threading.Thread(target=game_launch.track, args=(it, notify), daemon=True, name="game-launch").start()
        return self.ok(f"Запускаю {name}…")

    async def handle_couch_screen_open(self, request):
        from modules import game_launch
        game_launch.user_went_home()   # «Диван» с телефона / ярлыка — сознательный уход из игры
        try:   # ушёл из игры на экран Sofarium — программы продолжают работу, пока не вернётся в игру
            from modules.game_focus import FOCUS
            await self._run(FOCUS.release, "открыт экран Sofarium")
        except Exception as e:
            print(f"[Couch] всё для игры: {e}")
        from modules import couch_auto
        d = await self._body(request)
        # масштаб не прислали (ярлык, геймпад) — берём из настроек; "auto" — подбирается под разрешение экрана
        scale = couch_auto.resolve_scale(d["scale"] if d.get("scale") not in (None, "") else None)
        msg = await self._run(self._couch_open_sync, scale)
        print(f"[Couch] {msg}")
        return self.ok(msg)

    async def handle_couch_screen_close(self, request):
        msg = await self._run(couch.close_couch_screen)
        res = await self._run(self._couch_restore_scale)
        if res:
            msg += f" Масштаб вернул на {res}%."
        return self.ok(msg)

    async def handle_couch_settings(self, request):
        """Автооткрытие диванного экрана (включение ПК / сон / геймпад) и масштаб по умолчанию."""
        from modules import couch_auto
        if request.method == "POST":
            d = await self._body(request)
            upd = {}
            if "autostart" in d:
                upd["couch_autostart"] = bool(d["autostart"])
            if "scale" in d:
                if d["scale"] == "auto":
                    upd["couch_scale"] = "auto"
                else:
                    try:
                        upd["couch_scale"] = max(0, min(500, int(d["scale"])))
                    except (TypeError, ValueError):
                        pass
            if "doze_minutes" in d:
                try:
                    upd["doze_sleep_minutes"] = max(0, int(d["doze_minutes"]))
                except (TypeError, ValueError):
                    pass
            if d.get("theme") in couch_auto.THEMES:   # оформление дивана — сразу и на самом диване
                upd["couch_theme"] = d["theme"]
                await self._couch_broadcast({"type": "theme", "name": d["theme"]})
            if "accent" in d:   # цвет подсветки: "" — как у стиля, иначе #rrggbb
                acc = str(d["accent"] or "")
                if acc == "" or (len(acc) == 7 and acc[0] == "#" and all(c in "0123456789abcdefABCDEF" for c in acc[1:])):
                    upd["couch_accent"] = acc.lower()
                    await self._couch_broadcast({"type": "accent", "color": acc.lower()})
            if "auto_hdr" in d:   # HDR сам включается, пока запущена игра
                upd["couch_auto_hdr"] = bool(d["auto_hdr"])
            for key, cfg in (("open_on_boot", "couch_open_on_boot"), ("gamepad_as_mouse", "gamepad_as_mouse"),
                             ("mouse_guard", "mouse_guard"), ("game_focus", "couch_game_focus"),
                             ("auto_update", "auto_update")):
                if key in d:
                    upd[cfg] = bool(d[key])
            if "game_focus" in d and not d["game_focus"]:   # «всё для игры» выключили — сразу размораживаем
                from modules.game_focus import FOCUS
                await self._run(lambda: FOCUS.release("режим выключен в настройках", keep_session=False))
            if d.get("lang") in ("auto", *i18n.LANGS):   # язык: как в Windows или выбранный
                upd["lang"] = d["lang"]
            if d.get("pad") in couch_auto.PADS:   # каким геймпадом играет (значки кнопок, гайд)
                upd["couch_pad"] = d["pad"]
            if "guide_seen" in d:
                upd["couch_guide_seen"] = bool(d["guide_seen"])
            if "wallpaper" in d:   # фон главного экрана: "" — фото плиток, иначе файл из web/wallpapers
                from modules import wallpapers
                wp = os.path.basename(str(d["wallpaper"] or ""))
                if wp == "" or wallpapers.exists(wp):
                    upd["couch_wallpaper"] = wp
                    await self._couch_broadcast({"type": "wallpaper", "file": wp})
            if isinstance(d.get("binds"), dict):   # переназначенные кнопки ({} — по умолчанию)
                def _bind_ok(k, v):
                    if k == "overlay":
                        return (isinstance(v, list) and 2 <= len(v) <= 4
                                and all(isinstance(x, int) and x in couch_auto.BIND_BUTTONS for x in v))
                    return k in couch_auto.BIND_DEFAULTS and isinstance(v, int) and v in couch_auto.BIND_BUTTONS
                upd["couch_binds"] = {k: v for k, v in d["binds"].items() if _bind_ok(k, v)}
                await self._couch_broadcast({"type": "binds"})
            prof = self._profile_update(d)   # ник / аватар / «сообщения от игроков»
            if prof:
                upd.update(prof)
            fps = getattr(self, "fps_overlay", None)
            if "fps" in d and fps:   # счётчик FPS в правом верхнем углу
                err = await self._run(fps.set_enabled, bool(d["fps"]))
                upd["fps_overlay"] = fps.enabled
                if err:
                    return web.json_response({"ok": False, "fps": False, "message": err})
            if upd:
                await self._run(lambda: couch_auto.save_settings(**upd))
                if "couch_auto_hdr" in upd:   # «HDR в играх» действует сразу, а не со следующей игры
                    from modules import auto_hdr
                    hdr_now = await self._run(auto_hdr.AUTO.apply_setting, upd["couch_auto_hdr"])
                    await self._couch_broadcast({"type": "hdr", **hdr_now})
                if prof:
                    await self._couch_broadcast({"type": "profile"})
        st = couch_auto.load_settings()
        fps = getattr(self, "fps_overlay", None)
        return web.json_response({"ok": True, "autostart": bool(st["couch_autostart"]), "scale": st["couch_scale"],
                                  "doze_minutes": st.get("doze_sleep_minutes", 360),
                                  "fps": bool(fps and fps.enabled),
                                  "theme": st.get("couch_theme") if st.get("couch_theme") in couch_auto.THEMES else "xbox",
                                  "accent": st.get("couch_accent") or "",
                                  "auto_hdr": bool(st.get("couch_auto_hdr", False)),
                                  "pad": st.get("couch_pad") or "", "guide_seen": bool(st.get("couch_guide_seen")),
                                  "open_on_boot": bool(st.get("couch_open_on_boot", True)),
                                  "gamepad_as_mouse": bool(st.get("gamepad_as_mouse", False)),
                                  "mouse_guard": bool(st.get("mouse_guard", True)),
                                  "game_focus": bool(st.get("couch_game_focus", False)),
                                  "lang": i18n.setting(), "lang_now": i18n.lang(),
                                  "auto_update": bool(appconfig.read().get("auto_update", True)),
                                  "update": self.updater.status() if getattr(self, "updater", None) else {"enabled": False},
                                  "binds": couch_auto.load_binds(),
                                  "wallpaper": st.get("couch_wallpaper") or "",
                                  "wallpapers": await self._run(self._wallpapers_list),
                                  "hdr": await self._run(self._hdr_status),
                                  "profile": self._profile_public(st),
                                  # как подключить телефон: адрес и PIN показываем только самому экрану на этом ПК
                                  "phone": ({"ip": self.local_ip, "port": 5050, "pin": self.pin, "pc": self.hostname,
                                             "phones": self.remote_count}
                                            if self._is_local(request) else None)})

    @staticmethod
    def _wallpapers_list():
        from modules import wallpapers
        return wallpapers.list_all()

    async def handle_couch_wallpaper_upload(self, request):
        """Своя картинка для фона: тело запроса = файл картинки (обрежется в 16:9, 2560×1440) — и сразу ставим её фоном."""
        from modules import couch_auto, wallpapers
        data = bytearray()
        while True:
            chunk = await request.content.read(65536)
            if not chunk:
                break
            data += chunk
            if len(data) > 40 * 1024 * 1024:
                return web.json_response({"ok": False, "message": "Картинка слишком большая (больше 40 МБ)."})
        try:
            name = await self._run(wallpapers.save_upload, bytes(data))
        except Exception as e:
            return web.json_response({"ok": False, "message": f"Не получилось открыть картинку: {e}"})
        await self._run(lambda: couch_auto.save_settings(couch_wallpaper=name))
        await self._couch_broadcast({"type": "wallpaper", "file": name})
        return web.json_response({"ok": True, "file": name})

    async def handle_couch_wallpaper_delete(self, request):
        from modules import couch_auto, wallpapers
        name = os.path.basename(str((await self._body(request)).get("file") or ""))
        if not await self._run(wallpapers.delete_own, name):
            return web.json_response({"ok": False, "message": "Удалить можно только свои картинки."})
        if couch_auto.load_settings().get("couch_wallpaper") == name:
            await self._run(lambda: couch_auto.save_settings(couch_wallpaper=""))
            await self._couch_broadcast({"type": "wallpaper", "file": ""})
        return self.ok("Удалено")

    async def handle_couch_hdr(self, request):
        """HDR на мониторе руками: {"on": true/false} или {"on": "toggle"}."""
        from modules import auto_hdr
        d = await self._body(request)
        cur = await self._run(self._hdr_status)
        if not cur.get("supported"):
            return web.json_response({"ok": False, "message": "Монитор не поддерживает HDR.", **cur})
        want = (not cur.get("on")) if d.get("on") == "toggle" else bool(d.get("on"))
        st = await self._run(auto_hdr.AUTO.manual, want)
        await self._couch_broadcast({"type": "hdr", **st})
        return web.json_response({"ok": True, **st})

    @staticmethod
    def _hdr_status():
        try:
            from modules import auto_hdr
            return auto_hdr.status()
        except Exception:
            return {"supported": False, "on": False}

    # ------------------------------------------------------------------ профиль на диване: ник и аватар
    @staticmethod
    def _custom_avatars() -> list:
        try:
            files = [f for f in os.listdir(AVATAR_DIR) if os.path.splitext(f)[1].lower() in IMAGE_EXT]
        except OSError:
            return []
        files.sort(key=lambda f: os.path.getmtime(os.path.join(AVATAR_DIR, f)), reverse=True)
        return files[:24]

    @staticmethod
    def _char_avatars() -> list:
        try:
            with open(os.path.join(CHARS_DIR, "chars.json"), "r", encoding="utf-8") as f:
                items = json.load(f)
            return [x for x in items if os.path.isfile(os.path.join(CHARS_DIR, os.path.basename(x.get("file", ""))))]
        except (OSError, ValueError):
            return []

    def _profile_public(self, st: dict) -> dict:
        av = str(st.get("couch_avatar") or "e:🎮")
        folder = {"f:": AVATAR_DIR, "c:": CHARS_DIR}.get(av[:2])
        if folder and not os.path.isfile(os.path.join(folder, os.path.basename(av[2:]))):
            av = "e:🎮"   # файл удалили — обратно на стандартный
        return {"nick": st.get("couch_nick") or "", "user": self.user_name, "avatar": av,
                "msgs": bool(st.get("couch_fake_msgs", True)), "custom": self._custom_avatars(),
                "chars": self._char_avatars()}

    def _profile_update(self, d: dict) -> dict:
        upd = {}
        if "nick" in d:
            nick = "".join(ch for ch in str(d["nick"] or "") if ch.isprintable()).strip()[:24]
            upd["couch_nick"] = nick
        if "avatar" in d:
            av = str(d["avatar"] or "")
            if av.startswith("e:") and 2 < len(av) <= 12:
                upd["couch_avatar"] = av
            elif av[:2] in ("f:", "c:"):
                name = os.path.basename(av[2:])
                if name and os.path.isfile(os.path.join(AVATAR_DIR if av[0] == "f" else CHARS_DIR, name)):
                    upd["couch_avatar"] = av[:2] + name
        if "msgs" in d:
            upd["couch_fake_msgs"] = bool(d["msgs"])
        return upd

    async def handle_couch_avatar_upload(self, request):
        """Своя картинка для аватара: тело запроса = файл картинки. Обрезаем в квадрат 256×256 и сохраняем в web/avatars."""
        from modules import couch_auto
        data = bytearray()
        while True:
            chunk = await request.content.read(65536)
            if not chunk:
                break
            data += chunk
            if len(data) > 25 * 1024 * 1024:
                return web.json_response({"ok": False, "message": "Картинка слишком большая (больше 25 МБ)."})

        def save():
            from PIL import Image, ImageOps
            import io
            img = Image.open(io.BytesIO(bytes(data)))
            img = ImageOps.exif_transpose(img).convert("RGBA")
            img = ImageOps.fit(img, (256, 256), Image.LANCZOS)
            os.makedirs(AVATAR_DIR, exist_ok=True)
            name = f"custom_{int(time.time())}.png"
            img.save(os.path.join(AVATAR_DIR, name), "PNG")
            couch_auto.save_settings(couch_avatar="f:" + name)
            return name

        try:
            name = await self._run(save)
        except Exception as e:
            return web.json_response({"ok": False, "message": f"Не получилось открыть картинку: {e}"})
        await self._couch_broadcast({"type": "profile"})
        return web.json_response({"ok": True, "avatar": "f:" + name})

    async def handle_couch_nav(self, request):
        d = (await self._body(request)).get("dir", "")
        if d not in ("up", "down", "left", "right", "ok", "back"):
            return web.json_response({"ok": False})
        if self.couch_sockets:
            await self._couch_broadcast({"type": "nav", "dir": d})
            return self.ok()
        return web.json_response({"ok": False, "message": "Диванный экран не открыт."})

    # ------------------------------------------------------------------ куда идёт звук: наушники / телефон / колонки

    def _outputs_sync(self):
        a = self.audio.status() if self.audio else {}
        return audio_output.status(phone_streaming=a.get("clients", 0) > 0,
                                   phone_mode_selected=bool(self.audio and self.audio.enabled))

    async def _phones_broadcast(self, payload: dict):
        data = json.dumps(payload, ensure_ascii=False)
        for ws in list(self.input_sockets):
            try:
                await ws.send_str(data)
            except Exception:
                self.input_sockets.discard(ws)

    async def handle_audio_outputs(self, request):
        return web.json_response(await self._run(self._outputs_sync))

    async def handle_audio_output_set(self, request):
        body = await self._body(request)
        mode = str(body.get("mode", ""))
        # Повторное нажатие на уже выбранный «Телефон» — выключить звук на телефоне
        if mode == "phone" and body.get("toggle"):
            cur = await self._run(self._outputs_sync)
            if cur.get("mode") == "phone":
                if self.audio:
                    self.audio.set_enabled(False)
                restored = await self._run(audio_output.phone_off)   # колонки приглушали — возвращаем звук
                await self._phones_broadcast({"type": "cmd", "cmd": "audio_stop"})
                msg = "📱 Звук на телефоне выключен." + (" Звук снова на компьютере." if cur.get("muted") and restored else "")
                print(f"[Audio] Выход звука → телефон выключен")
                outputs = await self._run(self._outputs_sync)
                await self._couch_broadcast({"type": "outputs", "outputs": outputs, "toast": msg})
                return web.json_response({"ok": True, "message": msg, "outputs": outputs, "off": True})
        ok, msg = await self._run(audio_output.switch, mode)
        audio_output.invalidate()   # новое устройство по умолчанию — сразу в списке
        if ok and self.audio:
            self.audio.request_restart()   # захват привязан к прежнему устройству — открыть заново на новом
        if ok:
            if mode == "phone":
                if self.audio:
                    self.audio.set_enabled(True)
                await self._phones_broadcast({"type": "cmd", "cmd": "audio_start"})
                streaming = self.audio and self.audio.status().get("clients", 0) > 0
                if not self.input_sockets and not streaming:
                    msg += " Открой Sofarium на телефоне и нажми 🎧."
            else:
                if self.audio:
                    self.audio.set_enabled(False)
                await self._phones_broadcast({"type": "cmd", "cmd": "audio_stop"})
        print(f"[Audio] Выход звука → {mode}: {msg}")
        outputs = await self._run(self._outputs_sync)
        await self._couch_broadcast({"type": "outputs", "outputs": outputs, "toast": msg})
        return web.json_response({"ok": ok, "message": msg, "outputs": outputs})

    async def handle_volume_get(self, request):
        return web.json_response(await self._run(couch.get_volume))

    async def handle_volume_set(self, request):
        level = (await self._body(request)).get("level", 50)
        ok = await self._run(couch.set_volume, int(level))
        await self._push_couch_state()
        return web.json_response({"ok": ok, "message": f"Громкость {int(level)}%"})

    # ------------------------------------------------------------------ mouse / keyboard (HTTP)

    async def handle_mouse_move(self, request):
        d = await self._body(request)
        winput.mouse_move(float(d.get("dx", 0)), float(d.get("dy", 0)))
        return self.ok()

    async def handle_mouse_click(self, request):
        btn = (await self._body(request)).get("button", "left")
        await self._run_input(self._click, btn)
        return self.ok()

    def handle_mouse_btn(self, down: bool):
        async def handler(request):
            btn = (await self._body(request)).get("button", "left")
            (winput.mouse_down if down else winput.mouse_up)(btn)
            return self.ok()
        return handler

    async def handle_mouse_release(self, request):
        winput.release_all()
        return self.ok("Кнопки мыши сброшены")

    async def handle_mouse_scroll(self, request):
        d = await self._body(request)
        system.mouse_scroll(steps=float(d.get("steps", 0)), delta=float(d.get("delta", 0)),
                            horizontal=bool(d.get("horizontal", False)))
        return self.ok()

    async def handle_keyboard_type(self, request):
        d = await self._body(request)
        text = str(d.get("text", ""))
        enter = bool(d.get("enter", False))
        await self._run_input(system.type_text_to_screen, text, enter)
        return web.json_response({"ok": True, "typed": text})

    async def handle_keyboard_key(self, request):
        key = str((await self._body(request)).get("key", "")).strip().lower()
        if not key:
            return web.json_response({"ok": False, "message": "Клавиша не указана"})
        res = await self._run_input(system.press_special_key, key)
        return web.json_response({"ok": bool(res)})

    async def handle_keyboard_edit(self, request):
        d = await self._body(request)
        await self._run_input(winput.live_edit, int(d.get("back", 0)), str(d.get("text", "")), int(d.get("left", 0)))
        return self.ok()

    @staticmethod
    def _click(button: str):
        if button == "double":
            winput.mouse_click("left", count=2)
        elif button in ("left", "right", "middle"):
            winput.mouse_click(button)

    # ------------------------------------------------------------------ WebSocket

    def _handle_ws_message(self, p: dict):
        """Выполняется в потоке ввода (по порядку)."""
        t = p.get("type")
        if t == "click":
            self._click(p.get("button", "left"))
        elif t == "down":
            winput.mouse_down(p.get("button", "left"))
        elif t == "up":
            winput.mouse_up(p.get("button", "left"))
        elif t == "release":
            winput.release_all()
        elif t == "type":
            system.type_text_to_screen(str(p.get("text", "")), bool(p.get("enter", False)))
        elif t == "edit":
            winput.live_edit(int(p.get("back", 0)), str(p.get("text", "")), int(p.get("left", 0)))
        elif t == "key":
            key = str(p.get("key", ""))
            if key:
                if "+" in key and len(key) > 1:
                    clip.restore()      # «Вставить» с телефона должно вставить буфер ПК, а не только что набранное слово
                    winput.press_combo(key)
                else:
                    winput.press_key(key, int(p.get("repeat", 1)))
        elif t == "combo":
            winput.press_combo(p.get("keys", []))

    async def handle_input_ws(self, request):
        ws = web.WebSocketResponse(heartbeat=10, max_msg_size=1 << 20)
        await ws.prepare(request)
        fast = quick_ack(request.transport)   # без этого курсор с тачпада идёт рывками (пакеты приходят пачками)
        winput.release_all()
        print(f"[WebRemote] Пульт подключён: {request.remote}" + ("" if fast else " (быстрое подтверждение пакетов не включилось)"))
        loop = asyncio.get_running_loop()
        self.remote_count += 1
        self.input_sockets.add(ws)
        try:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    continue
                try:
                    p = json.loads(msg.data)
                    t = p.get("type")
                    if t == "move":
                        dx, dy = float(p.get("dx", 0)), float(p.get("dy", 0))
                        self._move_log.append((time.perf_counter(), abs(dx) + abs(dy)))   # для /api/diag/moves
                        winput.mouse_move(dx, dy)
                    elif t == "scroll":
                        system.mouse_scroll(steps=float(p.get("steps", 0)), delta=float(p.get("delta", 0)),
                                            horizontal=bool(p.get("horizontal", False)))
                    elif t == "ping":
                        await ws.send_str(json.dumps({"type": "pong", "t": p.get("t")}))
                    elif t == "nav":
                        await self._couch_broadcast({"type": "nav", "dir": str(p.get("dir", ""))})
                    else:
                        loop.run_in_executor(self.input_exec, self._handle_ws_message, p)
                except Exception as e:
                    print(f"[WebRemote] Ошибка сообщения WS: {e} ({msg.data[:120]})")
        finally:
            self.remote_count = max(0, self.remote_count - 1)
            self.input_sockets.discard(ws)
            winput.release_all()
            print(f"[WebRemote] Пульт отключён: {request.remote}")
        return ws


def create_web_remote_app(router, user_name: str = "", steam_path: str = "",
                          pin: str = "", audio=None, usb=None, guard=None) -> web.Application:
    server = WebRemoteServer(router=router, user_name=user_name, steam_path=steam_path, pin=pin, audio=audio,
                             usb=usb, guard=guard)
    global SERVER
    SERVER = server
    return server.app


SERVER = None  # последний созданный сервер (нужен main.py для автооткрытия диванного экрана)
