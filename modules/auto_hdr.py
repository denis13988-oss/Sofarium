"""
«HDR в играх» — один переключатель (⚙ дивана, кнопка HDR сверху, мини-меню поверх игры), ключ config.json "couch_auto_hdr".
  Включён: запустил игру (с витрины / из Steam / Xbox — любую, которую видит now_playing) — HDR на мониторе включается;
           вышел из игры — выключается.
  Выключен: GameMaster HDR не включает никогда, а игру, запущенную через него, стартует без HDR.

Управление HDR — Windows DisplayConfig API (как переключатель «Использовать HDR» в параметрах дисплея):
  Windows 11 24H2+: GET_ADVANCED_COLOR_INFO_2 (15) / SET_HDR_STATE (16); старее — 9 / 10.
"""
import ctypes
import json
import os
import struct
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PATH = os.path.join(ROOT, "auto_hdr_state.json")   # помнит, что HDR включили мы (на случай перезапуска сервера)

_u = ctypes.windll.user32
QDC_ONLY_ACTIVE_PATHS = 2


def _paths():
    np_, nm = ctypes.c_uint32(), ctypes.c_uint32()
    if _u.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(np_), ctypes.byref(nm)):
        return []
    pb = ctypes.create_string_buffer(72 * max(1, np_.value))
    mb = ctypes.create_string_buffer(64 * max(1, nm.value))
    if _u.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(np_), pb, ctypes.byref(nm), mb, None):
        return []
    out = []
    for i in range(np_.value):
        low, high, tid = struct.unpack_from("<IiI", pb.raw, i * 72 + 20)   # targetInfo: adapterId + id
        out.append((low, high, tid))
    return out


def _devinfo(typ, size, low, high, tid, payload=b"", set_=False):
    buf = ctypes.create_string_buffer(size)
    struct.pack_into("<IIIiI", buf, 0, typ, size, low, high, tid)
    if payload:
        ctypes.memmove(ctypes.addressof(buf) + 20, payload, len(payload))
    rc = (_u.DisplayConfigSetDeviceInfo if set_ else _u.DisplayConfigGetDeviceInfo)(buf)
    return rc, buf.raw


def displays() -> list:
    """[{name, supported, on}] для всех активных мониторов."""
    res = []
    for low, high, tid in _paths():
        rc, raw = _devinfo(2, 420, low, high, tid)
        name = raw[36:36 + 128].decode("utf-16-le", "ignore").split("\0")[0] if rc == 0 else "?"
        rc, raw = _devinfo(15, 36, low, high, tid)   # Windows 11 24H2+
        if rc == 0:
            v, _enc, _bpc, mode = struct.unpack_from("<IIII", raw, 20)
            d = {"supported": bool(v >> 4 & 1), "on": mode == 2, "new_api": True}
        else:
            rc, raw = _devinfo(9, 32, low, high, tid)
            v = struct.unpack_from("<I", raw, 20)[0] if rc == 0 else 0
            d = {"supported": bool(v & 1), "on": bool(v & 2), "new_api": False}
        d.update(name=name, _id=(low, high, tid))
        res.append(d)
    return res


def set_hdr(on: bool) -> bool:
    ok = False
    for d in displays():
        if not d["supported"] or d["on"] == on:
            continue
        low, high, tid = d["_id"]
        rc, _ = _devinfo(16 if d["new_api"] else 10, 24, low, high, tid, struct.pack("<I", 1 if on else 0), set_=True)
        print(f"[HDR] {d['name']}: HDR {'вкл' if on else 'выкл'} (rc={rc})")
        ok = ok or rc == 0
    return ok


def status() -> dict:
    ds = [d for d in displays() if d["supported"]]
    return {"supported": bool(ds), "on": any(d["on"] for d in ds)}


class AutoHdr:
    """Фоновый сторож: игра запущена → HDR вкл; игры нет → выключаем, если включали сами."""

    def __init__(self):
        self.ours = self._load()          # HDR включили мы (значит, нам и выключать)
        self.grace_until = 0.0            # игра только запускается — окна ещё нет, не выключаем
        self._lock = threading.Lock()

    @staticmethod
    def _load() -> bool:
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                return bool(json.load(f).get("ours"))
        except (OSError, ValueError):
            return False

    def _save(self):
        try:
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump({"ours": self.ours}, f)
        except OSError:
            pass

    @staticmethod
    def enabled() -> bool:
        from modules import couch_auto
        return bool(couch_auto.load_settings().get("couch_auto_hdr", False))

    def manual(self, on: bool) -> dict:
        """HDR руками (кнопка HDR на диване / в мини-меню игры / в настройках) — дальше это решение пользователя,
        авто-режим его не откатывает."""
        with self._lock:
            set_hdr(on)
            self.ours = False
            self.grace_until = 0.0
            self._save()
        return status()

    def apply_setting(self, on: bool) -> dict:
        """Переключатель «HDR в играх» (⚙ дивана, кнопка HDR, мини-меню игры) — действует сразу:
        выключили — HDR гаснет прямо сейчас; включили — загорается, если игра уже идёт (иначе при её запуске)."""
        from modules import now_playing
        with self._lock:
            if not on:
                try:
                    if status()["on"]:
                        set_hdr(False)
                except Exception as e:
                    print(f"[HDR] не удалось выключить: {e}")
                self.ours = False
                self.grace_until = 0.0
                self._save()
            elif now_playing.current(max_age=3.0):
                self.grace_until = time.time() + 20
                self._turn_on()
        return status()

    def game_starting(self):
        """Игру запускают с дивана — HDR включаем сразу, до того как игра создаст окно (многие смотрят HDR на старте).
        «HDR в играх» выключен — следим, чтобы игра стартовала без HDR, даже если его включили в Windows руками."""
        if not self.enabled():
            with self._lock:
                try:
                    if status()["on"]:
                        print("[HDR] «HDR в играх» выключен — запускаю игру без HDR")
                        set_hdr(False)
                        self.ours = False
                        self._save()
                except Exception as e:
                    print(f"[HDR] не удалось выключить: {e}")
            return
        with self._lock:
            self.grace_until = time.time() + 150
            self._turn_on()

    def _turn_on(self):
        try:
            st = status()
            if st["supported"] and not st["on"] and set_hdr(True):
                self.ours = True
                self._save()
        except Exception as e:
            print(f"[HDR] не удалось включить: {e}")

    def _turn_off(self):
        try:
            set_hdr(False)
        except Exception as e:
            print(f"[HDR] не удалось выключить: {e}")
        self.ours = False
        self._save()

    def tick(self):
        from modules import now_playing
        with self._lock:
            on = self.enabled()
            if not on and not self.ours:
                return      # авто-HDR выключен и мы ничего не включали — не перебираем процессы каждые 4 с впустую
            game = now_playing.current(max_age=3.0)
            if not on:
                if self.ours and not game and time.time() > self.grace_until:
                    self._turn_off()   # авто-режим выключили — вернём как было, но не посреди игры
                return
            if game:
                self.grace_until = time.time() + 20
                if not self.ours:
                    self._turn_on()
            elif self.ours and time.time() > self.grace_until:
                print("[HDR] игра закрыта — возвращаю обычный режим")
                self._turn_off()

    def run(self):
        while True:
            try:
                self.tick()
            except Exception as e:
                print(f"[HDR] {e}")
            time.sleep(4)

    def start(self):
        threading.Thread(target=self.run, name="auto-hdr", daemon=True).start()


AUTO = AutoHdr()
