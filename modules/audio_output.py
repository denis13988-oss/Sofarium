"""
Куда идёт звук компьютера: 🎧 наушники · 📱 телефон · 🔊 колонки.

Переключает устройство вывода Windows «по умолчанию» (как в трее → Звук).
Названия устройств берутся из config.json (ищется по части названия), все три — необязательные:
  "audio_headphones": часть названия наушников            (пусто — кнопки «Наушники» нет)
  "audio_speakers":   часть названия колонок              (пусто — «Колонки» = то устройство, что сейчас выбрано в Windows)
  "audio_phone_sink": «пустой» выход на время звука на телефон (например, оптический выход, в который ничего не воткнуто)

Режим «Телефон» на любом компьютере:
  • если «пустой» выход задан и есть — Windows переключается на него (комп молчит, телефон играет);
  • если нет — текущее устройство просто приглушается (mute) на время, а потом звук возвращается.
    На редких звуковых картах приглушение глушит и то, что уходит на телефон, — это замечается само
    (уровень на устройстве есть, а в захвате ноль), приглушение снимается и больше не применяется.
"""
import ctypes
import json
import os
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
STATE_PATH = os.path.join(ROOT, "audio_mode_state.json")
DEFAULTS = {"audio_headphones": "", "audio_phone_sink": "", "audio_speakers": ""}
# «Hands-Free» — режим гарнитуры с ужасным качеством, его никогда не выбираем
BAD_WORDS = ("hands-free", "головной телефон", "steam streaming", "digital output", "цифровой выход")

# Режим «Телефон» выбран (кнопкой на телефоне или на экране). Телефону звук отдаётся только в этом состоянии.
_phone = {"selected": False, "since": 0.0, "muted_id": "", "no_mute": False}


def _cfg() -> dict:
    out = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k in DEFAULTS:
            if k in data:
                out[k] = str(data[k] or "")
    except (OSError, ValueError):
        pass
    return out


def _mute_wanted() -> bool:
    """config.json → "audio_phone_mute": false — не приглушать колонки ПК, пока звук на телефоне (по умолчанию приглушаем)."""
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f).get("audio_phone_mute", True) is not False
    except (OSError, ValueError):
        return True


def _load_state() -> dict:
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state():
    try:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump({"muted_id": _phone["muted_id"], "no_mute": _phone["no_mute"]}, f)
    except OSError:
        pass


def _co():
    ctypes.windll.ole32.CoInitialize(None)


def _render_devices():
    """Все устройства вывода: [{id, name, active}]."""
    _co()
    from pycaw.pycaw import AudioUtilities
    from pycaw.constants import AudioDeviceState, DEVICE_STATE, EDataFlow
    out = []
    # только выходы, и только подключённые/«ждущие» (выключенные BT-наушники = UNPLUGGED) — так в разы быстрее
    devs = AudioUtilities.GetAllDevices(data_flow=EDataFlow.eRender.value,
                                       device_state=DEVICE_STATE.ACTIVE.value | DEVICE_STATE.UNPLUGGED.value)
    for d in devs:
        try:
            out.append({"id": d.id, "name": d.FriendlyName or "", "active": d.state == AudioDeviceState.Active})
        except Exception:
            continue
    return out


def default_name() -> str:
    try:
        _co()
        from pycaw.pycaw import AudioUtilities
        return AudioUtilities.GetSpeakers().FriendlyName or ""
    except Exception:
        return ""


def _default_device():
    """Текущее устройство вывода как объект pycaw (с .id, .FriendlyName, .EndpointVolume) или None."""
    try:
        _co()
        from pycaw.pycaw import AudioUtilities
        return AudioUtilities.GetSpeakers()
    except Exception:
        return None


def _endpoint_volume(dev_id: str = ""):
    """IAudioEndpointVolume устройства по id (пусто — текущее по умолчанию)."""
    _co()
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    if dev_id:
        enum = AudioUtilities.GetDeviceEnumerator()
        raw = enum.GetDevice(dev_id)
    else:
        spk = AudioUtilities.GetSpeakers()
        raw = getattr(spk, "_dev", spk)
    return raw.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)


