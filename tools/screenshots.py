"""Скриншоты для страницы проекта: настоящие экраны Sofarium на вымышленных данных (ни ПК, ни игр, ни PIN владельца).
    python tools\\screenshots.py <куда>"""
import base64
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".venv", "Lib", "site-packages"))
import numpy as np  # noqa: E402
import websocket  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

sys.path.insert(0, ROOT)
from modules import appconfig, tiles as tile_mod  # noqa: E402

ART = os.path.join(ROOT, "tools", "public_art")
PORT, CDP = 5098, 9341
NOW = time.time()
PC_NAME = {"en": "MY-PC", "uk": "МІЙ-ПК"}
LANG = "ru"                  # язык скриншотов
HIDE_OFF = False            # на скриншотах скрытые плитки не показываем
NAMES = {"en": ["Night Run", "North Ridge", "Moon Base", "Quiet Forest", "Red Sands", "The Deep"],
         "uk": ["Нічний рейс", "Північний хребет", "Місячна база", "Тихий ліс", "Червоні піски", "Глибина"]}
GAMES = [("night", "Ночной рейс", "steam", .1), ("ridge", "Северный хребет", "xbox", 1), ("moon", "Лунная база", "steam", 2),
         ("forest", "Тихий лес", "steam", 4), ("sands", "Красные пески", "xbox", 9), ("deep", "Глубина", "steam", 15)]
CFG = {}                       # настройки стенда: настоящий config.json не читаем и не трогаем
appconfig.read = lambda: dict(CFG)
appconfig.update = lambda changes=None, **kw: CFG.update(changes or {}, **kw)
PHOTOS = ("steam", "xbox", "youtube", "spotify")


def demo_tiles():
    CFG["couch_tiles"] = [{"id": i, "on": True} for i in PHOTOS] + [
        {"id": "s:00000001", "on": True, "title": {"en": "My site", "uk": "Мій сайт"}.get(LANG, "Мой сайт"), "url": "https://example.com/", "color": "#ff8a1f"}]


OUTS = {"mode": "speakers", "options": [{"id": "headphones", "label": "Наушники", "active": False, "available": True},
                                        {"id": "phone", "label": "Телефон", "active": False, "available": True},
                                        {"id": "speakers", "label": "Колонки", "active": True, "available": True}]}
