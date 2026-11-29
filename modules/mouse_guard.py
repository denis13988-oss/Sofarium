"""
«Мышь не сбивает геймпад в играх»: пока впереди окно запущенной игры и ты играешь на геймпаде, случайные
движения настоящей мыши (задел стол, датчик «плывёт») не доходят до игры. Иначе многие игры (Call of Duty и др.)
считают, что ты взял мышь, — переключают подсказки и выключают автодоводку геймпада.

Устроено из двух частей:
  • здесь (в сервере) — сторож: раз в 0,5 с решает «игра впереди + геймпад в руках + включено в ⚙» и пишет
    один байт в общую память «GameMasterMouseGuard»;
  • modules/mouse_guard_hook.py — отдельный крошечный процесс с перехватом мыши (WH_MOUSE_LL): читает этот байт
    и просто не пропускает движения/колёсико физической мыши. Отдельно — чтобы занятый сервер никогда
    не тормозил мышь во всей системе.
Клик или заметное движение (больше 600 px за секунду) — мышь сразу работает 20 с. Вне игр не делает ничего.
"""
import mmap
import os
import subprocess
import sys
import threading
import time

from modules.actions import windows

TAG = "GameMasterMouseGuard"
GAMEPAD_IDLE = 15.0
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class MouseGuard:
    def __init__(self):
        self.gamepad_at = 0.0
        self.enabled = True
        self._mem = mmap.mmap(-1, 1, tagname=TAG)
        self._mem[0] = 0
        self._state = 0
        self._proc = None

    def note_gamepad(self):
        """Зовёт gamepad_mouse при любом движении геймпада."""
        self.gamepad_at = time.time()

    def _spawn(self):
        if self._proc and self._proc.poll() is None:
            return
        exe = sys.executable
        if exe.lower().endswith("python.exe") and os.path.isfile(exe[:-10] + "pythonw.exe"):
            exe = exe[:-10] + "pythonw.exe"
        self._proc = subprocess.Popen([exe, os.path.join(ROOT, "modules", "mouse_guard_hook.py"), str(os.getpid())],
                                      cwd=ROOT, creationflags=0x08000000)   # CREATE_NO_WINDOW

    def _watch(self):
        from modules import now_playing
        from modules.couch_auto import load_settings
        checked = 0.0
        while True:
            try:
                now = time.time()
                if now - checked > 3:
                    checked = now
                    self.enabled = bool(load_settings().get("mouse_guard", True))
                    self._spawn()   # процесс фильтра упал — поднимаем снова
                g = now_playing.current(max_age=3.0) if self.enabled else None
                fg = windows.user32.GetForegroundWindow()
                game_front = bool(g) and bool(fg) and windows._pid(fg) in set(g.get("pids") or [])
                state = 1 if (self.enabled and game_front and now - self.gamepad_at < GAMEPAD_IDLE) else 0
                if state != self._state:
                    self._state = state
                    self._mem[0] = state
                    print(f"[MouseGuard] {'мышь не сбивает геймпад — ' + g['name'] if state else 'мышь работает как обычно'}")
            except Exception as e:
                print(f"[MouseGuard] {e}")
            time.sleep(0.5)

    def start(self):
        self._spawn()
        threading.Thread(target=self._watch, name="mouse-guard", daemon=True).start()


GUARD = MouseGuard()