def _set_mute(dev_id: str, on: bool) -> bool:
    try:
        _endpoint_volume(dev_id).SetMute(1 if on else 0, None)
        return True
    except Exception as e:
        print(f"[Audio] Не удалось {'приглушить' if on else 'вернуть звук'}: {e}")
        return False


def output_peak() -> float:
    """Уровень звука на текущем устройстве (0..1) — по индикатору Windows; работает и когда устройство приглушено."""
    try:
        _co()
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
        spk = AudioUtilities.GetSpeakers()
        raw = getattr(spk, "_dev", spk)
        meter = raw.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None).QueryInterface(IAudioMeterInformation)
        return float(meter.GetPeakValue())
    except Exception:
        return -1.0


def _find(keyword: str, devices=None):
    """Лучшее устройство по части названия: сначала активные, без Hands-Free."""
    if not keyword:
        return None
    kw = keyword.lower()
    devices = devices if devices is not None else _render_devices()
    # «запретное» слово разрешено, если его написали в самом названии (цифровой выход = беззвучный сток для телефона)
    bad = [b for b in BAD_WORDS if b not in kw]
    matches = [d for d in devices if kw in d["name"].lower() and not any(b in d["name"].lower() for b in bad)]
    matches.sort(key=lambda d: (not d["active"], len(d["name"])))
    return matches[0] if matches else None


def _set_default(dev_id: str):
    _co()
    from pycaw.pycaw import AudioUtilities
    from pycaw.constants import ERole
    AudioUtilities.SetDefaultDevice(dev_id, roles=[ERole.eConsole, ERole.eMultimedia, ERole.eCommunications])


_snap = {"at": 0.0, "devices": None, "cur": ""}
SNAP_TTL = 10.0   # список устройств — дорогой (~120 мс процессора); диван спрашивает каждые 2 с


def invalidate():
    _snap["at"] = 0.0


def _snapshot():
    if _snap["devices"] is None or time.time() - _snap["at"] > SNAP_TTL:
        _snap.update(devices=_render_devices(), cur=default_name(), at=time.time())
    return _snap["devices"], _snap["cur"]


# ------------------------------------------------------------------ режим «Телефон»

def startup_restore():
    """При запуске сервера: если в прошлый раз колонки остались приглушёнными (сервер закрыли, пока звук шёл на телефон) —
    возвращаем звук. Иначе компьютер молчал бы без видимой причины."""
    st = _load_state()
    _phone["no_mute"] = bool(st.get("no_mute"))
    if st.get("muted_id"):
        if _set_mute(st["muted_id"], False):
            print("[Audio] Вернул звук колонкам (оставались приглушёнными с прошлого раза).")
        _phone["muted_id"] = ""
        _save_state()


def phone_selected() -> bool:
    return _phone["selected"]


def phone_off(reason: str = "") -> bool:
    """Выйти из режима «Телефон»: вернуть звук, если приглушали. True — что-то изменилось."""
    was = _phone["selected"] or bool(_phone["muted_id"])
    _phone["selected"] = False
    if _phone["muted_id"]:
        _set_mute(_phone["muted_id"], False)
        _phone["muted_id"] = ""
        _save_state()
        if reason:
            print(f"[Audio] Звук возвращён на колонки ПК ({reason}).")
    invalidate()
    return was


def phone_allowed() -> bool:
    """Можно ли сейчас отдавать звук телефону. Телефон включается только когда его выбрали сами:
    иначе после перезапуска сервера звук дублировался бы — и в колонках, и на телефоне."""
    cfg = _cfg()
    if _phone["selected"]:
        return True
    if cfg["audio_phone_sink"]:
        # свой «пустой» выход: если Windows уже стоит на нём — значит, режим «Телефон» выбран (например, до перезапуска)
        sink = _find(cfg["audio_phone_sink"])
        return bool(sink and sink["name"] == default_name())
    return False


def mute_selftest(capture_silent_for: float) -> str:
    """Вызывается раз в несколько секунд, пока звук идёт на телефон с приглушёнными колонками.
    Если на устройстве звук есть (индикатор Windows шевелится), а в захвате уже несколько секунд ноль —
    эта звуковая карта глушит и захват. Снимаем приглушение и больше им не пользуемся. Возвращает текст для подсказки."""
    if not _phone["muted_id"] or capture_silent_for < 4.0:
        return ""
    if output_peak() < 0.01:
        return ""                                   # в системе и правда тишина
    _set_mute(_phone["muted_id"], False)
    _phone["muted_id"] = ""
    _phone["no_mute"] = True
    _save_state()
    print("[Audio] Эта звуковая карта при приглушении глушит и звук для телефона — приглушение отключено.")
    return "На этом компьютере колонки нельзя приглушить программно — убавь их вручную, пока звук на телефоне."


