"""
Витрина «Недавно играли» на диванном экране: игры Steam, Xbox (Game Pass) и Battle.net
одним рядом — по времени последнего запуска, с обложками и свежей новостью из Steam.

Откуда что берётся:
  • Steam — appmanifest + localconfig.vdf (время запуска), обложки из кэша библиотеки Steam;
  • Xbox / Game Pass — папки XboxGames\\*\\Content\\MicrosoftGame.config, запуск через AUMID
    (Get-StartApps), «последний запуск» — время изменения папки пакета в %LOCALAPPDATA%\\Packages;
  • Battle.net — %APPDATA%\\Battle.net\\Battle.net.config (LastPlayed), пути — из product.db;
  • новости — официальные объявления разработчиков в Steam (ISteamNews, без ключа),
    для игр не из Steam — ищем такую же игру в магазине Steam по точному названию.
Обложки, скачанные из интернета, кэшируются в %LOCALAPPDATA%\\GameMaster\\art.
"""
import glob
import html
import json
import os
import re
import string
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from modules import couch

ART_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "GameMaster", "art")
CACHE_PATH = os.path.join(ART_DIR, "showcase_cache.json")
MAX_ITEMS = 12   # диван сам показывает сколько нужно: GameMaster — 6, Xbox — 8, PlayStation — 12
NEWS_TTL = 3 * 3600
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) GameMaster/1.0"

# Не игры: моды, инструменты и т.п.
NOT_GAME = re.compile(r"script extender|\bskse\b|\bf4se\b|\bnvse\b|mod organizer|creation kit|"
                      r"\bdlc\b|game stub|launch tracker|trial pack|content pack|campaign pack", re.I)

# Battle.net: код в Battle.net.config → (название, как зовётся папка игры)
BNET_GAMES = {
    "wow": "World of Warcraft", "wowf": "World of Warcraft", "wow_classic": "World of Warcraft Classic",
    "wow_classic_era": "World of Warcraft Classic", "fenris": "Diablo IV", "pro": "Overwatch 2",
    "osi": "Diablo II Resurrected", "d3": "Diablo III", "hs_beta": "Hearthstone", "s2": "StarCraft II",
    "w3": "Warcraft III", "heroes": "Heroes of the Storm", "anbs": "Diablo Immortal",
    "s1": "StarCraft", "lazr": "Call of Duty: MW2 Campaign Remastered",
}

_lock = threading.Lock()
_items_cache = {"t": 0.0, "data": []}
_cache = None            # {"steam_ids": {name: appid|0}, "news": {appid: {...}}}
_news_thread = None


# ---------------------------------------------------------------------- кэш на диске

def _load_cache():
    global _cache
    if _cache is None:
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                _cache = json.load(f)
        except (OSError, ValueError):
            _cache = {}
        _cache.setdefault("steam_ids", {})
        _cache.setdefault("news", {})
    return _cache


def _save_cache():
    try:
        os.makedirs(ART_DIR, exist_ok=True)
        tmp = CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False)
        os.replace(tmp, CACHE_PATH)
    except OSError:
        pass


