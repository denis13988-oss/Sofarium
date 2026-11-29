"""Сборка GameMaster для других людей.

    python tools\\build_release.py              — папка dist\\GameMaster + GameMaster-<версия>-Setup.exe + zip
    python tools\\build_release.py --no-setup   — только папка (для проверки)

В сборку попадает только то, что в белом списке ниже. Личное (config.json с PIN, логи, свои аватарки и обои, backups,
tools для своих игр, модели распознавания речи) остаётся на этом ПК.
Python внутри сборки — копия установленного здесь (без документации, tkinter и тестов) + только нужные серверу пакеты.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
APP = os.path.join(DIST, "GameMaster")
PY_HOME = sys.base_prefix                                   # откуда брать сам Python
SITE = os.path.join(ROOT, ".venv", "Lib", "site-packages")
INSTALLER = os.path.join(ROOT, "tools", "installer")
APK_BUILD = os.path.join(ROOT, "GameMasterAndroid", "app", "build", "outputs", "apk", "release", "app-release.apk")

# --- программа --------------------------------------------------------------------------------------------------------
APP_FILES = ["main.py", "GameMaster.pyw", "start_silent.vbs", "GameMaster.ico", "gamemaster.png"]
APP_DIRS = ["modules", "web", "scripts"]
EXTRA_FILES = [   # (откуда, куда) — отдельные файлы из папок, которые целиком не берём
    (r"GameMasterAndroid\app\src\main\assets\index.html", r"GameMasterAndroid\app\src\main\assets\index.html"),   # страница пульта
    (r"GameMasterAndroid\app\src\main\assets\jarvis.png", r"GameMasterAndroid\app\src\main\assets\jarvis.png"),
    (r"tools\setup_fps.cmd", r"tools\setup_fps.cmd"), (r"tools\setup_fps.ps1", r"tools\setup_fps.ps1"),
    (r"tools\setup_xbox_limit.cmd", r"tools\setup_xbox_limit.cmd"), (r"tools\setup_xbox_limit.ps1", r"tools\setup_xbox_limit.ps1"),
]
SKIP_NAMES = {"__pycache__", "tts_cache", "__folder_managed_by_vortex", "_src", "_preview.jpg", "desktop.ini"}
SKIP_EXT = {".pyc", ".pyo", ".log", ".bak", ".gmbak", ".tmp"}
SKIP_REL = [                                  # относительно корня проекта, регистр не важен
    r"^web\\avatars\\.",                      # загруженные аватарки (твоё фото)
    r"^web\\wallpapers\\my_",                 # свои обои
    r"^web\\wallpapers\\thumbs\\my_",
    r"^web\\preview_.*\.png$",                # макеты
    r"^modules\\(listener|stt|tts|sounds)\.py$",   # старый голосовой ассистент: в сервер не подключён
]

# --- Python: что НЕ берём из установленного ---------------------------------------------------------------------------
PY_SKIP_TOP = {"Doc", "tcl", "Tools", "include", "libs", "Scripts", "NEWS.txt"}
PY_SKIP_LIB = {"site-packages", "test", "idlelib", "tkinter", "ensurepip", "turtledemo", "lib2to3", "pydoc_data", "venv",
               "__pycache__", "turtle.py"}
PY_SKIP_DLLS = {"_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "_testcapi.pyd", "_testbuffer.pyd", "_testinternalcapi.pyd",
                "_testmultiphase.pyd", "_testimportmultiple.pyd", "_testconsole.pyd", "_testclinic.pyd"}

# --- пакеты pip, которые реально нужны серверу (папки / файлы в site-packages) ------------------------------------------
PACKAGES = [
    "aiohttp", "aiohappyeyeballs", "aiosignal", "attr", "attrs", "frozenlist", "multidict", "propcache", "yarl", "idna",
    "typing_extensions.py",
    "psutil", "comtypes", "pycaw", "websocket", "PIL", "pyaudiowpatch", "_portaudiowpatch",
    "numpy",                                  # обработка звука для телефона (понижение частоты, сведение 5.1/7.1 в стерео)
    "winrt",                                  # распознавание текста на экране (команда «нажми на …»); небольшой
]


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def size_mb(path):
    n = 0
    for d, _, fs in os.walk(path):
        for f in fs:
            n += os.path.getsize(os.path.join(d, f))
    return n / 2 ** 20


def version():
    src = open(os.path.join(ROOT, "modules", "web_remote.py"), encoding="utf-8").read()
    m = re.search(r'^VERSION\s*=\s*["\']([^"\']+)["\']', src, re.M)
    return m.group(1) if m else "0.0"


def copy_tree(src, dst, skip=lambda rel, name, is_dir: False, base=None):
    base = base or src
    os.makedirs(dst, exist_ok=True)
    for name in os.listdir(src):
        s, d = os.path.join(src, name), os.path.join(dst, name)
        is_dir = os.path.isdir(s)
        if name in SKIP_NAMES or os.path.splitext(name)[1].lower() in SKIP_EXT or skip(os.path.relpath(s, base), name, is_dir):
            continue
        if is_dir:
            copy_tree(s, d, skip, base)
        else:
            shutil.copy2(s, d)


def build_runtime():
    dst = os.path.join(APP, "runtime")
    log(f"Python {sys.version.split()[0]} из {PY_HOME}")
    for name in os.listdir(PY_HOME):
        if name in PY_SKIP_TOP:
            continue
        s = os.path.join(PY_HOME, name)
        if name == "Lib":
            copy_tree(s, os.path.join(dst, "Lib"), lambda rel, n, isd: n in PY_SKIP_LIB)
        elif name == "DLLs":
            copy_tree(s, os.path.join(dst, "DLLs"), lambda rel, n, isd: n in PY_SKIP_DLLS)
        elif os.path.isfile(s):
            os.makedirs(dst, exist_ok=True)
            shutil.copy2(s, os.path.join(dst, name))
    sp = os.path.join(dst, "Lib", "site-packages")
    os.makedirs(sp, exist_ok=True)
    names = os.listdir(SITE)
    missing = []
    for p in PACKAGES:
        base = p[:-3] if p.endswith(".py") else p
        cands = [n for n in names if n.lower() == p.lower()
                 or re.fullmatch(re.escape(base) + r"(\.cp\d+-win_amd64)?\.pyd", n, re.I)
                 or re.fullmatch(r"_?" + re.escape(base) + r"[\w.]*\.(pyd|dll)", n, re.I)
                 or re.fullmatch(re.escape(base).replace("_", "[-_]") + r"\.libs", n, re.I)]
        if not cands:
            missing.append(p)
        for n in cands:
            s = os.path.join(SITE, n)
            if os.path.isdir(s):
                copy_tree(s, os.path.join(sp, n), lambda rel, nm, isd: isd and nm in ("tests", "test", "testing"))
            else:
                shutil.copy2(s, os.path.join(sp, n))
    if missing:
        raise SystemExit("не найдены пакеты в .venv: " + ", ".join(missing))
    log(f"  runtime: {size_mb(dst):.0f} МБ, пакеты: {size_mb(sp):.0f} МБ")


def build_app():
    for f in APP_FILES:
        shutil.copy2(os.path.join(ROOT, f), os.path.join(APP, f))
    pats = [re.compile(p, re.I) for p in SKIP_REL]
    for d in APP_DIRS:
        copy_tree(os.path.join(ROOT, d), os.path.join(APP, d),
                  lambda rel, name, is_dir, d=d: any(p.search(d + "\\" + rel) for p in pats))
    for src, dst in EXTRA_FILES:
        os.makedirs(os.path.dirname(os.path.join(APP, dst)), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, src), os.path.join(APP, dst))
    for d in ("web\\avatars", "web\\wallpapers\\thumbs"):
        os.makedirs(os.path.join(APP, d), exist_ok=True)
    # приложение для телефона: самая свежая сборка
    apk = max([p for p in (APK_BUILD, os.path.join(ROOT, "gamemaster.apk")) if os.path.exists(p)], key=os.path.getmtime)
    shutil.copy2(apk, os.path.join(APP, "gamemaster.apk"))
    log(f"  APK: {os.path.relpath(apk, ROOT)} ({os.path.getsize(apk) / 2 ** 20:.1f} МБ)")
    # файлы установщика (PowerShell 5 читает .ps1 без BOM как ANSI — пишем с BOM, иначе русский текст превратится в кашу)
    ver = version()
    for n in ("uninstall.ps1", "updater.ps1"):
        txt = open(os.path.join(INSTALLER, n), encoding="utf-8").read().replace("@VERSION@", ver)
        open(os.path.join(APP, n), "w", encoding="utf-8-sig", newline="\r\n").write(txt)
    readme = os.path.join(INSTALLER, "README.txt")
    if os.path.exists(readme):
        txt = open(readme, encoding="utf-8").read().replace("@VERSION@", ver)
        open(os.path.join(APP, "README.txt"), "w", encoding="utf-8-sig", newline="\r\n").write(txt)
    log(f"  программа без Python: {size_mb(APP) - size_mb(os.path.join(APP, 'runtime')):.0f} МБ")


def private_words():
    """Что не должно попасть в сборку: имя пользователя Windows и строки из release_key/private_words.txt."""
    words = [os.environ.get("USERNAME", "")]
    try:
        words += open(os.path.join(ROOT, "release_key", "private_words.txt"), encoding="utf-8").read().split()
    except OSError:
        pass
    return [w for w in words if len(w) >= 4]


def check_clean():
    """Страховка: в сборке не должно остаться личного."""
    bad = []
    for d, _, fs in os.walk(APP):
        for f in fs:
            rel = os.path.relpath(os.path.join(d, f), APP).lower()
            if rel in ("config.json", "gamemaster.log", "couch_state.json") or rel.startswith(("backups\\", "logs\\", ".claude\\", "release_key\\")) or "private" in rel and rel.endswith(".json") \
                    or re.search(r"\\(custom|my)_\d+\.(png|jpg)$", rel):
                bad.append(rel)
            elif rel.endswith((".py", ".pyw", ".vbs", ".ps1", ".cmd", ".html", ".js", ".txt", ".json")) and "runtime\\" not in rel:
                try:
                    txt = open(os.path.join(d, f), encoding="utf-8", errors="ignore").read()
                except Exception:
                    continue
                for needle in private_words():
                    if needle in txt:
                        bad.append(f"{rel}: «{needle}»")
    if bad:
        log("  ВНИМАНИЕ, личное в сборке:\n    " + "\n    ".join(bad[:30]))
    else:
        log("  проверка на личные данные: чисто")
    return not bad


# --- автообновление: подпись и пакеты для GitHub Releases ---------------------------------------------------------------
KEY_PATH = os.path.join(ROOT, "release_key", "private.json")   # СЕКРЕТ: никому не отдавать и не терять (иначе обновления не подписать)
REPO_PATH = os.path.join(ROOT, "release_key", "repo.txt")      # «владелец/репозиторий» на GitHub
# картинки в открытый релиз не кладём: они ставятся установщиком и при обновлении остаются на месте
UPDATE_SKIP = re.compile(r"^(web\\(chars|wallpapers|avatars|backgrounds|assets\\steam_splash\.webp)|_update)(\\|$)", re.I)


def load_key():
    """Ключ RSA-3072 создаёт .NET; хранится только на этом компьютере."""
    if not os.path.exists(KEY_PATH):
        os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
        ps = ("$r=New-Object Security.Cryptography.RSACryptoServiceProvider 3072;$r.PersistKeyInCsp=$false;"
              "$p=$r.ExportParameters($true);function ConvertTo-HexStr($b){-join($b|%{$_.ToString('x2')})};"
              "'{0} {1} {2}' -f (ConvertTo-HexStr $p.Modulus),(ConvertTo-HexStr $p.D),(ConvertTo-HexStr $p.Exponent)")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=120).stdout.split()
        if len(out) != 3 or len(out[0]) < 700:
            raise SystemExit("не удалось создать ключ подписи")
        with open(KEY_PATH, "x", encoding="ascii") as f:
            json.dump({"n": out[0], "d": out[1], "e": int(out[2], 16)}, f)
        log("создан ключ подписи обновлений: release_key\\private.json")
    return json.load(open(KEY_PATH, encoding="ascii"))


def sign(data, key):
    sys.path.insert(0, ROOT)
    from modules import updater
    n, size = int(key["n"], 16), (int(key["n"], 16).bit_length() + 7) // 8
    sig = pow(int.from_bytes(updater.encode_digest(data, size), "big"), int(key["d"], 16), n).to_bytes(size, "big")
    if not updater.verify(data, sig, key["n"], key["e"]):
        raise SystemExit("подпись не проходит проверку")
    return sig


def tree_hash(path):
    h = hashlib.sha256()
    for d, ds, fs in os.walk(path):
        ds.sort()
        for f in sorted(fs):
            full = os.path.join(d, f)
            h.update(os.path.relpath(full, path).lower().encode() + b"\0" + hashlib.sha256(open(full, "rb").read()).digest())
    return h.hexdigest()


def write_release():
    src = open(os.path.join(ROOT, "modules", "web_remote.py"), encoding="utf-8").read()
    apk = re.search(r'^APK_VERSION\s*=\s*"([^"]+)"', src, re.M).group(1)
    gradle = open(os.path.join(ROOT, "GameMasterAndroid", "app", "build.gradle.kts"), encoding="utf-8").read()
    if f'versionName = "{apk}"' not in gradle:
        raise SystemExit(f"APK_VERSION = {apk} не совпадает с versionName в build.gradle.kts")
    repo = open(REPO_PATH, encoding="utf-8").read().strip() if os.path.exists(REPO_PATH) else ""
    rel = {"version": version(), "repo": repo, "key": load_key()["n"], "runtime": tree_hash(os.path.join(APP, "runtime"))}
    json.dump(rel, open(os.path.join(APP, "release.json"), "w", encoding="utf-8"))
    log("  автообновление: " + (repo or "репозиторий не задан (release_key/repo.txt) — выключено"))
    return rel


def make_update(rel):
    out = os.path.join(DIST, "github")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    files = {}
    for kind, name in (("app", "update.zip"), ("full", "update-full.zip")):
        p = os.path.join(out, name)
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for d, _, fs in os.walk(APP):
                for f in fs:
                    full = os.path.join(d, f)
                    r = os.path.relpath(full, APP)
                    if not UPDATE_SKIP.match(r) and (kind == "full" or not r.lower().startswith("runtime\\")):
                        z.write(full, r)
        files[kind] = {"name": name, "size": os.path.getsize(p), "sha256": hashlib.sha256(open(p, "rb").read()).hexdigest()}
    notes = os.path.join(ROOT, "release_key", "notes.txt")
    man = {"app": "GameMaster", "version": rel["version"], "runtime": rel["runtime"], "files": files,
           "notes": open(notes, encoding="utf-8").read().strip() if os.path.exists(notes) else ""}
    raw = json.dumps(man, ensure_ascii=False, indent=1).encode("utf-8")
    open(os.path.join(out, "update.json"), "wb").write(raw)
    open(os.path.join(out, "update.json.sig"), "w", encoding="ascii").write(sign(raw, load_key()).hex())
    log("  пакеты для GitHub: " + ", ".join(f"{f['name']} {f['size'] / 2 ** 20:.1f} МБ" for f in files.values()))


def make_zip(src_dir, zip_path, top=None):
    if os.path.exists(zip_path):
        os.remove(zip_path)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for d, _, fs in os.walk(src_dir):
            for f in fs:
                full = os.path.join(d, f)
                rel = os.path.relpath(full, src_dir)
                z.write(full, os.path.join(top, rel) if top else rel)
    return os.path.getsize(zip_path) / 2 ** 20


def build_setup():
    ver = version()
    work = os.path.join(DIST, "_setup")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    log("упаковываю payload.zip …")
    mb = make_zip(APP, os.path.join(work, "payload.zip"))
    log(f"  payload.zip: {mb:.0f} МБ")
    txt = open(os.path.join(INSTALLER, "install.ps1"), encoding="utf-8").read().replace("@VERSION@", ver)
    open(os.path.join(work, "install.ps1"), "w", encoding="utf-8-sig", newline="\r\n").write(txt)
    # установщик-обёртка стартует 32-битным: Sysnative даёт настоящий 64-битный PowerShell
    open(os.path.join(work, "install.cmd"), "w", encoding="ascii", newline="").write(
        '@echo off\r\nset "PS=%WINDIR%\\Sysnative\\WindowsPowerShell\\v1.0\\powershell.exe"\r\n'
        'if not exist "%PS%" set "PS=%WINDIR%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"\r\n'
        '"%PS%" -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0install.ps1"\r\n')
    exe = os.path.join(DIST, f"GameMaster-{ver}-Setup.exe")
    if os.path.exists(exe):
        os.remove(exe)
    sed = os.path.join(work, "setup.sed")
    open(sed, "w", encoding="mbcs", newline="\r\n").write(f"""[Version]