def status(phone_streaming: bool, phone_mode_selected: bool) -> dict:
    cfg = _cfg()
    devices, cur = _snapshot()
    hp = _find(cfg["audio_headphones"], devices) if cfg["audio_headphones"] else None
    sp = _find(cfg["audio_speakers"], devices) if cfg["audio_speakers"] else None
    on_phone = phone_streaming and (phone_mode_selected or _phone["selected"])
    mode = ""
    if on_phone and (_phone["selected"] or not ((hp and hp["name"] == cur) or (sp and sp["name"] == cur))):
        mode = "phone"                              # «Телефон» горит только когда звук реально идёт на телефон
    elif hp and hp["name"] == cur:
        mode = "headphones"
    elif sp and sp["name"] == cur:
        mode = "speakers"
    elif not cfg["audio_speakers"] and not _phone["selected"] and not (cfg["audio_phone_sink"] and phone_allowed()):
        mode = "speakers"                           # колонки не настроены: «Колонки» = то, что сейчас выбрано в Windows
    sp_generic = not cfg["audio_speakers"]
    return {
        "mode": mode,
        "default": cur,
        "muted": bool(_phone["muted_id"]),
        "options": [
            {"id": "headphones", "label": "Наушники", "device": hp["name"] if hp else cfg["audio_headphones"],
             "available": bool(hp and hp["active"]), "hidden": not cfg["audio_headphones"],
             "hint": "" if hp and hp["active"] else "Не подключены"},
            {"id": "phone", "label": "Телефон", "device": "GameMaster на телефоне", "available": True,
             "streaming": phone_streaming, "hint": ""},
            {"id": "speakers", "label": "Компьютер" if sp_generic else "Колонки",
             "device": cur if sp_generic else (sp["name"] if sp else ""),
             "available": True if sp_generic else bool(sp and sp["active"]),
             "hint": "" if (sp_generic or (sp and sp["active"])) else "Не подключены"},
        ],
    }


def switch(mode: str):
    """Возвращает (ok, сообщение)."""
    invalidate()   # после переключения — сразу свежий список
    cfg = _cfg()
    if mode == "headphones":
        if not cfg["audio_headphones"]:
            return False, "Наушники не настроены."
        dev = _find(cfg["audio_headphones"])
        if not dev or not dev["active"]:
            return False, f"Наушники {cfg['audio_headphones']} не подключены — включи их, и они появятся."
        phone_off()
        _set_default(dev["id"])
        return True, f"🎧 Звук в наушники ({dev['name']})."
    if mode == "speakers":
        if not cfg["audio_speakers"]:
            phone_off()
            return True, f"🔊 Звук на компьютере ({default_name() or 'устройство Windows'})."
        dev = _find(cfg["audio_speakers"])
        if not dev or not dev["active"]:
            return False, "Колонки не подключены."
        phone_off()
        _set_default(dev["id"])
        return True, f"🔊 Звук в колонки ({dev['name']})."
    if mode == "phone":
        sink = _find(cfg["audio_phone_sink"]) if cfg["audio_phone_sink"] else None
        _phone["selected"] = True
        _phone["since"] = time.monotonic()
        if sink and sink["active"]:
            _set_default(sink["id"])
            return True, "📱 Звук на телефон."
        if not _mute_wanted():
            return True, "📱 Звук на телефон."
        if _phone["no_mute"]:
            return True, "📱 Звук на телефон. Колонки компьютера убавь вручную — программно на этой звуковой карте не выходит."
        d = _default_device()
        dev_id = getattr(d, "id", "") if d is not None else ""
        if dev_id and not _phone["muted_id"] and _set_mute(dev_id, True):
            _phone["muted_id"] = dev_id
            _save_state()
            return True, "📱 Звук на телефон, колонки компьютера приглушены."
        return True, "📱 Звук на телефон."
    return False, "Неизвестный режим."