def _http_json(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _download(url, path, timeout=15) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        if len(data) < 1000:
            return False
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return True
    except Exception:
        return False


def _norm(s: str) -> str:
    s = re.sub(r"[®™©]", "", s or "").lower()
    return re.sub(r"[^a-z0-9а-яё]+", " ", s).strip()


# ---------------------------------------------------------------------- Steam

def _steam_items(fresh=False):
    out = []
    for g in couch.list_steam_games(max_age=0 if fresh else 60):
        if NOT_GAME.search(g["name"]):
            continue
        out.append({"key": f"steam:{g['appid']}", "name": re.sub(r"[®™]", "", g["name"]).strip(),
                    "platform": "steam", "last": g["last"], "steam_appid": g["appid"], "folder": g.get("dir", "")})
    return out


# ---------------------------------------------------------------------- Xbox / Game Pass

_start_apps = {"t": 0.0, "data": {}}


def _get_start_apps() -> dict:
    """AUMID → название (из меню «Пуск»)."""
    if time.time() - _start_apps["t"] < 600 and _start_apps["data"]:
        return _start_apps["data"]
    data = {}
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                           capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
        arr = json.loads(r.stdout.decode("utf-8", "replace") or "[]")
        if isinstance(arr, dict):
            arr = [arr]
        for a in arr:
            if a.get("AppID"):
                data[a["AppID"]] = a.get("Name") or ""
    except Exception as e:
        print(f"[Showcase] Get-StartApps: {e}")
    _start_apps.update(t=time.time(), data=data)
    return data


def _xbox_items():
    out = []
    roots = [f"{d}:\\XboxGames" for d in string.ascii_uppercase if os.path.isdir(f"{d}:\\XboxGames")]
    if not roots:
        return out
    apps = None
    pkgs = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Packages")
    for root in roots:
        for cfg in glob.glob(os.path.join(root, "*", "Content", "MicrosoftGame.config")):
            try:
                g = ET.parse(cfg).getroot()
            except Exception:
                continue
            ident = g.find("Identity")
            exe = g.find("ExecutableList/Executable")
            if ident is None or exe is None or not exe.get("Name"):
                continue   # DLC и «заглушки» без exe — не игры
            name_id = ident.get("Name", "")
            if apps is None:
                apps = _get_start_apps()
            aumid = next((a for a in apps if a.split("_")[0] == name_id and "!" in a), "")
            if not aumid:
                continue
            title = apps.get(aumid) or name_id
            if NOT_GAME.search(title):
                continue
            pfn = aumid.split("!")[0]
            try:
                last = os.path.getmtime(os.path.join(pkgs, pfn))
            except OSError:
                last = 0
            content = os.path.dirname(cfg)
            sv = g.find("ShellVisuals")
            splash = ""
            if sv is not None:
                for attr in ("SplashScreenImage", "Square480x480Logo", "Square150x150Logo"):
                    p = sv.get(attr)
                    if p and os.path.isfile(os.path.join(content, p.replace("/", "\\"))):
                        splash = os.path.join(content, p.replace("/", "\\"))
                        break
            out.append({"key": f"xbox:{pfn}", "name": re.sub(r"[®™]", "", title).strip(), "platform": "xbox",
                        "last": int(last), "aumid": aumid, "art_file": splash, "folder": content})
    return out


# ---------------------------------------------------------------------- Battle.net

def _bnet_exe() -> str:
    import winreg
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Battle.net"),
                      (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Battle.net")):
        try:
            with winreg.OpenKey(hive, key) as k:
                p = winreg.QueryValueEx(k, "DisplayIcon")[0].split(",")[0].strip('"')
                if os.path.isfile(p):
                    return p
        except OSError:
            pass
    for p in (r"C:\Program Files (x86)\Battle.net\Battle.net.exe", r"C:\Program Files\Battle.net\Battle.net.exe"):
        if os.path.isfile(p):
            return p
    return ""


def _bnet_paths() -> list:
    try:
        with open(r"C:\ProgramData\Battle.net\Agent\product.db", "rb") as f:
            raw = f.read().decode("latin-1")
        return sorted(set(m.replace("/", "\\") for m in re.findall(r"[A-Z]:[\\/][ -~]{2,120}", raw)))
    except OSError:
        return []


def _bnet_items():
    out = []
    exe = _bnet_exe()
    if not exe:
        return out
    try:
        with open(os.path.join(os.environ.get("APPDATA", ""), "Battle.net", "Battle.net.config"), "r", encoding="utf-8") as f:
            games = (json.load(f).get("Games") or {})
    except (OSError, ValueError):
        return out
    paths = _bnet_paths()
    for code, info in games.items():
        name = BNET_GAMES.get(code)
        if not name or not isinstance(info, dict):
            continue
        folder = next((p for p in paths if os.path.basename(p).lower() == name.lower().split(":")[0]
                       or os.path.basename(p).lower().startswith(name.lower())), "")
        if not folder or not os.path.isdir(folder):
            continue
        # иконка — из exe самой игры (рекурсивно, но неглубоко)
        game_exe = ""
        for pat in ("*.exe", "_*_\\*.exe"):
            for p in glob.glob(os.path.join(folder, pat)):
                b = os.path.basename(p).lower()
                if "launcher" in b or "error" in b or "crash" in b:
                    continue
                game_exe = p
                break
            if game_exe:
                break
        last = int(info.get("LastPlayed") or info.get("LastActioned") or 0)
        out.append({"key": f"bnet:{code}", "name": name, "platform": "battlenet", "last": last,
                    "bnet_code": code, "bnet_exe": exe, "icon_exe": game_exe, "folder": folder})
    return out


# ---------------------------------------------------------------------- Steam: поиск, обложки, новости

def _steam_lookup(name: str) -> str:
    """Игра не из Steam → её appid в магазине Steam (для новостей и обложек). '' — не нашли."""
    c = _load_cache()
    key = _norm(name)
    if key in c["steam_ids"]:
        return c["steam_ids"][key] or ""
    appid = ""
    try:
        d = _http_json("https://store.steampowered.com/api/storesearch/?" +
                       urllib.parse.urlencode({"term": name, "cc": "UA", "l": "english"}))
        for it in d.get("items", []):
            if _norm(it.get("name")) == key:
                appid = str(it.get("id"))
                break
    except Exception:
        return ""   # нет сети — попробуем позже, не запоминаем
    c["steam_ids"][key] = appid
    _save_cache()
    return appid


def _clean_text(s: str) -> str:
    s = re.sub(r"\[/?[a-z0-9*]+(=[^\]]*)?\]", " ", s or "", flags=re.I)   # bbcode
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"https?://\S+|\{STEAM_CLAN_IMAGE\}\S*", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def _fetch_news(appid: str):
    c = _load_cache()
    old = c["news"].get(appid)
    if old and time.time() - old.get("fetched", 0) < NEWS_TTL:
        return
    try:
        d = _http_json("https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?" + urllib.parse.urlencode(
            {"appid": appid, "count": 3, "maxlength": 400, "feeds": "steam_community_announcements"}))
        items = (d.get("appnews") or {}).get("newsitems") or []
        news = None
        if items:
            n = max(items, key=lambda x: x.get("date", 0))
            news = {"title": _clean_text(n.get("title"))[:140], "text": _clean_text(n.get("contents"))[:220],
                    "date": n.get("date", 0), "url": n.get("url", "")}
        c["news"][appid] = {"fetched": time.time(), "item": news}
        _save_cache()
    except Exception:
        pass


def _ensure_art(item):
    """Картинки для карточки: bg (широкая), logo (прозрачный логотип, если есть)."""
    appid = item.get("steam_appid")
    if appid:
        hero = couch.steam_art_path(appid, "hero")
        logo = couch.steam_art_path(appid, "logo")
        if hero:
            item["bg_file"] = hero
        if logo:
            item["logo_file"] = logo
        if not hero:
            p = os.path.join(ART_DIR, f"{appid}_hero.jpg")
            if os.path.isfile(p) or _download(f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/library_hero.jpg", p) \
                    or _download(f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg", p):
                item["bg_file"] = p
        if not logo:
            p = os.path.join(ART_DIR, f"{appid}_logo.png")
            if os.path.isfile(p) or _download(f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/logo.png", p):
                item["logo_file"] = p
    if not item.get("bg_file") and item.get("art_file"):
        item["bg_file"] = item["art_file"]


# ---------------------------------------------------------------------- чёткий фон во весь экран
# Кэш Steam хранит арт игры только 1920×620 — на экране 1920×1080 он растягивается в 1,74 раза и мылится.
# Качаем тот же арт в двойном размере (library_hero_2x, 3840×1240) и 4 официальных скриншота 1920×1080;
# нет 2x-арта — фоном становится чёткий скриншот. Всё кэшируется в ART_DIR, повторная попытка — раз в неделю.
HD_RETRY = 7 * 86400
HD_VER = 3   # поменялись правила скачивания — игры без картинок пробуем снова сразу


def _hero_hash(appid: str) -> str:
    """Новые картинки Steam лежат в папке с хэшем — его видно по пути в кэше библиотеки."""
    p = couch.steam_art_path(appid, "hero") or ""
    d = os.path.basename(os.path.dirname(p))
    return d if re.fullmatch(r"[0-9a-f]{40}", d or "") else ""


def _img_width(path: str) -> int:
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size[0]
    except Exception:
        return 0


def _hd_files(appid: str):
    hero = os.path.join(ART_DIR, f"{appid}_hero2x.jpg")
    wall = os.path.join(ART_DIR, f"{appid}_wall.jpg")
    shots = sorted(glob.glob(os.path.join(ART_DIR, f"{appid}_shot*.jpg")))
    if not os.path.isfile(hero):
        hero = wall if os.path.isfile(wall) else ""   # нет 2x-арта в Steam — обои по игре с Wallhaven
    return hero, shots


def _wallhaven_art(name: str, path: str) -> bool:
    """Запасной чёткий фон: самые популярные обои по точному названию игры (только SFW, 16:9, от 1920×1080)."""
    try:
        q = re.sub(r"\s*[-–:]\s*(game of the year|goty|definitive|enhanced|remastered|special)\b.*$", "", name, flags=re.I).strip()
        url = "https://wallhaven.cc/api/v1/search?" + urllib.parse.urlencode({
            "q": f'"{q}"', "categories": "110", "purity": "100", "atleast": "1920x1080", "ratios": "16x9", "sorting": "favorites"})
        items = (_http_json(url, timeout=15).get("data") or [])[:3]
        for w in items:
            tmp = path + ".tmp"
            if _download(w["path"], tmp, timeout=60) and _img_width(tmp) >= 1920:
                from PIL import Image, ImageOps
                with Image.open(tmp) as im:
                    ImageOps.fit(im.convert("RGB"), (2560, 1440), Image.LANCZOS).save(path, "JPEG", quality=90)
                os.remove(tmp)
                print(f"[Showcase] {name}: фон — обои Wallhaven {w.get('id')}")
                return True
            try:
                os.remove(tmp)
            except OSError:
                pass
    except Exception as e:
        print(f"[Showcase] {name}: Wallhaven: {e}")
    return False


def _apply_hd(item):
    """Подставить скачанные чёткие картинки (без интернета)."""
    appid = item.get("steam_appid")
    if not appid:
        return
    hero, shots = _hd_files(appid)
    item["shots"] = shots
    if hero:
        item["bg_file"] = hero
    elif shots:
        item["bg_file"] = shots[0]


def _ensure_hd(item):
    appid = item.get("steam_appid")
    if not appid:
        return
    c = _load_cache()
    hd = c.setdefault("hd", {})
    hero, shots = _hd_files(appid)
    rec = hd.get(appid) or {}
    if (not hero or not shots) and (rec.get("v") != HD_VER or time.time() - rec.get("t", 0) > HD_RETRY):
        if not hero:
            path = os.path.join(ART_DIR, f"{appid}_hero2x.jpg")
            h = _hero_hash(appid)
            urls = ([f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/{h}/library_hero_2x.jpg"] if h else []) + [
                f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/library_hero_2x.jpg",
                f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/library_hero_2x.jpg"]
            for u in urls:
                if _download(u, path, timeout=30) and _img_width(path) >= 2560:
                    break
                try:
                    os.remove(path)
                except OSError:
                    pass
        if not shots:
            try:
                d = _http_json(f"https://store.steampowered.com/api/appdetails?appids={appid}&filters=screenshots", timeout=15)
                ss = ((d.get(str(appid)) or {}).get("data") or {}).get("screenshots") or []
                for i, s in enumerate(ss[:4]):
                    p = os.path.join(ART_DIR, f"{appid}_shot{i}.jpg")
                    # у старых игр скриншоты 1280×720 — всё равно чётче растянутого арта 1920×620
                    if s.get("path_full") and _download(s["path_full"], p, timeout=30) and _img_width(p) < 1280:
                        os.remove(p)
            except Exception:
                pass
        hero, shots = _hd_files(appid)
        if not hero and not any(_img_width(s) >= 1600 for s in shots):
            _wallhaven_art(item.get("name") or "", os.path.join(ART_DIR, f"{appid}_wall.jpg"))
        hd[appid] = {"t": time.time(), "v": HD_VER}
        _save_cache()
    _apply_hd(item)


def _background_refresh(items):
    """В фоне: ищем игры в Steam, качаем обложки и новости. Карточки обновятся сами."""
    global _news_thread
    for it in items:
        try:
            if not it.get("steam_appid") and it["platform"] != "steam":
                it["steam_appid"] = _steam_lookup(it["name"]) or None
                it["steam_lookup"] = True
            _ensure_art(it)
            _ensure_hd(it)
            if it.get("steam_appid"):
                _fetch_news(it["steam_appid"])
        except Exception as e:
            print(f"[Showcase] {it.get('name')}: {e}")
    with _lock:
        _items_cache["t"] = time.time()
    _news_thread = None


# ---------------------------------------------------------------------- публичное

def list_items(force=False):
    """Список карточек витрины (самые недавние сверху)."""
    global _news_thread
    with _lock:
        if not force and _items_cache["data"] and time.time() - _items_cache["t"] < 60:
            return _items_cache["data"]
    items = []
    for src in (_steam_items, _xbox_items, _bnet_items):
        try:
            items += src(fresh=True) if (force and src is _steam_items) else src()
        except Exception as e:
            print(f"[Showcase] {src.__name__}: {e}")
    items.sort(key=lambda x: -x["last"])
    # одна и та же игра в двух магазинах — оставляем ту, где играли позже
    seen, uniq = set(), []
    for it in items:
        k = _norm(it["name"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(it)
    items = uniq[:MAX_ITEMS]
    c = _load_cache()
    for it in items:   # то, что уже знаем (кэш) — сразу, остальное догрузится в фоне
        if not it.get("steam_appid") and it["platform"] != "steam":
            it["steam_appid"] = c["steam_ids"].get(_norm(it["name"])) or None
        _ensure_art_local(it)
    with _lock:
        _items_cache.update(t=time.time(), data=items)
    if _news_thread is None:
        _news_thread = threading.Thread(target=_background_refresh, args=(items,), daemon=True)
        _news_thread.start()
    return items


def _ensure_art_local(item):
    """Только то, что уже лежит на диске (без интернета) — чтобы ответ был мгновенным."""
    appid = item.get("steam_appid")
    if appid:
        hero = couch.steam_art_path(appid, "hero") or (os.path.join(ART_DIR, f"{appid}_hero.jpg")
                                                         if os.path.isfile(os.path.join(ART_DIR, f"{appid}_hero.jpg")) else "")
        logo = couch.steam_art_path(appid, "logo") or (os.path.join(ART_DIR, f"{appid}_logo.png")
                                                         if os.path.isfile(os.path.join(ART_DIR, f"{appid}_logo.png")) else "")
        if hero:
            item["bg_file"] = hero
        if logo:
            item["logo_file"] = logo
        _apply_hd(item)   # чёткий 2x-арт / скриншоты, если уже скачаны
    if not item.get("bg_file") and item.get("art_file"):
        item["bg_file"] = item["art_file"]


def is_installed(it) -> bool:
    """Игра всё ещё установлена? (удалённые не должны висеть на витрине)"""
    try:
        if it["platform"] == "steam":
            appid = it["key"].split(":", 1)[1]
            return any(g["appid"] == appid for g in couch.list_steam_games(max_age=0))
        if it["platform"] == "xbox":
            return os.path.isfile(it.get("art_file") or "") or any(
                x["key"] == it["key"] for x in _xbox_items())
        if it["platform"] == "battlenet":
            return os.path.isdir(it.get("folder") or "")
    except Exception:
        return True
    return True


def public_items(force=False):
    """То, что уходит на экран (без путей к файлам). force — пересобрать заново (удалённые игры пропадут)."""
    c = _load_cache()
    out = []
    for it in list_items(force=force):
        news = (c["news"].get(it.get("steam_appid") or "") or {}).get("item")
        out.append({
            "key": it["key"], "name": it["name"], "platform": it["platform"], "last": it["last"],
            # ?v= — фон сменился на чёткий: браузер не должен показывать старую (мыльную) картинку из кэша
            "bg": (f"/api/couch/game_art/{urllib.parse.quote(it['key'], safe='')}/bg?v="
                   f"{abs(hash(it['bg_file'])) % 100000}") if it.get("bg_file") else "",
            "logo": f"/api/couch/game_art/{urllib.parse.quote(it['key'], safe='')}/logo" if it.get("logo_file") else "",
            "icon": f"/api/couch/game_art/{urllib.parse.quote(it['key'], safe='')}/icon" if it.get("icon_exe") else "",
            # официальные скриншоты 1920×1080 — «живой фон», пока стоишь на игре
            "shots": [f"/api/couch/game_art/{urllib.parse.quote(it['key'], safe='')}/shot{i}"
                      for i in range(len(it.get("shots") or [])) if it["shots"][i] != it.get("bg_file")],
            "news": news,
        })
    return out


def art_file(key: str, kind: str):
    it = next((x for x in list_items() if x["key"] == key), None)
    if not it:
        return None, b""
    if kind == "bg" and it.get("bg_file"):
        return it["bg_file"], b""
    if kind == "logo" and it.get("logo_file"):
        return it["logo_file"], b""
    if kind.startswith("shot") and kind[4:].isdigit():
        shots = it.get("shots") or []
        i = int(kind[4:])
        if i < len(shots):
            return shots[i], b""
    if kind == "icon" and it.get("icon_exe"):
        return None, couch.shortcut_icon_png(it["icon_exe"])
    return None, b""


def _game_running(folder: str) -> bool:
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"@(Get-Process | Where-Object {{ $_.Path -like '{folder.rstrip(chr(92)).replace(chr(39), chr(39) * 2)}\\*' }}).Count"],
                           capture_output=True, text=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
        return int((r.stdout or "0").strip() or 0) > 0
    except Exception:
        return False


def _bnet_watch(it):
    from modules.actions import windows
    for _ in range(4):
        time.sleep(5)
        if _game_running(it["folder"]):
            return
    # главное окно Battle.net (Chrome_WidgetWin_0), а не всплывашки трея (Qt…Popup)
    for h in windows._enum_top_windows():
        if windows._title(h).strip() == "Battle.net" and windows._class(h).startswith("Chrome_WidgetWin") \
                and windows._exe(windows._pid(h)).lower() == "battle.net.exe":
            if windows.user32.IsIconic(h) or not windows.user32.IsWindowVisible(h):
                windows.user32.ShowWindow(h, 9)   # SW_RESTORE
            windows.focus_window(h)
            print(f"[Showcase] {it['name']} сам не запустился (обновление?) — показываю Battle.net")
            return


def find(key: str):
    return next((x for x in list_items() if x["key"] == key), None)


def launch(key: str) -> str:
    it = find(key)
    if not it:
        return ""
    if not is_installed(it):
        print(f"[Showcase] {it['name']} больше не установлена — убираю с витрины")
        list_items(force=True)
        return "-"   # «удалена»
    if it["platform"] == "steam":
        couch.launch_steam_game(it["key"].split(":", 1)[1])
    elif it["platform"] == "xbox":
        os.startfile(f"shell:AppsFolder\\{it['aumid']}")
    elif it["platform"] == "battlenet":
        # launch_uid — запуск игры по коду Battle.net сразу, без кнопки «Играть»
        subprocess.Popen([it["bnet_exe"], f"--exec=launch_uid {it['bnet_code']}"],
                         creationflags=subprocess.CREATE_NO_WINDOW)
        # Если игре нужно обновление, Battle.net молча ставит его в очередь и ничего не запускает —
        # тогда через 20 с показываем окно Battle.net (видно обновление и кнопку «Играть»)
        threading.Thread(target=_bnet_watch, args=(it,), daemon=True).start()
    else:
        return ""
    print(f"[Showcase] Запуск: {it['name']} ({it['platform']})")
    return it["name"]
