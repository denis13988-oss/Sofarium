"""
«Диванный экран» — полноэкранное меню на мониторе в стиле игровой консоли.

- Игры Steam (все библиотеки) с обложками, отсортированные по последнему запуску.
- Ярлыки с рабочего стола с крупными иконками (256 px).
- Открытие окна на весь экран (Edge в режиме приложения), фокус «Домой», закрытие.
- Громкость системы (pycaw) для индикатора на экране.
"""
import ctypes
import io
import os
import re
import subprocess
import threading
import time
import winreg
from ctypes import wintypes

from modules.actions import windows

COUCH_TITLE = "Sofarium · Couch"      # на всех языках одинаковый: по нему ищем своё окно
OLD_COUCH_TITLES = ("GameMaster — Диван", "GameMaster — Couch", "Jarvis — Диван")   # окна прежних версий
COUCH_TITLES = [t.lower() for t in (COUCH_TITLE, *OLD_COUCH_TITLES)]
COUCH_URL = "http://localhost:5050/couch"
EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
# То, что не является играми
NOT_GAMES = re.compile(r"redistributable|proton|steam linux runtime|steamvr|steamworks|soundtrack|dedicated server|"
                       r"\bsdk\b|benchmark|wallpaper engine", re.I)


# ====================================================================== Steam

