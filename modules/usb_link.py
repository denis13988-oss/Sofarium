"""
Подключение телефона по USB-кабелю (звук и пульт без Wi-Fi).

Как работает: через ADB делаем «обратный туннель» (adb reverse):
на телефоне адрес 127.0.0.1:5050 / :5051 ведёт по кабелю прямо в GameMaster на ПК.
Приложение на телефоне само замечает туннель и переключает звук на кабель.

На телефоне один раз нужно включить «Отладку по USB»
(Настройки → О телефоне → 7 раз нажать «Номер сборки» → Для разработчиков → Отладка по USB)
и при первом подключении разрешить отладку с этого компьютера.
"""
import os
import shutil
import subprocess
import threading
import time

# порт на телефоне -> порт на ПК. Пульт идёт на отдельный порт 5053: запросы с него никогда не считаются «своими»
PORTS = ((5050, 5053), (5051, 5051))
_NO_WINDOW = subprocess.CREATE_NO_WINDOW


def find_adb() -> str:
    candidates = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "platform-tools", "adb.exe"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "platform-tools", "adb.exe"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "adb.exe"),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return shutil.which("adb") or ""


class UsbLink:
    def __init__(self, interval: float = 3.0):
        self.adb = find_adb()
        self.interval = interval
        self.devices = {}      # serial -> {"state", "model", "tunnel"}
        self.lock = threading.Lock()
        self._announced = {}   # serial -> последнее объявленное состояние

    @property
    def available(self) -> bool:
        return bool(self.adb)

    def start(self):
        if not self.adb:
            print("[USB] adb не найден — подключение телефона по кабелю недоступно.")
            return
        print(f"[USB] Слежу за телефоном по USB (adb: {self.adb})")
        threading.Thread(target=self._loop, daemon=True, name="usb-link").start()

    def status(self) -> dict:
        with self.lock:
            devs = [{"serial": s, **d} for s, d in self.devices.items()]
        return {"available": self.available, "devices": devs,
                "connected": any(d["tunnel"] for d in devs)}

    # ------------------------------------------------------------------

    def _run(self, *args, timeout=8):
        r = subprocess.run([self.adb, *args], capture_output=True, text=True, timeout=timeout,
                           creationflags=_NO_WINDOW, encoding="utf-8", errors="ignore")
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def _list_devices(self):
        code, out = self._run("devices", "-l")
        found = {}
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 2 or parts[0].startswith("*"):
                continue
            serial, state = parts[0], parts[1]
            model = next((p.split(":", 1)[1] for p in parts[2:] if p.startswith("model:")), "")
            found[serial] = {"state": state, "model": model.replace("_", " ")}
        return found

    def _tunnel_ok(self, serial) -> bool:
        code, out = self._run("-s", serial, "reverse", "--list")
        return code == 0 and all(f"tcp:{a} tcp:{b}" in out for a, b in PORTS)

    def _make_tunnel(self, serial) -> bool:
        ok = True
        for p, pc in PORTS:
            code, out = self._run("-s", serial, "reverse", f"tcp:{p}", f"tcp:{pc}")
            if code != 0:
                ok = False
                print(f"[USB] Не удалось пробросить порт {p}: {out.strip()}")
        return ok

    def _loop(self):
        fails = 0
        while True:
            # adb не отвечает (завис его фоновый сервер) — не запускаем его каждые 3 с и не засыпаем лог:
            # пауза растёт до минуты, а в лог пишем первую ошибку и потом каждую двадцатую
            if fails:
                time.sleep(min(60, 5 * fails))
            try:
                found = self._list_devices()
                fails = 0
                result = {}
                for serial, info in found.items():
                    tunnel = False
                    prev = self._announced.get(serial)
                    if info["state"] == "device":
                        tunnel = self._tunnel_ok(serial) or self._make_tunnel(serial)
                        if tunnel and prev != "tunnel":
                            print(f"[USB] Телефон {info['model'] or serial} подключён по кабелю — звук и пульт идут через USB.")
                            self._announced[serial] = "tunnel"
                    elif info["state"] == "unauthorized" and prev != "unauthorized":
                        print("[USB] Телефон подключён, но отладка не разрешена — подтвердите запрос на экране телефона.")
                        self._announced[serial] = "unauthorized"
                    result[serial] = {**info, "tunnel": tunnel}
                for serial in list(self._announced):
                    if serial not in found:
                        del self._announced[serial]
                        print(f"[USB] Телефон {serial} отключён от кабеля.")
                with self.lock:
                    self.devices = result
            except Exception as e:
                fails += 1
                if fails == 1 or fails % 20 == 0:
                    print(f"[USB] adb не отвечает ({'таймаут' if 'timed out' in str(e) else e}) — кабель пока недоступен, проверяю реже.")
            time.sleep(self.interval)
