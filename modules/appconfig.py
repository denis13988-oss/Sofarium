"""config.json: единое место чтения и записи.

Раньше файл в трёх местах читали, меняли и писали заново без блокировки: если две записи совпадали по времени
(телефон впервые ввёл PIN, а диван в этот момент сохранял настройку), одна читала полупустой файл и затирала всё —
пропадал PIN и настройки. Теперь запись идёт под замком и через временный файл с заменой.
"""
import json
import os
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
_lock = threading.RLock()


def read() -> dict:
    with _lock:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}


def update(changes=None, **kw) -> dict:
    """Дописывает ключи в config.json (остальные не трогает). Возвращает итоговый словарь."""
    changes = dict(changes or {}, **kw)
    with _lock:
        data = read()
        data.update(changes)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
        return data


def windows_user_name() -> str:
    """Имя пользователя Windows «по-человечески» (как на экране входа), иначе логин."""
    try:
        import ctypes
        n = ctypes.c_ulong(0)
        ctypes.windll.secur32.GetUserNameExW(3, None, ctypes.byref(n))        # NameDisplay
        buf = ctypes.create_unicode_buffer(n.value + 1)
        if ctypes.windll.secur32.GetUserNameExW(3, buf, ctypes.byref(n)) and buf.value.strip():
            return buf.value.strip().split()[0]                               # «Иван Петров» → «Иван»
    except Exception:
        pass
    return os.environ.get("USERNAME", "") or "Игрок"