def find_steam_dir(config_path: str = "") -> str:
    if config_path and os.path.exists(config_path):
        return os.path.dirname(config_path)
    for hive, key, val in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                           (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath")):
        try:
            with winreg.OpenKey(hive, key) as k:
                p = os.path.normpath(winreg.QueryValueEx(k, val)[0])
                if os.path.isdir(p):
                    return p
        except OSError:
            pass
    default = os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Steam")
    return default if os.path.isdir(default) else ""


def find_steam_exe(config_path: str = "") -> str:
    """Путь к steam.exe; пустая строка — Steam на этом компьютере не установлен."""
    if config_path and os.path.exists(config_path):
        return config_path
    d = find_steam_dir()
    return os.path.join(d, "steam.exe") if d else ""


def find_browser() -> str:
    """Edge (лучше всего: режим киоска) или Chrome — где бы они ни стояли: стандартные папки, установка «для себя»
    в профиле пользователя, запись в реестре. Пустая строка — нет ни того, ни другого."""
    cands = list(EDGE_PATHS)
    for exe in ("msedge.exe", "chrome.exe"):
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                    cands.append(os.path.normpath(winreg.QueryValueEx(k, None)[0].strip('"')))
            except OSError:
                pass
        if exe == "msedge.exe":
            cands.append(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Edge", "Application", exe))
        else:
            cands += CHROME_PATHS
            cands.append(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", exe))
    # сначала любой Edge, потом Chrome
    cands.sort(key=lambda p: "chrome" in os.path.basename(p).lower())
    return next((p for p in cands if p and os.path.isfile(p)), "")


def parse_vdf(text: str) -> dict:
    """Минимальный парсер Valve KeyValues (VDF/ACF)."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    root, stack, key = {}, [], None
    cur = root
    for s, brace in tokens:
        if brace == "{":
            new = {}
            if key is not None:
                cur[key] = new
            stack.append(cur)
            cur, key = new, None
        elif brace == "}":
            cur = stack.pop() if stack else root
            key = None
        else:
            s = s.replace('\\\\', '\\').replace('\\"', '"')
            if key is None:
                key = s
            else:
                cur[key] = s
                key = None
    return root


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def _last_played(steam_dir: str) -> dict:
    """appid -> время последнего запуска (из userdata/*/config/localconfig.vdf)."""
    out = {}
    udir = os.path.join(steam_dir, "userdata")
    if not os.path.isdir(udir):
        return out
    for uid in os.listdir(udir):
        cfg = os.path.join(udir, uid, "config", "localconfig.vdf")
        text = _read(cfg)
        if not text:
            continue
        # Быстрый путь без полного разбора огромного файла
        for m in re.finditer(r'"(\d+)"\s*\{[^{}]*?"LastPlayed"\s*"(\d+)"', text):
            appid, ts = m.group(1), int(m.group(2))
            if ts > out.get(appid, 0):
                out[appid] = ts
    return out


_games_cache = {"t": 0, "data": []}


def list_steam_games(config_path: str = "", max_age: float = 60.0):
    if time.time() - _games_cache["t"] < max_age and _games_cache["data"]:
        return _games_cache["data"]
    steam_dir = find_steam_dir(config_path)
    libs = [steam_dir]
    lf = parse_vdf(_read(os.path.join(steam_dir, "steamapps", "libraryfolders.vdf")))
    for v in (lf.get("libraryfolders") or {}).values():
        if isinstance(v, dict) and v.get("path"):
            p = os.path.normpath(v["path"])
            if p.lower() not in [x.lower() for x in libs]:
                libs.append(p)
    last = _last_played(steam_dir)
    games = {}
    for lib in libs:
        sa = os.path.join(lib, "steamapps")
        if not os.path.isdir(sa):
            continue
        for fn in os.listdir(sa):
            if not (fn.startswith("appmanifest_") and fn.endswith(".acf")):
                continue
            st = parse_vdf(_read(os.path.join(sa, fn))).get("AppState") or {}
            appid, name = st.get("appid"), st.get("name")
            if not appid or not name or NOT_GAMES.search(name) or appid == "228980":
                continue
            inst = st.get("installdir") or ""
            games[appid] = {"appid": appid, "name": name, "last": last.get(appid, 0),
                            "dir": os.path.join(sa, "common", inst) if inst else ""}
    data = sorted(games.values(), key=lambda g: (-g["last"], g["name"].lower()))
    _games_cache.update(t=time.time(), data=data)
    return data


def steam_art_path(appid: str, kind: str = "portrait", config_path: str = "") -> str:
    """Локальная обложка из кэша Steam (без интернета)."""
    if not re.fullmatch(r"\d+", str(appid)):
        return ""
    cache = os.path.join(find_steam_dir(config_path), "appcache", "librarycache")
    names = {"portrait": ["library_600x900.jpg", "library_600x900_2x.jpg", "library_capsule.jpg",
                          "header.jpg", "library_header.jpg"],
             "hero": ["library_hero.jpg", "header.jpg", "library_header.jpg"],
             "logo": ["logo.png"]}.get(kind, ["header.jpg"])
    d = os.path.join(cache, str(appid))
    for n in names:
        p = os.path.join(d, n)
        if os.path.isfile(p):
            return p
    # Новые версии Steam иногда кладут файлы во вложенные папки с хэшами
    if os.path.isdir(d):
        found = {}
        for root, _, files in os.walk(d):
            for n in names:
                if n in files and n not in found:
                    found[n] = os.path.join(root, n)
        for n in names:  # по приоритету: вертикальная обложка лучше горизонтальной
            if n in found:
                return found[n]
    for n in names:  # старый плоский формат: <appid>_library_600x900.jpg
        p = os.path.join(cache, f"{appid}_{n}")
        if os.path.isfile(p):
            return p
    return ""


def launch_steam_game(appid: str) -> bool:
    if not re.fullmatch(r"\d+", str(appid)):
        return False
    os.startfile(f"steam://rungameid/{appid}")
    return True


# ====================================================================== ярлыки

def _desktop_dirs():
    return [os.path.join(os.path.expanduser("~"), "Desktop"), r"C:\Users\Public\Desktop"]


def _url_target(path: str) -> str:
    m = re.search(r"^URL=(.+)$", _read(path), re.M)
    return m.group(1).strip() if m else ""


def list_shortcuts():
    """Ярлыки рабочего стола. Steam-игры (.url steam://rungameid) пропускаем — они уже в разделе «Игры»."""
    items, seen = [], set()
    dirs = []
    for d in _desktop_dirs():
        if not os.path.isdir(d):
            continue
        dirs.append(d)
        # папки с одними ярлыками («Игры», «Лаунчеры и моды», «Программы») — тоже рабочий стол
        for sub in sorted(os.listdir(d), key=str.lower):
            sp = os.path.join(d, sub)
            try:
                inner = [f.lower() for f in os.listdir(sp)] if os.path.isdir(sp) else []
            except OSError:
                inner = []
            if inner and all(f.endswith((".lnk", ".url")) or f == "desktop.ini" for f in inner):
                dirs.append(sp)
    for d in dirs:
        for fn in sorted(os.listdir(d), key=str.lower):
            low = fn.lower()
            if not low.endswith((".lnk", ".url")):
                continue
            name = os.path.splitext(fn)[0]
            if name.lower() in seen:
                continue
            path = os.path.join(d, fn)
            if low.endswith(".url") and _url_target(path).startswith("steam://rungameid"):
                continue
            seen.add(name.lower())
            items.append({"id": f"{len(items)}", "name": name, "path": path})
    return items


def launch_shortcut(path: str) -> bool:
    allowed = [os.path.normcase(os.path.abspath(d)) for d in _desktop_dirs()]
    p = os.path.normcase(os.path.abspath(path))
    if not any(p.startswith(a + os.sep) for a in allowed) or not os.path.isfile(p):
        return False
    os.startfile(path)
    return True


# ---------------------------------------------------------------------- иконки 256px

class SHFILEINFOW(ctypes.Structure):
    _fields_ = [("hIcon", wintypes.HICON), ("iIcon", ctypes.c_int), ("dwAttributes", wintypes.DWORD),
                ("szDisplayName", wintypes.WCHAR * 260), ("szTypeName", wintypes.WCHAR * 80)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
                ("hbmMask", wintypes.HBITMAP), ("hbmColor", wintypes.HBITMAP)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


_icon_cache = {}
_icon_lock = threading.Lock()

# Отдельные экземпляры DLL с правильными 64-битными типами дескрипторов
_u32 = ctypes.WinDLL("user32")
_g32 = ctypes.WinDLL("gdi32")
_u32.GetIconInfo.argtypes = (wintypes.HICON, ctypes.POINTER(ICONINFO))
_u32.GetDC.argtypes = (wintypes.HWND,)
_u32.GetDC.restype = wintypes.HDC
_u32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
_u32.DestroyIcon.argtypes = (wintypes.HICON,)
_g32.GetDIBits.argtypes = (wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                           ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT)
_g32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
IID_IImageList = GUID(0x46EB5926, 0x582E, 0x4017, (ctypes.c_ubyte * 8)(0x9F, 0xDF, 0xE8, 0x99, 0x8D, 0xAA, 0x09, 0x50))


def _hicon_to_png(hicon) -> bytes:
    from PIL import Image
    user32, gdi32 = _u32, _g32
    info = ICONINFO()
    if not user32.GetIconInfo(hicon, ctypes.byref(info)):
        return b""
    try:
        bmp = info.hbmColor
        if not bmp:
            return b""
        size = 256
        bih = BITMAPINFOHEADER()
        bih.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        hdc = user32.GetDC(None)
        # узнаём реальный размер
        gdi32.GetDIBits(hdc, bmp, 0, 0, None, ctypes.byref(bih), 0)
        w, h = bih.biWidth, abs(bih.biHeight)
        if w <= 0 or h <= 0:
            user32.ReleaseDC(None, hdc)
            return b""
        bih.biHeight = -h
        bih.biBitCount = 32
        bih.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(hdc, bmp, 0, h, buf, ctypes.byref(bih), 0)
        user32.ReleaseDC(None, hdc)
        img = Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1)
        if img.getchannel("A").getextrema()[1] == 0:  # иконка без альфа-канала
            img = img.convert("RGB").convert("RGBA")
        bbox = img.getbbox()
        if bbox:
            img = img.crop(bbox)
        # маленькие иконки внутри jumbo-холста растягиваем
        if max(img.size) < size:
            scale = size / max(img.size)
            img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue()
    finally:
        if info.hbmColor:
            gdi32.DeleteObject(info.hbmColor)
        if info.hbmMask:
            gdi32.DeleteObject(info.hbmMask)


def shortcut_icon_png(path: str) -> bytes:
    with _icon_lock:
        if path in _icon_cache:
            return _icon_cache[path]
    png = b""
    try:
        ctypes.windll.ole32.CoInitialize(None)
        shell32 = ctypes.windll.shell32
        sfi = SHFILEINFOW()
        SHGFI_SYSICONINDEX = 0x4000
        shell32.SHGetFileInfoW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(SHFILEINFOW),
                                           wintypes.UINT, wintypes.UINT)
        shell32.SHGetFileInfoW.restype = ctypes.c_size_t
        if shell32.SHGetFileInfoW(path, 0, ctypes.byref(sfi), ctypes.sizeof(sfi), SHGFI_SYSICONINDEX):
            ppv = ctypes.c_void_p()
            SHIL_JUMBO = 4
            if shell32.SHGetImageList(SHIL_JUMBO, ctypes.byref(IID_IImageList), ctypes.byref(ppv)) == 0 and ppv:
                vtbl = ctypes.cast(ctypes.cast(ppv, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
                GetIcon = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_uint,
                                             ctypes.POINTER(wintypes.HICON))(vtbl[10])
                Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
                hicon = wintypes.HICON()
                if GetIcon(ppv, sfi.iIcon, 0x1, ctypes.byref(hicon)) == 0 and hicon:
                    png = _hicon_to_png(hicon)
                    _u32.DestroyIcon(hicon)
                Release(ppv)
    except Exception as e:
        print(f"[Couch] Иконка {os.path.basename(path)}: {e}")
    with _icon_lock:
        _icon_cache[path] = png
    return png


# ====================================================================== громкость

_vol_tls = threading.local()


def _endpoint_volume():
    """Регулятор громкости устройства по умолчанию. Полный поиск устройства (GetSpeakers) — ~27 мс
    процессора, а диван спрашивает громкость каждые 2 с: держим регулятор (на поток — так требует COM)
    и пересоздаём, только если Windows сменила устройство по умолчанию."""
    ctypes.windll.ole32.CoInitialize(None)
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    dev = AudioUtilities.GetDeviceEnumerator().GetDefaultAudioEndpoint(0, 1)   # eRender, eMultimedia
    dev_id = dev.GetId()
    cached = getattr(_vol_tls, "ev", None)
    if cached and cached[0] == dev_id:
        return cached[1]
    ev = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)
    _vol_tls.ev = (dev_id, ev)
    return ev


def get_volume():
    try:
        ev = _endpoint_volume()
        return {"level": round(ev.GetMasterVolumeLevelScalar() * 100), "muted": bool(ev.GetMute())}
    except Exception:
        _vol_tls.ev = None
        return {"level": None, "muted": False}


def set_volume(level: int):
    try:
        ev = _endpoint_volume()
        ev.SetMute(0, None)
        ev.SetMasterVolumeLevelScalar(max(0, min(100, int(level))) / 100.0, None)
        return True
    except Exception as e:
        print(f"[Couch] Громкость: {e}")
        return False


# ====================================================================== окно

def find_couch_window():
    # пока страница грузится, у окна вместо названия — адрес
    return windows.find_window(COUCH_TITLES) or windows.find_window(["localhost:5050/couch"])


def couch_window_exists() -> bool:
    """Окно дивана есть, даже если его спрятала Windows (XBOX mode прячет все окна)."""
    return bool(windows.find_window(COUCH_TITLES, include_hidden=True))


def is_couch_site_window(hwnd) -> bool:
    """Окно сайта (YouTube и сайты), открытое диванным браузером: тот же процесс Edge, что и диван."""
    if not hwnd:
        return False
    home = windows.find_window(COUCH_TITLES, include_hidden=True)
    return bool(home) and int(hwnd) != int(home) and windows._pid(hwnd) == windows._pid(home)


def go_home_from_site(hwnd=None) -> bool:
    """Закрыть окно сайта диванного браузера и вернуться на экран Sofarium."""
    hwnd = hwnd or windows.user32.GetForegroundWindow()
    if not is_couch_site_window(hwnd):
        return False
    print(f"[Couch] «Домой» — закрываю «{windows._title(hwnd)}», возвращаю Sofarium")
    # 1) сначала диван — вперёд: он накрывает сайт, и при закрытии ничего не мелькает
    home = find_couch_window()
    if home:
        windows.focus_window(home)
        park_cursor()
    # 2) закрываем через сам браузер (CDP): так не всплывёт «Закрыть все вкладки?», если сайт наоткрывал рекламы
    closed = close_site_pages()
    time.sleep(0.4)
    if not closed or windows.user32.IsWindow(hwnd):
        windows.close_window_by_id(hwnd)
    if home:
        if windows.user32.GetForegroundWindow() != home:
            windows.focus_window(home)
        return True
    for _ in range(10):
        time.sleep(0.2)
        h = find_couch_window()
        if h:
            windows.focus_window(h)
            park_cursor()
            return True
    open_couch_screen()
    return True


CDP_PORT = 9223  # локальный порт управления диванным браузером (только 127.0.0.1)


def migrate_appdata():
    """Разовый переезд %LOCALAPPDATA%\\Jarvis → GameMaster (профиль дивана со входами на сайты, обложки игр).
    Делает сам сервер при старте: так переезд гарантированно случается в настоящей папке Windows."""
    base = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
    old, new = os.path.join(base, "Jarvis"), os.path.join(base, "GameMaster")
    if not os.path.isdir(old):
        return
    # переносим только СВОЮ старую папку (в ней профиль экрана или обложки) — у другого человека «Jarvis»
    # может оказаться папкой совсем другой программы
    if not any(os.path.exists(os.path.join(old, n)) for n in ("couch_profile", "art")):
        return
    try:
        if not os.path.exists(new):
            os.rename(old, new)
            print("[Couch] Данные переехали: %LOCALAPPDATA%\\Jarvis → GameMaster")
            return
        # обе есть: переносим то, чего нет в новой (профиль браузера, обложки)
        def cookies_size(profile):
            for rel in (("Default", "Network", "Cookies"), ("Default", "Cookies")):
                p = os.path.join(profile, *rel)
                if os.path.isfile(p):
                    return os.path.getsize(p)
            return 0
        for name in os.listdir(old):
            src, dst = os.path.join(old, name), os.path.join(new, name)
            if not os.path.exists(dst):
                os.rename(src, dst)
                print(f"[Couch] Перенёс {name} из старой папки Jarvis")
            elif name == "couch_profile" and cookies_size(src) > cookies_size(dst):
                # в новой папке пустой профиль (создан, пока переезд не случился) — берём старый, со входами на сайты;
                # пустой не удаляем, а откладываем
                os.rename(dst, dst + "_empty_" + time.strftime("%Y%m%d%H%M%S"))
                os.rename(src, dst)
                print("[Couch] Вернул профиль дивана со входами на сайты из старой папки Jarvis")
        if not os.listdir(old):
            os.rmdir(old)
    except OSError as e:
        print(f"[Couch] Переезд данных Jarvis → Sofarium: {e} (займёмся при следующем запуске)")


def _profile_dir() -> str:
    return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "GameMaster", "couch_profile")


def _cdp_alive() -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def close_site_pages() -> int:
    """Закрыть все вкладки диванного браузера, кроме самого дивана (YouTube и сайты и их рекламу)."""
    import json as _json
    import urllib.request
    n = 0
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=2) as r:
            pages = _json.loads(r.read().decode("utf-8"))
        for p in pages:
            if p.get("type") == "page" and "5050/couch" not in p.get("url", ""):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/close/{p['id']}", timeout=2).read()
                    n += 1
                except Exception:
                    pass
    except Exception:
        return 0
    return n


def _cdp_alive_retry(tries: int = 3) -> bool:
    """Браузер после сна / в режиме экономии может отвечать медленно — не спешим считать его мёртвым."""
    for i in range(tries):
        if _cdp_alive():
            return True
        if i < tries - 1:
            time.sleep(1.0)
    return False


def ensure_couch_browser() -> bool:
    """Нужен порт управления (для сайтов): окно есть, а порт молчит → перезапускаем диванный браузер."""
    if _cdp_alive_retry(3):
        return True
    print("[Couch] Диванный браузер не отвечает — перезапускаю")
    _kill_couch_browser()
    open_couch_screen()
    for _ in range(30):
        time.sleep(0.5)
        if _cdp_alive():
            return True
    return False


def _kill_couch_browser():
    """Закрывает ТОЛЬКО Edge с профилем Sofarium (обычный браузер не трогаем)."""
    cmd = ("Get-CimInstance Win32_Process -Filter \"name='msedge.exe' or name='chrome.exe'\" | "
           "Where-Object { $_.CommandLine -match 'Sofarium\\\\couch_profile' } | ForEach-Object { $_.ProcessId }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                           timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        pids = [p.strip() for p in r.stdout.split() if p.strip().isdigit()]
        for pid in pids:
            subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if pids:
            time.sleep(1.0)
    except Exception as e:
        print(f"[Couch] Не удалось перезапустить диванный браузер: {e}")


_open_lock = threading.Lock()
_opening_until = 0.0


def open_couch_screen() -> str:
    """Открывает диванный экран на весь монитор или выводит его на передний план.
    Окно уже есть — только выводим вперёд (никогда не убиваем рабочий браузер).
    Его зовут сразу несколько потоков (сторож, автооткрытие, кнопки) — поэтому замок и
    «открывается до…»: пока Edge стартует, второе окно не запускаем."""
    global _opening_until
    with _open_lock:
        hwnd = find_couch_window()
        if hwnd:
            windows.focus_window(hwnd)
            return "Диванный экран на переднем плане."
        if couch_window_exists():
            # окно есть, но спрятано (XBOX mode) — второе не открываем
            return "Диванный экран уже открыт (спрятан XBOX mode)."
        if time.time() < _opening_until:
            return "Диванный экран уже открывается..."
        browser = find_browser()
        if not browser:
            # ни Edge, ни Chrome: открываем в браузере по умолчанию — и минуту не повторяем
            # (иначе сторож, не найдя окна, каждые 3 секунды открывал бы новую вкладку)
            _opening_until = time.time() + 60
            os.startfile(COUCH_URL)
            return "Открыл диванный экран в браузере (нажмите F11 для полного экрана)."
        if _cdp_alive_retry(2):
            # диванный браузер уже работает (например, открыт сайт), а окна дивана нет — открываем его
            # окном этого же браузера, сразу на весь экран
            if _cdp_new_window(COUCH_URL):
                _opening_until = time.time() + 8
                threading.Thread(target=_focus_couch_later, daemon=True).start()
                return "Открываю диванный экран на мониторе."
        # окна дивана нет и порт молчит: висящий в фоне старый экземпляр мешает запуску — закрываем
        _kill_couch_browser()
        profile = _profile_dir()
        os.makedirs(profile, exist_ok=True)
        # Режим киоска Edge: всё на весь экран без рамок и без всплывашки «Чтобы выйти из
        # полноэкранного режима…» (и у дивана, и у окон YouTube и сайты)
        subprocess.Popen([browser, "--kiosk", COUCH_URL, "--edge-kiosk-type=fullscreen", "--kiosk-printing",
                          f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                          f"--remote-debugging-port={CDP_PORT}", "--remote-debugging-address=127.0.0.1",
                          "--disable-background-mode", "--lang=ru",
                          "--force-dark-mode",   # тёмный фон новых окон — без белой вспышки при открытии
                          "--autoplay-policy=no-user-gesture-required", "--disable-features=Translate"],
                         creationflags=subprocess.CREATE_NO_WINDOW)
        _opening_until = time.time() + 15
    threading.Thread(target=_focus_couch_later, daemon=True).start()
    return "Открываю диванный экран на мониторе."


def _couch_target_ids() -> list:
    import json as _json
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=2) as r:
            pages = _json.loads(r.read().decode("utf-8"))
        return [p["id"] for p in pages if p.get("type") == "page" and "5050/couch" in p.get("url", "")]
    except Exception:
        return []


def recover_hidden_couch() -> bool:
    """После выхода из XBOX mode Windows иногда оставляет окно дивана спрятанным (cloaked) — и
    на экране висит голый рабочий стол. Сначала пробуем просто вывести окно вперёд; не вышло —
    открываем свежее окно дивана (на весь экран) и закрываем застрявшее."""
    old = windows.find_window(COUCH_TITLES, include_hidden=True)
    if old:
        windows.focus_window(old)
        for _ in range(4):
            time.sleep(0.1)
            if find_couch_window():
                print("[Couch] Диван снова виден после XBOX mode")
                return True
    stuck = _couch_target_ids()
    if not _cdp_alive() or not _cdp_new_window(COUCH_URL):
        return False
    for _ in range(40):
        time.sleep(0.15)
        h = find_couch_window()
        if h:
            windows.focus_window(h)
            park_cursor()
            break
    import urllib.request
    for tid in stuck:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/close/{tid}", timeout=2).read()
        except Exception:
            pass
    print(f"[Couch] Диван застрял спрятанным после XBOX mode — открыл заново (закрыл {len(stuck)} старых)")
    return True


def _focus_couch_later():
    for _ in range(30):
        time.sleep(0.5)
        h = find_couch_window()
        if h:
            windows.focus_window(h)
            return


def _cdp_new_window(url: str) -> bool:
    """Новое окно работающего диванного браузера — сразу на весь экран (через CDP)."""
    import asyncio
    import json as _json

    async def go():
        import aiohttp
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=aiohttp.ClientTimeout(total=3)) as r:
                ws_url = (await r.json())["webSocketDebuggerUrl"]
            async with s.ws_connect(ws_url, max_msg_size=0) as ws:
                await ws.send_str(_json.dumps({"id": 1, "method": "Target.createTarget",
                                               "params": {"url": url, "newWindow": True, "windowState": "fullscreen"}}))
                while True:
                    m = _json.loads((await ws.receive(timeout=10)).data)
                    if m.get("id") == 1:
                        return bool((m.get("result") or {}).get("targetId"))
    try:
        return asyncio.run(go())
    except Exception as e:
        print(f"[Couch] Новое окно дивана через браузер: {e}")
        return False


def park_cursor():
    """Убираем курсор к правому краю, ближе к низу — чтобы не висел посреди экрана.
    (Не в самый угол: там у Windows «показать рабочий стол».)"""
    try:
        from modules import cursor_hider
        u = ctypes.windll.user32
        w, h = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        x, y = w - 1, int(h * 0.82)
        cursor_hider.expect_position(x, y)   # это не «пользователь двинул мышь»
        u.SetCursorPos(x, y)
    except Exception:
        pass


_DESKTOP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


XBOX_APP_EXES = ("xboxpcapp.exe", "xboxapp.exe", "gamingapp.exe", "xboxfullscreenexperience.exe")


def taskbar_shown() -> bool:
    """Панель задач на экране (полноэкранный XBOX mode её прячет)."""
    h = windows.user32.FindWindowW("Shell_TrayWnd", None)
    return bool(h) and bool(windows.user32.IsWindowVisible(h)) and not windows._is_cloaked(h)


def is_fullscreen_window(hwnd) -> bool:
    """Окно накрывает весь монитор целиком (как XBOX mode / игра), а не просто развёрнуто."""
    if not hwnd:
        return False
    r = wintypes.RECT()
    if not windows.user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return False
    sw, sh = windows.user32.GetSystemMetrics(0), windows.user32.GetSystemMetrics(1)
    return r.left <= 0 and r.top <= 0 and r.right >= sw and r.bottom >= sh


def is_xbox_app_window(hwnd) -> bool:
    """Окно приложения Xbox (то, что остаётся на экране после выхода из XBOX mode)."""
    if not hwnd:
        return False
    try:
        exe = windows._exe(windows._pid(hwnd)).lower()
        title = windows._title(hwnd).strip().lower()
        return exe in XBOX_APP_EXES or (exe == "applicationframehost.exe" and title.startswith("xbox"))
    except Exception:
        return False


def is_desktop_window(hwnd) -> bool:
    """Пустой рабочий стол / панель задач (или вообще ничего) — тут диван должен вернуться."""
    if not hwnd:
        return True
    try:
        if windows._class(hwnd) in _DESKTOP_CLASSES:
            return True
        return windows._exe(windows._pid(hwnd)).lower() == "explorer.exe" and not windows._title(hwnd)
    except Exception:
        return False


def is_steam_desktop_window(hwnd) -> bool:
    """Обычное окно Steam (магазин/библиотека), которое вылезает после выхода из Big Picture.
    Big Picture не трогаем: он на весь экран и называется иначе."""
    if not hwnd:
        return False
    try:
        if windows._exe(windows._pid(hwnd)).lower() != "steamwebhelper.exe":
            return False
        if windows._title(hwnd).strip() != "Steam":
            return False
        r = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(r))
        u = ctypes.windll.user32
        w, h = r.right - r.left, r.bottom - r.top
        full = w >= u.GetSystemMetrics(0) and h >= u.GetSystemMetrics(1)
        # Маленькие окна Steam — это диалоги (выбор безопасного режима Call of Duty, параметры запуска,
        # соглашения…): их НЕ трогаем никогда, иначе игра не запустится. Убираем только большое главное окно.
        return not full and w >= 900 and h >= 600
    except Exception:
        return False


def close_couch_screen() -> str:
    hwnd = find_couch_window()
    close_site_pages()   # «Выйти» — заодно закрываем и открытые сайты, чтобы ничего не играло в фоне
    if hwnd:
        windows.close_window_by_id(hwnd)
        return "Диванный экран закрыт."
    return "Диванный экран не открыт."
