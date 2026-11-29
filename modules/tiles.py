"""Панель главного экрана: какие плитки показывать, в каком порядке, и свои сайты.

config.json → "couch_tiles": [{"id": "steam", "on": true}, …, {"id": "s:1a2b3c4d", "on": true, "title": "…", "url": "https://…", "color": "#…"}]
Встроенные плитки можно скрыть и переставить, свои сайты — ещё и изменить или удалить.
"""
import ipaddress
import re
import secrets
from urllib.parse import urlsplit, urlunsplit

from modules import appconfig

BUILTIN = [
    {"id": "steam", "title": "Steam", "sub": "Big Picture", "color": "#1a9fff", "bg": "#0b2a4d", "icon": "steam"},
    {"id": "xbox", "title": "Xbox", "sub": "Game Pass", "color": "#2ecc40", "bg": "#0c3a14", "icon": "xbox"},
    {"id": "youtube", "title": "YouTube", "sub": "Видео", "color": "#ff3b4f", "bg": "#4a0d14", "icon": "youtube"},
    {"id": "spotify", "title": "Spotify", "sub": "Музыка", "color": "#1ed760", "bg": "#0b3a1f", "icon": "spotify"},
]
_BY_ID = {t["id"]: t for t in BUILTIN}
COLORS = ["#1a9fff", "#22d3ee", "#2ec35c", "#facc15", "#ff8a1f", "#ef4444", "#ff4fa3", "#8b5cf6"]
MAX_TILES = 16
ID_RE = re.compile(r"s:[0-9a-f]{8}")
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")


def clean_title(s) -> str:
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(s or "")).split())[:24]


def clean_url(s) -> str:
    """Нормализованный адрес сайта. ValueError с понятным текстом, если адрес не годится."""
    s = str(s or "").strip()
    if not s or len(s) > 500 or any(ch.isspace() or not ch.isprintable() for ch in s):
        raise ValueError("Адрес сайта выглядит неправильно. Пример: example.com")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", s) or re.match(r"^[\w.-]+:\d+(/|$)", s):
        s = "https://" + s.lstrip("/")
    try:
        p = urlsplit(s)
        host, port = (p.hostname or "").rstrip("."), p.port
    except ValueError:
        raise ValueError("Адрес сайта выглядит неправильно. Пример: example.com")
    if p.scheme.lower() not in ("http", "https"):
        raise ValueError("Можно добавить только сайт (http или https)")
    if p.username or p.password or "@" in p.netloc:
        raise ValueError("Логин и пароль в адресе не поддерживаются")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_unspecified:
            raise ValueError("Адрес самого компьютера добавить нельзя")
        host = f"[{host}]" if ip.version == 6 else host
    except ValueError as e:
        if "самого компьютера" in str(e):
            raise
        try:
            host = host.encode("idna").decode("ascii")          # кириллические домены
        except UnicodeError:
            host = ""
        # «127.1», «0x7f.1», «2130706433» браузер тоже понимает как адрес — допускаем только обычные имена
        if not re.fullmatch(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}", host.lower()) \
                or host.lower().endswith(".localhost"):
            raise ValueError("Адрес сайта выглядит неправильно. Пример: example.com")
        host = host.lower()
    return urlunsplit((p.scheme.lower(), host + (f":{port}" if port else ""), p.path or "/", p.query, p.fragment))


def _default() -> list:
    return [{"id": t["id"], "on": True} for t in BUILTIN]


def normalize(items, strict: bool = False) -> list:
    """Приводит список к правильному виду. strict — ошибки показать (сохраняет человек), иначе плохое молча выбросить."""
    out, seen = [], set()
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        tid = str(it.get("id") or "")
        if tid in _BY_ID:
            if tid not in seen:
                out.append({"id": tid, "on": bool(it.get("on", True))})
                seen.add(tid)
            continue
        try:
            url, title = clean_url(it.get("url")), clean_title(it.get("title"))
            title = title or urlsplit(url).hostname.removeprefix("www.")[:24]
        except ValueError:
            if strict:
                raise
            continue
        if not ID_RE.fullmatch(tid) or tid in seen:
            tid = "s:" + secrets.token_hex(4)
        color = str(it.get("color") or "")
        out.append({"id": tid, "on": bool(it.get("on", True)), "title": title, "url": url,
                    "color": color.lower() if COLOR_RE.fullmatch(color) else COLORS[len(out) % len(COLORS)]})
        seen.add(tid)
    for t in _default():                                  # встроенные удалить нельзя — только скрыть
        if t["id"] not in seen:
            out.append(dict(t, on=t["on"] if not strict else False))
    if strict and len(out) > MAX_TILES:
        raise ValueError(f"Больше {MAX_TILES} плиток не поместится")
    if strict and not any(t["on"] for t in out):
        raise ValueError("Должна остаться хотя бы одна плитка")
    return out[:MAX_TILES] if not strict else out


def layout() -> list:
    saved = appconfig.read().get("couch_tiles")
    return normalize(saved) if isinstance(saved, list) else _default()


def save(items) -> list:
    out = normalize(items, strict=True)
    appconfig.update(couch_tiles=out)
    return out


def _dark(c: str) -> str:
    return "#" + "".join(f"{int(int(c[i:i + 2], 16) * .28):02x}" for i in (1, 3, 5))


def view(t: dict) -> dict:
    """Плитка для показа: название, цвета, значок."""
    b = _BY_ID.get(t["id"])
    if b:
        return dict(b, on=t["on"], own=False)
    return {"id": t["id"], "title": t["title"], "sub": urlsplit(t["url"]).hostname or "", "color": t["color"], "bg": _dark(t["color"]),
            "icon": "", "url": t["url"], "on": t["on"], "own": True}


def find_site(tid: str):
    return next((t for t in layout() if t["id"] == tid and "url" in t), None)


def visible(have: dict) -> list:
    """Что показать на экране: включённое и доступное на этом компьютере (have: id -> есть ли программа)."""
    out = [view(t) for t in layout() if t["on"] and have.get(t["id"], True)]
    return out or [view({"id": "youtube", "on": True})]     # экран без единой плитки был бы тупиком