SETTINGS = {"ok": True, "autostart": True, "scale": "auto", "doze_minutes": 360, "fps": False, "theme": "classic", "accent": "", "auto_hdr": False,
            "pad": "xbox", "guide_seen": True, "open_on_boot": False, "gamepad_as_mouse": False, "mouse_guard": True, "game_focus": True,
            "auto_update": True, "update": {"enabled": True, "auto": True, "current": "3.3", "state": "latest", "available": "", "error": ""},
            "binds": {"menu": 9, "guide": 3, "music": 8, "prev": 4, "next": 5, "overlay": [4, 5, 9]}, "wallpaper": "", "wallpapers": [],
            "hdr": {"supported": True, "on": False},
            "profile": {"nick": "Игрок", "user": "Игрок", "avatar": "e:🎮", "msgs": False, "custom": [], "chars": []},
            "phone": {"ip": "192.168.1.10", "port": 5050, "pin": "482915", "pc": "PC", "phones": 1}}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def out(self, body, ctype="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body)

    def file(self, p, ctype):
        if not os.path.isfile(p):
            self.send_error(404)
            return
        self.out(open(p, "rb").read(), ctype)

    def do_GET(self):
        p = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        if p == "/couch":
            self.out(open(os.path.join(ROOT, "web", "couch.html"), encoding="utf-8").read().replace('data-lang=""', f'data-lang="{LANG}"', 1).encode(), "text/html; charset=utf-8")
        elif p == "/i18n.js":
            self.file(os.path.join(ROOT, "web", "i18n.js"), "application/javascript; charset=utf-8")
        elif p == "/phone":
            self.file(os.path.join(ROOT, "GameMasterAndroid", "app", "src", "main", "assets", "index.html"), "text/html; charset=utf-8")
        elif p.startswith("/art/"):
            self.file(os.path.join(ART, "demo", os.path.basename(p)), "image/jpeg")
        elif p.startswith("/couch/bg/"):
            self.file(os.path.join(ART, os.path.basename(p)), "image/jpeg")
        elif p.startswith("/couch/assets/"):
            self.file(os.path.join(ROOT, "web", "assets", os.path.basename(p)), "image/png")
        elif p == "/api/couch/data":
            self.out({"ok": True, "user": {"en": "Player", "uk": "Гравець"}.get(LANG, "Игрок"), "tiles": tile_mod.visible({})})
        elif p == "/api/couch/games":
            self.out({"ok": True, "items": [{"key": k, "name": n, "platform": pl, "last": NOW - d * 86400, "bg": f"/art/{k}.jpg", "logo": "",
                                             "icon": "", "shots": [], "news": None} for i, (k, n, pl, d) in enumerate(GAMES) for n in [NAMES[LANG][i] if LANG in NAMES else n]]})
        elif p == "/api/couch/backgrounds":
            self.out({"ok": True, "tiles": {t["id"]: f"/couch/bg/{t['id']}.jpg" for t in [{"id": x} for x in PHOTOS]}, "backgrounds": []})
        elif p == "/api/couch/tiles":
            if self.command == "POST":
                try:
                    tile_mod.save(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}").get("tiles"))
                except ValueError as e:
                    return self.out({"ok": False, "message": str(e)})
            shown = [t for t in (tile_mod.view(x) for x in tile_mod.layout()) if HIDE_OFF is False or t["on"]]
            self.out({"ok": True, "colors": tile_mod.COLORS, "max": tile_mod.MAX_TILES, "tiles": shown})
        elif p == "/api/couch/settings":
            self.out(SETTINGS)
        elif p == "/api/audio/outputs":
            self.out(OUTS)
        elif p == "/api/volume":
            self.out({"ok": True, "level": 42, "muted": False})
        elif p == "/api/status":
            self.out({"status": "online", "version": "3.3", "pc": PC_NAME.get(LANG, "МОЙ-ПК"), "ip": "192.168.1.10", "auth_required": True, "authorized": True, "locked": False,
                      "apk": "4.3", "user": {"en": "Player", "uk": "Гравець"}.get(LANG, "Игрок"), "mac": "", "tv": False, "tiles": tile_mod.visible({}), "audio": {"available": True},
                      "usb": {"available": True, "devices": []}, "couch": {"open": False, "active": False}})
        else:
            self.out({"ok": True, "dialogs": [], "windows": []})

    do_POST = do_GET


STUB = r"""
(() => { const st = %s;
window.WebSocket = class { constructor(u) { this.readyState = 1; setTimeout(() => { this.onopen && this.onopen();
  if (u.includes('/ws/couch')) this.onmessage && this.onmessage({ data: JSON.stringify(st) }); }, 150); } send() {} close() {} addEventListener() {} };
window.Android = location.pathname === '/phone' ? { isNativeApp: () => true, getAppVersion: () => '4.3', getUsbHost: () => '', getUsbMode: () => '', discover() {}, vibrate() {},
  keepScreenOn() {}, getAudioState: () => '{"running":false,"state":"stopped"}', isBatteryOptimized: () => false, openUrl() {} } : undefined;
try { localStorage.setItem('jarvis_lang', '"' + (window.name || 'ru') + '"'); localStorage.setItem('jarvis_host', '"' + location.host + '"'); localStorage.setItem('jarvis_pin', '"482915"'); } catch (e) {}
})();
""" % json.dumps({"type": "state", "volume": {"level": 42, "muted": False}, "audio_clients": 0, "remotes": 1, "user": "Игрок", "outputs": OUTS,
                  "doze": False, "music": None, "playing": None, "overlay": None}, ensure_ascii=False)


def tiled(path) -> bool:
    """Кадр «нарезан» из одного куска? Тогда он совпадает сам с собой при сдвиге на шаг плитки."""
    a = np.asarray(Image.open(path).convert("L").resize((480, 270)), dtype=np.float32)
    base = float(np.abs(a - a.mean()).mean()) + 1e-3
    d = [float(np.abs(a[:, k:] - a[:, :-k]).mean()) for k in range(60, 260)] + [float(np.abs(a[k:] - a[:-k]).mean()) for k in range(40, 150)]
    return min(d) / base < 0.12


class Page:
    def __init__(self):
        edge = os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe")
        self.p = subprocess.Popen([edge, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--mute-audio", "--lang=ru",
                                   f"--user-data-dir={tempfile.mkdtemp(prefix='gm_shots_')}", f"--remote-debugging-port={CDP}", "about:blank"])
        for _ in range(60):
            try:
                t = next(t for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json/list", timeout=1)) if t["type"] == "page")
                break
            except Exception:
                time.sleep(.5)
        self.ws = websocket.create_connection(t["webSocketDebuggerUrl"], timeout=40, suppress_origin=True)
        self.n, self.errors = 0, []
        self.call("Runtime.enable")
        self.call("Page.enable")
        self.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.call("Page.addScriptToEvaluateOnNewDocument", source=STUB)

    def call(self, m, **pr):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": m, "params": pr}))
        while True:
            r = json.loads(self.ws.recv())
            if r.get("method") == "Runtime.exceptionThrown":
                self.errors.append(str(r["params"]["exceptionDetails"].get("exception", {}).get("description"))[:200])
            if r.get("id") == self.n:
                return r.get("result", {})

    def open(self, path, w, h, scale=1.0, mobile=False):
        self.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=scale, mobile=mobile)
        self.call("Page.navigate", url=f"http://localhost:{PORT}{path}")
        time.sleep(4)

    def js(self, x, wait=1.2):
        r = self.call("Runtime.evaluate", expression=x, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            self.errors.append("js: " + str(r["exceptionDetails"].get("exception", {}).get("description"))[:200])
        time.sleep(wait)
        return r.get("result", {}).get("value")

    def shot(self, path):
        for _ in range(6):
            open(path, "wb").write(base64.b64decode(self.call("Page.captureScreenshot", format="png")["data"]))
            if not tiled(path):
                break
            time.sleep(1.5)               # скрытый Edge иногда отдаёт кадр, нарезанный из одного куска
        else:
            raise SystemExit(f"{os.path.basename(path)}: кадр испорчен, публиковать нельзя")
        print(os.path.basename(path), os.path.getsize(path) // 1024, "КБ")


def phone_frame(src):
    """Экран телефона в тонкой рамке со скруглением — на прозрачном фоне."""
    im = Image.open(src).convert("RGBA")
    k, b, rad = 2, 14, 60
    m = Image.new("L", (im.width * k, im.height * k), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, m.width - 1, m.height - 1), rad * k, fill=255)
    im.putalpha(m.resize(im.size, Image.LANCZOS))
    W, H = im.width + 2 * b, im.height + 2 * b
    f = Image.new("RGBA", (W * k, H * k), (0, 0, 0, 0))
    ImageDraw.Draw(f).rounded_rectangle((0, 0, W * k - 1, H * k - 1), (rad + b) * k, fill=(22, 27, 38, 255), outline=(70, 82, 104, 255), width=4)
    f = f.resize((W, H), Image.LANCZOS)
    f.alpha_composite(im, (b, b))
    return f


def hero(out, pc, phone):
    """Главная картинка: монитор с экраном Sofarium и телефон-пульт рядом."""
    W, H = 1800, 960
    bg = Image.new("RGB", (W, H), (9, 13, 24))
    g = Image.new("RGB", (W, H), (9, 13, 24))
    d = ImageDraw.Draw(g)
    d.ellipse((-200, -300, 1000, 800), fill=(18, 52, 104))
    d.ellipse((1000, 300, 2100, 1300), fill=(58, 24, 96))
    bg = Image.blend(bg, g.filter(ImageFilter.GaussianBlur(220)), .9).convert("RGBA")
    scr = Image.open(pc).convert("RGBA").resize((1290, 726), Image.LANCZOS)
    x, y = 70, 90
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((x - 18, y - 18, x + 1308, y + 744), 24, fill=(0, 0, 0, 200))
    bg.alpha_composite(sh.filter(ImageFilter.GaussianBlur(30)))
    d = ImageDraw.Draw(bg)
    d.rounded_rectangle((x - 16, y - 16, x + 1306, y + 742), 22, fill=(20, 24, 34), outline=(62, 72, 94), width=2)
    d.polygon([(x + 555, y + 742), (x + 735, y + 742), (x + 760, y + 812), (x + 530, y + 812)], fill=(26, 31, 44))
    d.rounded_rectangle((x + 430, y + 806, x + 860, y + 820), 7, fill=(38, 45, 62))
    bg.alpha_composite(scr, (x, y))
    ph = phone_frame(phone)
    ph = ph.resize((int(ph.width * 780 / ph.height), 780), Image.LANCZOS)
    px, py = W - ph.width - 70, 120
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((px, py + 12, px + ph.width, py + ph.height + 12), 60, fill=(0, 0, 0, 220))
    bg.alpha_composite(sh.filter(ImageFilter.GaussianBlur(28)))
    bg.alpha_composite(ph, (px, py))
    bg.convert("RGB").save(os.path.join(out, "hero.jpg"), quality=90, optimize=True)
    print("hero.jpg", os.path.getsize(os.path.join(out, "hero.jpg")) // 1024, "КБ")


def main(out, lang="ru"):
    global HIDE_OFF, LANG
    LANG = lang
    srv_settings = SETTINGS["profile"]
    srv_settings["nick"] = srv_settings["user"] = {"en": "Player", "uk": "Гравець"}.get(lang, "Игрок")
    HIDE_OFF = True
    demo_tiles()
    os.makedirs(out, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="gm_raw_")
    T = lambda n: os.path.join(tmp, n)
    http.server.ThreadingHTTPServer.allow_reuse_address = True
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    p = Page()
    try:
        p.js(f"window.name = '{LANG}'", 0)
        p.open("/couch", 1920, 1080)
        p.js("selectGame(0)", 2.5)
        p.shot(T("pc_games.png"))
        p.js("select(0)", 2.5)
        p.shot(T("pc_home.png"))
        p.js("$('setModal').classList.add('show'); paintSet(0)", 1.5)
        p.shot(T("pc_settings.png"))
        p.js("closeSettings(); openPhone()", 1.8)
        p.shot(T("pc_phone.png"))
        p.js("closePhone(); openTiles()", 1.8)
        p.shot(T("pc_tiles.png"))
        p.js("closeTiles(); openGuide()", 1.8)
        p.shot(T("pc_guide.png"))
        for theme in ("xbox", "ps5"):
            p.js(f"location.reload()", 4)
            p.js(f"closeGuide && closeGuide(); applyTheme('{theme}'); selectGame(1)", 2.5)
            p.shot(T(f"pc_{theme}.png"))
        p.open("/phone", 400, 860, 2, True)
        for tab, name in (("couch", "home"), ("remote", "remote"), ("media", "media"), ("more", "settings")):
            p.js(f"showTab('{tab}'); $('hostInput').value = '192.168.1.10'; document.querySelector('.toast, #toast').classList.remove('show')", 1.6)
            p.shot(T(f"ph_{name}.png"))
        p.js("showTab('more'); $('tileList').closest('.li').scrollIntoView({block: 'start'}); $('tileTitle').value = tr('Мой сайт'); $('tileUrl').value = 'example.com'", 1.5)
        p.shot(T("ph_tiles.png"))
        p.js("showTab('remote'); showKeyboardPanel(); kb.value = '%s'" % {"en": "Hello from the phone!", "uk": "Привіт із телефона!"}.get(LANG, "Привет с телефона!"), 1.5)
        p.shot(T("ph_keyboard.png"))
        print("ошибки JS:", p.errors or "нет")
    finally:
        p.p.kill()
        p.p.wait()
        srv.shutdown()
        srv.server_close()
        time.sleep(2)
    for n in os.listdir(tmp):
        if n.startswith("pc_"):
            Image.open(T(n)).convert("RGB").resize((1440, 810), Image.LANCZOS).save(os.path.join(out, n[:-4] + ".jpg"), quality=88, optimize=True)
        elif n.startswith("ph_"):
            f = phone_frame(T(n))
            f.resize((int(f.width * .55), int(f.height * .55)), Image.LANCZOS).save(os.path.join(out, n), optimize=True)
    hero(out, T("pc_games.png"), T("ph_home.png"))


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dist", "docs")
    for code in ("ru", "en", "uk"):
        main(base if code == "ru" else os.path.join(base, code), code)
