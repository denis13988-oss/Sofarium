"""
«Сейчас играешь»: какая игра с витрины запущена прямо сейчас + её статистика.

  • игра — по процессам из её папки (Steam / Xbox / Battle.net), без интернета;
  • время сессии — с момента запуска процесса игры;
  • Steam: всего часов (localconfig.vdf → Playtime) и достижения (кэш библиотеки Steam).
"""
import glob
import json
import os
import re
import time
import urllib.parse

from modules import couch, showcase

try:
    import psutil
except ImportError:
    psutil = None

_cache = {"at": 0.0, "game": None}
_steam_cache = {}   # appid -> (time, {"total_min", "ach", "ach_total", "last_ach"})


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\") + "\\"


def _running():
    """(игра с витрины, её pid'ы, время запуска) — или None."""
    if not psutil:
        return None
    items = [it for it in showcase.list_items() if it.get("folder") and os.path.isdir(it["folder"])]
    if not items:
        return None
    dirs = [(_norm(it["folder"]), it) for it in items]
    found = {}
    for p in psutil.process_iter(["pid", "exe", "create_time"]):
        exe = p.info.get("exe")
        if not exe:
            continue
        e = os.path.normcase(exe)
        for d, it in dirs:
            if e.startswith(d):
                f = found.setdefault(it["key"], {"it": it, "pids": set(), "start": p.info["create_time"] or time.time()})
                f["pids"].add(p.info["pid"])
                f["start"] = min(f["start"], p.info["create_time"] or f["start"])
    if not found:
        return None
    from modules import game_launch
    # если запущено несколько — та, у которой есть окно и которая запущена позже всех
    best = None
    for f in found.values():
        f["hwnd"] = game_launch.game_window(f["pids"])
        if f["hwnd"] and (not best or f["start"] > best["start"]):
            best = f
    return best


def _steam_stats(appid: str) -> dict:
    c = _steam_cache.get(appid)
    if c and time.time() - c[0] < 60:
        return c[1]
    out = {}
    steam = couch.find_steam_dir()
    for ud in sorted(glob.glob(os.path.join(steam, "userdata", "*")), key=os.path.getmtime, reverse=True):
        if not os.path.basename(ud).isdigit() or os.path.basename(ud) == "0":
            continue
        try:
            with open(os.path.join(ud, "config", "localconfig.vdf"), encoding="utf-8", errors="replace") as f:
                text = f.read()
            m = re.search(r'"%s"\s*\{[^{}]*?"Playtime"\s+"(\d+)"' % re.escape(appid), text)
            if m:
                out["total_min"] = int(m.group(1))
        except OSError:
            pass
        try:
            with open(os.path.join(ud, "config", "librarycache", f"{appid}.json"), encoding="utf-8") as f:
                arr = json.load(f)
            ach = next((x[1].get("data") for x in arr if isinstance(x, list) and x and x[0] == "achievements"), None)
            if ach:
                got = ach.get("nAchieved")
                total = ach.get("nTotal")
                unlocked = [a for a in (ach.get("vecHighlight") or []) + (ach.get("vecAchievedHidden") or []) if a.get("bAchieved")]
                if got is None:
                    got = len(unlocked)
                if total is None:
                    total = got + len(ach.get("vecUnachieved") or [])
                out["ach"], out["ach_total"] = got, total
                if unlocked:
                    last = max(unlocked, key=lambda a: a.get("rtUnlocked") or 0)
                    out["last_ach"] = last.get("strName") or ""
        except (OSError, ValueError):
            pass
        if out:
            break
    _steam_cache[appid] = (time.time(), out)
    return out


def current(max_age: float = 3.0):
    """Что сейчас запущено — для экрана GameMaster (с кэшем на пару секунд)."""
    if time.time() - _cache["at"] < max_age:
        return _cache["game"]
    g = None
    try:
        f = _running()
        if f:
            it = f["it"]
            key_q = urllib.parse.quote(it["key"], safe="")
            g = {"key": it["key"], "name": it["name"], "platform": it["platform"], "hwnd": f["hwnd"],
                 "pids": sorted(f["pids"]), "session_min": int((time.time() - f["start"]) // 60),
                 "bg": f"/api/couch/game_art/{key_q}/bg" if it.get("bg_file") else "",
                 "logo": f"/api/couch/game_art/{key_q}/logo" if it.get("logo_file") else ""}
            if it.get("steam_appid") and it["platform"] == "steam":
                g.update(_steam_stats(it["steam_appid"]))
    except Exception as e:
        print(f"[NowPlaying] {e}")
    _cache.update(at=time.time(), game=g)
    return g


def public(g):
    """Без служебных полей — для экрана."""
    if not g:
        return None
    return {k: v for k, v in g.items() if k not in ("pids", "hwnd")}
