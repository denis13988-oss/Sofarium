"""Автообновление установленной программы через GitHub Releases.

В каждом релизе лежат: update.json (версия, файлы, sha256), update.json.sig (подпись), update.zip (программа без Python)
и update-full.zip (вместе с Python — нужен, только если поменялся runtime).
Пакет принимается, только если update.json подписан ключом автора (открытая половина — в release.json внутри сборки):
даже взломанный GitHub или подменённый файл не сможет поставить на компьютер чужой код.
Ставится, когда компьютером не пользуются через Sofarium (нет игры, экрана, телефона). Применяет updater.ps1:
если новая версия не запустилась — возвращает старую.

В папке разработки (нет release.json или runtime) обновление выключено: исходники не трогаем никогда.
"""
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile

from modules import appconfig

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELEASE_PATH = os.path.join(ROOT, "release.json")
WORK = os.path.join(ROOT, "_update")
STAGE = os.path.join(WORK, "stage")
RESULT_PATH = os.path.join(ROOT, "update_result.json")   # пишет updater.ps1
CHECK_EVERY = 6 * 3600
MAX_MB = 400
REPO_RE = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
VER_RE = re.compile(r"\d{1,4}(\.\d{1,4}){1,3}")
# DigestInfo для SHA-256 (PKCS#1 v1.5)
_DI = bytes.fromhex("3031300d060960864801650304020105000420")


def release() -> dict:
    try:
        with open(RELEASE_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def ver(v) -> tuple:
    t = tuple(int(x) for x in str(v).split("."))
    return t + (0,) * (4 - len(t))


def encode_digest(data: bytes, size: int) -> bytes:
    t = _DI + hashlib.sha256(data).digest()
    return b"\x00\x01" + b"\xff" * (size - len(t) - 3) + b"\x00" + t


def verify(data: bytes, sig: bytes, n_hex: str, e: int = 65537) -> bool:
    n = int(n_hex, 16)
    size = (n.bit_length() + 7) // 8
    if n.bit_length() < 2048 or len(sig) != size:
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    return hmac.compare_digest(pow(s, e, n).to_bytes(size, "big"), encode_digest(data, size))


def _get(url: str, limit: int) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "GameMaster"}), timeout=20) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("файл больше ожидаемого")
    return data


def safe_unzip(path: str, dest: str):
    """Распаковка с проверкой путей: ничего не попадёт мимо папки."""
    root = os.path.realpath(dest) + os.sep
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_MB * 2 ** 20:
            raise ValueError("архив слишком большой")
        for i in z.infolist():
            name = i.filename.replace("\\", "/")
            if ":" in name or name.startswith("/") or not (os.path.realpath(os.path.join(dest, name)) + os.sep).startswith(root):
                raise ValueError(f"недопустимый путь в архиве: {i.filename}")
        z.extractall(dest)


