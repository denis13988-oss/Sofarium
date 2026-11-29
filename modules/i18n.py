"""Язык программы: настройка «lang» в config.json (ru / en / uk), иначе язык Windows. Словарь — web/i18n.js (общий с экраном и телефоном)."""
import ctypes
import functools
import json
import os
import re

from modules import appconfig

LANGS = ("ru", "en", "uk")
PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "i18n.js")


def system_lang() -> str:
    """Язык интерфейса Windows: украинский, русский (и белорусский) — свои, все остальные — английский."""
    try:
        primary = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
    except Exception:
        return "en"
    return {0x22: "uk", 0x19: "ru", 0x23: "ru"}.get(primary, "en")


def setting() -> str:
    v = appconfig.read().get("lang")
    return v if v in LANGS else "auto"


def lang() -> str:
    v = setting()
    return system_lang() if v == "auto" else v


@functools.lru_cache(maxsize=1)
def _dict() -> dict:
    try:
        with open(PATH, encoding="utf-8") as f:
            first = f.readline()
        return json.loads(first[first.index("{"):first.rindex("}") + 1])
    except (OSError, ValueError):
        return {}


def tr(s: str, to: str = "") -> str:
    """Перевод готовой строки; неизвестная остаётся русской."""
    to = to or lang()
    if to == "ru":
        return s
    v = _dict().get(re.sub(r"\s+", " ", s).strip())
    return v[1 if to == "uk" else 0] if v else s


def tr_js(src: str, to: str = "") -> str:
    """Перевод строк внутри JS, который встраивается в чужие сайты (там нашего переводчика нет)."""
    to = to or lang()
    if to == "ru":
        return src
    i = 1 if to == "uk" else 0

    def one(m):
        v = _dict().get(re.sub(r"\s+", " ", m.group(2)).strip())
        if not v:
            return m.group(0)
        lead = re.match(r"\s*", m.group(2)).group(0)
        tail = re.search(r"\s*$", m.group(2)).group(0)
        return m.group(1) + lead + v[i].replace("\\", "\\\\").replace("'", "\\'").replace('"', '\\"') + tail + m.group(1)
    return re.sub(r"""(['"])((?:(?!\1)[^\\\n])*[А-Яа-яЁё](?:(?!\1)[^\\\n])*)\1""", one, src)


def locale(to: str = "") -> str:
    return {"ru": "ru-RU", "en": "en-US", "uk": "uk-UA"}[to or lang()]
