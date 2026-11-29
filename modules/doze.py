"""
«Умный сон» — кнопка «Погасить» на диване и в приложении.

Компьютер не засыпает по-настоящему (иначе геймпад его не разбудит), но тратит минимум:
  • гаснет монитор;
  • Windows переключается на схему питания «Экономия энергии» (процессор на минимуме);
  • останавливается трансляция звука на телефон и видео в диванном браузере;
  • диванный экран замирает (без анимаций), геймпад опрашивается редко — только чтобы поймать Home.
Разбудить: кнопка Home на геймпаде (или любая кнопка), мышь, клавиатура, телефон.
Если за N минут никто не разбудил — компьютер уходит в настоящий сон (по умолчанию 6 часов).
Всё, что поменяли, при пробуждении возвращается как было.
"""
import re
import subprocess
import threading
import time

POWER_SAVER = "a1841308-3541-4fab-bc81-f71556f20b4a"
_NO_WINDOW = subprocess.CREATE_NO_WINDOW


def _active_scheme() -> str:
    try:
        r = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=10,
                           creationflags=_NO_WINDOW, encoding="cp866", errors="ignore")
        m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", r.stdout, re.I)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _set_scheme(guid: str) -> bool:
    try:
        r = subprocess.run(["powercfg", "/setactive", guid], capture_output=True, text=True, timeout=10,
                           creationflags=_NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


import json
import os

# Что поменяли на время «умного сна» — на диске, чтобы вернуть даже после падения/перезапуска GameMaster
STATE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "doze_state.json")


def _save_state(prev_scheme: str):
    try:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump({"prev_scheme": prev_scheme}, f)
    except OSError:
        pass


def _clear_state():
    try:
        os.remove(STATE_PATH)
    except OSError:
        pass


class Doze:
    def __init__(self, server, gamepad_doze_event):
        """server — WebRemoteServer (звук, рассылки), gamepad_doze_event — флаг «опрашивать геймпад редко»."""
        self.server = server
        self.gp_event = gamepad_doze_event
        self.active = False
        self.started = 0.0
        self.prev_scheme = ""
        self.was_phone = False
        self._lock = threading.Lock()
        # GameMaster упал/перезапустился во время «умного сна» — возвращаем схему питания
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                prev = json.load(f).get("prev_scheme", "")
            if prev and _active_scheme().lower() != prev.lower():
                _set_scheme(prev)
                print(f"[Doze] Вернул схему питания после прошлого «умного сна»: {prev}")
        except (OSError, ValueError):
            pass
        _clear_state()

    # ------------------------------------------------------------------
    def status(self) -> dict:
        return {"active": self.active, "since": self.started}

    def enter(self) -> str:
        from modules import couch_auto
        with self._lock:
            if self.active:
                couch_auto.display_off()
                return "Экран уже погашен."
            self.active = True
            self.started = time.time()
        # 1) схема питания «Экономия энергии» (запоминаем текущую, чтобы вернуть)
        self.prev_scheme = _active_scheme()
        if not self.prev_scheme:
            saver = False   # не знаем, какая была схема — не трогаем, чтобы не застрять в «экономии»
        elif self.prev_scheme.lower() != POWER_SAVER:
            _save_state(self.prev_scheme)
            saver = _set_scheme(POWER_SAVER)
        else:
            saver = True
        # 2) звук на телефон — стоп (вернём при пробуждении)
        audio = self.server.audio
        self.was_phone = bool(audio and audio.status().get("clients", 0) > 0)
        if audio:
            audio.set_enabled(False)
        self.server.call_soon({"phones": {"type": "cmd", "cmd": "audio_stop"},
                               "couch": {"type": "doze", "on": True}})
        self.server.pause_couch_videos()
        # 3) геймпад — редкий опрос; 4) монитор — выключить
        self.gp_event.set()
        couch_auto.display_off()
        mins = couch_auto.load_settings().get("doze_sleep_minutes", 360)
        print(f"[Doze] Умный сон: экран погашен, экономия энергии {'вкл' if saver else 'НЕ включилась'}, "
              f"настоящий сон через {mins} мин" if mins else "[Doze] Умный сон: экран погашен (без авто-сна)")
        threading.Thread(target=self._watch, daemon=True, name="doze-watch").start()
        return "Экран погашен, включён режим экономии. Разбудить — Home на геймпаде."

    def exit(self, reason: str = "", wake_screen: bool = True):
        from modules import couch_auto
        with self._lock:
            if not self.active:
                return
            self.active = False
        if self.prev_scheme:
            _set_scheme(self.prev_scheme)
        _clear_state()
        audio = self.server.audio
        if audio:
            audio.set_enabled(True)
        msgs = {"couch": {"type": "doze", "on": False}}
        if self.was_phone:
            msgs["phones"] = {"type": "cmd", "cmd": "audio_start"}   # звук на телефон — как было
        self.server.call_soon(msgs)
        self.gp_event.clear()
        if wake_screen:
            couch_auto.wake_display()
        print(f"[Doze] Проснулись ({reason or 'вручную'}) — всё вернул как было")

    # ------------------------------------------------------------------
    def _watch(self):
        from modules import couch_auto
        time.sleep(6)   # чтобы отпускание кнопки/клика не считалось «проснулся»
        while self.active:
            # мышь/клавиатура (или пульт с телефона) — просыпаемся
            if couch_auto.idle_seconds() < 3:
                self.exit("мышь/клавиатура")
                return
            mins = couch_auto.load_settings().get("doze_sleep_minutes", 360) or 0
            if mins and time.time() - self.started > mins * 60:
                print(f"[Doze] {mins} мин никто не разбудил — ухожу в настоящий сон")
                self.exit("переход в настоящий сон", wake_screen=False)
                time.sleep(1)
                import ctypes
                ctypes.WinDLL("powrprof").SetSuspendState(False, False, False)
                return
            time.sleep(2)