Class=IEXPRESS
SEDVersion=3
[Options]
PackagePurpose=InstallApp
ShowInstallProgramWindow=1
HideExtractAnimation=1
UseLongFileName=1
InsideCompressed=0
CAB_FixedSize=0
CAB_ResvCodeSigning=0
RebootMode=N
InstallPrompt=
DisplayLicense=
FinishMessage=
TargetName={exe}
FriendlyName=GameMaster {ver}
AppLaunched=cmd /c install.cmd
PostInstallCmd=<None>
AdminQuietInstCmd=
UserQuietInstCmd=
SourceFiles=SourceFiles
[SourceFiles]
SourceFiles0={work}\\
[SourceFiles0]
install.cmd=
install.ps1=
payload.zip=
""")
    log("собираю установщик (iexpress) …")
    r = subprocess.run([os.path.join(os.environ["WINDIR"], "System32", "iexpress.exe"), "/N", "/Q", sed], timeout=900)
    if not os.path.exists(exe):
        raise SystemExit(f"iexpress не создал {exe} (код {r.returncode})")
    log(f"  {os.path.basename(exe)}: {os.path.getsize(exe) / 2 ** 20:.0f} МБ")
    # запасной вариант — обычный архив: распаковать и запустить «Установить.cmd»
    port = os.path.join(DIST, "_zip")
    shutil.rmtree(port, ignore_errors=True)
    os.makedirs(port)
    shutil.copy2(os.path.join(work, "payload.zip"), port)
    shutil.copy2(os.path.join(work, "install.ps1"), port)
    open(os.path.join(port, "Установить.cmd"), "w", encoding="cp866", newline="").write(
        '@echo off\r\npowershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0install.ps1"\r\n')
    z = os.path.join(DIST, f"GameMaster-{ver}-PC.zip")
    mb = make_zip(port, z)
    log(f"  {os.path.basename(z)}: {mb:.0f} МБ")
    shutil.rmtree(port, ignore_errors=True)
    return exe, z


def main():
    t = time.time()
    if os.path.isdir(APP):
        shutil.rmtree(APP)
    os.makedirs(APP)
    log(f"GameMaster {version()} → {APP}")
    build_runtime()
    build_app()
    rel = write_release()
    ok = check_clean()
    log(f"папка готова: {size_mb(APP):.0f} МБ")
    if "--no-setup" not in sys.argv:
        if not ok:
            raise SystemExit("в сборке осталось личное — установщик не делаю")
        build_setup()
        make_update(rel)
    log(f"готово за {time.time() - t:.0f} с")


if __name__ == "__main__":
    main()
