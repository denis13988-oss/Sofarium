"""
Ярлык «GameMaster» на рабочем столе: запускает сервер (если он не работает) и открывает экран GameMaster.
Работает и без интернета, и без телефона.
"""
import ctypes
import json
import os
import subprocess
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
URL = "http://127.0.0.1:5050"


def alive() -> bool:
    try:
        urllib.request.urlopen(URL + "/api/couch/data", timeout=2).read()
        return True
    except Exception:
        return False


def scale():
    """Масштаб экрана GameMaster, который выбран в настройках (config.json → couch_scale).
    Если его там нет — None: сервер сам возьмёт значение по умолчанию."""
    try:
        with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
            v = json.load(f).get("couch_scale")
        return int(v) if v else None
    except Exception:
        return None


def main():
    if not alive():
        subprocess.Popen(["wscript.exe", os.path.join(ROOT, "start_silent.vbs")], cwd=ROOT)
        for _ in range(80):          # до 40 с: при первом запуске после включения компьютер ещё занят
            time.sleep(0.5)
            if alive():
                break
        else:
            lang = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
            msg = {0x19: "GameMaster не запустился. Попробуй ещё раз через минуту.", 0x22: "GameMaster не запустився. Спробуй ще раз за хвилину."}.get(
                lang, "GameMaster did not start. Try again in a minute.")
            ctypes.windll.user32.MessageBoxW(0, msg,
                                             "GameMaster", 0x30)
            return
    s = scale()
    req = urllib.request.Request(URL + "/api/couch/screen/open", data=json.dumps({"scale": s} if s else {}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=40).read()
    except Exception:
        pass


main()