class Updater:
    def __init__(self, busy=lambda: ""):
        self.busy = busy                  # () -> почему сейчас нельзя обновляться ("" — можно)
        self.rel = release()
        self.current = str(self.rel.get("version") or "")
        self.repo = str(self.rel.get("repo") or "")
        self.available = None             # подписанный манифест новой версии
        self.ready = False                # скачано, проверено и распаковано в STAGE
        self.state, self.error = "idle", ""
        self.checked_at = 0.0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._now = False

    def base(self) -> str:
        return f"https://github.com/{self.repo}/releases/latest/download/"

    def enabled(self) -> bool:
        return bool(REPO_RE.fullmatch(self.repo) and VER_RE.fullmatch(self.current) and self.rel.get("key")
                    and os.path.exists(os.path.join(ROOT, "runtime", "python.exe"))
                    and os.path.exists(os.path.join(ROOT, "updater.ps1")))

    @staticmethod
    def auto() -> bool:
        return bool(appconfig.read().get("auto_update", True))

    def status(self) -> dict:
        return {"enabled": self.enabled(), "auto": self.auto(), "current": self.current, "state": self.state,
                "available": (self.available or {}).get("version", ""), "notes": (self.available or {}).get("notes", ""),
                "ready": self.ready, "error": self.error, "checked_at": self.checked_at}

    # ---------------------------------------------------------------- шаги

    @staticmethod
    def _failed_version() -> str:
        try:
            with open(RESULT_PATH, encoding="utf-8-sig") as f:
                d = json.load(f)
            return "" if d.get("ok") else str(d.get("version") or "")
        except (OSError, ValueError):
            return ""

    def check(self, manual: bool = False) -> bool:
        raw = _get(self.base() + "update.json", 64 * 1024)
        sig = bytes.fromhex(_get(self.base() + "update.json.sig", 4096).decode("ascii").strip())
        self.checked_at = time.time()
        if not verify(raw, sig, self.rel["key"]):
            raise ValueError("подпись обновления не сходится — не ставлю")
        m = json.loads(raw)
        if m.get("app") != "GameMaster" or not VER_RE.fullmatch(str(m.get("version", ""))):
            raise ValueError("непонятный файл обновления")
        newer = ver(m["version"]) > ver(self.current)
        if newer and not manual and m["version"] == self._failed_version():
            newer = False                 # эта версия здесь уже не завелась — сами её больше не ставим
        if not newer:
            self.available, self.ready = None, False
            return False
        if not self.available or self.available["version"] != m["version"]:
            self.ready = False
            print(f"[Update] Есть новая версия {m['version']} (стоит {self.current})")
        self.available = m
        return True

    def download(self):
        m = self.available
        part = m["files"]["app" if m.get("runtime") == self.rel.get("runtime") else "full"]
        name, size = str(part["name"]), int(part["size"])
        if not re.fullmatch(r"[\w.-]+\.zip", name) or not 0 < size <= MAX_MB * 2 ** 20:
            raise ValueError("непонятный файл обновления")
        shutil.rmtree(WORK, ignore_errors=True)
        os.makedirs(STAGE)
        path, h, got = os.path.join(WORK, "pkg.zip"), hashlib.sha256(), 0
        # файл берём из релиза именно этой версии: «latest» мог смениться, пока качаем
        url = f"https://github.com/{self.repo}/releases/download/v{m['version']}/{name}"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "GameMaster"}), timeout=60) as r, open(path, "wb") as f:
            while True:
                b = r.read(1 << 18)
                if not b:
                    break
                got += len(b)
                if got > size:
                    raise ValueError("файл больше, чем обещано")
                h.update(b)
                f.write(b)
        if got != size or not hmac.compare_digest(h.hexdigest(), str(part["sha256"])):
            raise ValueError("файл обновления повреждён")
        safe_unzip(path, STAGE)
        os.remove(path)
        with open(os.path.join(STAGE, "release.json"), encoding="utf-8") as f:
            if json.load(f).get("version") != m["version"]:
                raise ValueError("в пакете другая версия")
        if not os.path.exists(os.path.join(STAGE, "main.py")):
            raise ValueError("пакет неполный")
        self.ready = True

    def apply(self):
        ver_new = self.available["version"]
        print(f"[Update] Ставлю {ver_new}: сервер перезапустится сам")
        self.state = "installing"
        # скрипт запускаем из копии: свою папку он перезаписывает
        tmp = os.path.join(os.environ.get("TEMP", WORK), "gamemaster_updater.ps1")
        shutil.copy2(os.path.join(ROOT, "updater.ps1"), tmp)
        ps = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        # CREATE_NO_WINDOW | BREAKAWAY не нужен: процесс переживает сервер сам
        subprocess.Popen([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", tmp, "-Root", ROOT, "-Version", ver_new],
                         creationflags=0x08000000, close_fds=True, cwd=os.environ.get("TEMP", WORK))

    # ---------------------------------------------------------------- фон

    def step(self, manual: bool = False):
        with self._lock:
            self.error = ""
            try:
                self.state = "checking"
                if not self.check(manual):
                    self.state = "latest"
                    return
                if not self.ready:
                    self.state = "downloading"
                    self.download()
                self.state = "ready"
            except Exception as e:
                self.state, self.error = "error", str(e)
                if manual or "подпись" in str(e) or "поврежд" in str(e):
                    print(f"[Update] {e}")

    def request(self):
        """Кнопка «Проверить / обновить»: проверить сейчас и поставить, не дожидаясь простоя."""
        self._now = True
        self._wake.set()

    def run(self):
        self._wake.wait(90)
        next_check = 0.0
        while True:
            now, self._now = self._now, False
            self._wake.clear()
            try:
                if now or (self.auto() and time.time() >= next_check):
                    self.step(manual=now)
                    next_check = time.time() + (CHECK_EVERY if self.state != "error" else 1800)
                if self.ready and self.available and (now or (self.auto() and not self.busy())):
                    self.apply()
                    time.sleep(600)       # обычно не доживаем: updater.ps1 останавливает сервер
                    self.state, self.ready = "error", False
                    self.error = "установка не началась"
            except Exception as e:
                print(f"[Update] {e}")
            self._wake.wait(60)

    def start(self):
        if not self.enabled():
            return
        print(f"[Update] Автообновление {'включено' if self.auto() else 'выключено'}: версия {self.current}, {self.repo}")
        # папку _update здесь не чистим: сразу после обновления в ней копия прежней версии, и updater.ps1 ещё может
        # на неё откатиться. Убирает её сам updater.ps1, а остатки — следующая загрузка.
        threading.Thread(target=self.run, daemon=True, name="updater").start()
