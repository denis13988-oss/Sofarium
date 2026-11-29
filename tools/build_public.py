"""Публичный выпуск: то, что может скачать кто угодно.

    python tools\\build_release.py     — сначала обычная сборка
    python tools\\build_public.py      — затем эта: dist\\public\\release (файлы релиза) и dist\\public\\repo (исходный код и страница)

Отличия от сборки для своих: чужих картинок (персонажи, обои, фоны, заставки) нет, фоны плиток — свои (tools/public_art).
Исходники берутся по белому списку: настройки, ключи, логи и личные инструменты владельца не попадают.
"""
import hashlib
import json
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build_release as br  # noqa: E402

PUB = os.path.join(ROOT, "dist", "public")
REL, REPO, APP = (os.path.join(PUB, n) for n in ("release", "repo", "GameMaster"))
ART = os.path.join(ROOT, "tools", "public_art")
STRIP = [r"web\chars", r"web\wallpapers", r"web\avatars", r"web\backgrounds", r"web\assets\steam_splash.webp"]

SRC_FILES = ["main.py", "GameMaster.pyw", "start_silent.vbs", "GameMaster.ico", "gamemaster.png",
             r"tools\build_release.py", r"tools\build_public.py", r"tools\public_art.py", r"tools\screenshots.py", r"tools\unfreeze.cmd",
             r"tools\setup_fps.cmd", r"tools\setup_fps.ps1", r"tools\setup_xbox_limit.cmd", r"tools\setup_xbox_limit.ps1",
             r"scripts\xbox_mode.ps1", r"web\couch.html", r"web\spatial_nav.js", r"web\i18n.js", r"tools\i18n_engine.js", r"tools\i18n_build.py", r"tools\i18n_extract.py", r"web\assets\steam.png", r"web\assets\xbox.png",
             r"GameMasterAndroid\build.gradle.kts", r"GameMasterAndroid\settings.gradle.kts", r"GameMasterAndroid\gradle.properties",
             r"GameMasterAndroid\gradlew", r"GameMasterAndroid\gradlew.bat", r"GameMasterAndroid\gradle\libs.versions.toml",
             r"GameMasterAndroid\gradle\wrapper\gradle-wrapper.jar", r"GameMasterAndroid\gradle\wrapper\gradle-wrapper.properties",
             r"GameMasterAndroid\app\build.gradle.kts"]
SRC_DIRS = ["modules", r"tools\i18n", r"tools\installer", r"tools\public_art", r"GameMasterAndroid\app\src\main"]
SRC_SKIP = re.compile(r"(__pycache__|tts_cache|\.pyc$|^modules\\(listener|stt|tts|sounds)\.py$|^tools\\public_art\\demo\\.*\.png$)", re.I)
REQ = ["aiohttp", "psutil", "comtypes", "pycaw", "websocket-client", "Pillow", "PyAudioWPatch", "numpy", "winrt-runtime"]


def app():
    shutil.rmtree(PUB, ignore_errors=True)
    shutil.copytree(br.APP, APP)
    for rel in STRIP:
        p = os.path.join(APP, rel)
        shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.path.exists(p) and os.remove(p)
    for d in (r"web\avatars", r"web\wallpapers\thumbs", r"web\backgrounds"):
        os.makedirs(os.path.join(APP, d))
    for f in os.listdir(ART):
        if f.endswith(".jpg"):
            shutil.copy2(os.path.join(ART, f), os.path.join(APP, "web", "backgrounds", f))
    shutil.copy2(os.path.join(ROOT, "tools", "public", "LICENSE"), os.path.join(APP, "LICENSE.txt"))
    if not check(APP):
        raise SystemExit("в публичной сборке осталось лишнее")


def check(path):
    br.APP, keep = path, br.APP
    try:
        return br.check_clean()
    finally:
        br.APP = keep


def installer():
    os.makedirs(REL)
    keep = br.APP, br.DIST
    br.APP, br.DIST = APP, os.path.join(PUB, "_build")
    os.makedirs(br.DIST)
    try:
        exe, _zip = br.build_setup()
        shutil.copy2(exe, os.path.join(REL, "GameMaster-Setup.exe"))
    finally:
        br.APP, br.DIST = keep
    shutil.copy2(os.path.join(APP, "gamemaster.apk"), os.path.join(REL, "GameMaster.apk"))
    for f in os.listdir(os.path.join(br.DIST, "github")):
        shutil.copy2(os.path.join(br.DIST, "github", f), os.path.join(REL, f))
    ver = br.version()
    notes = open(os.path.join(ROOT, "tools", "public", "RELEASE.md"), encoding="utf-8").read().replace("@VERSION@", ver)
    for n in ("GameMaster-Setup.exe", "GameMaster.apk"):
        notes = notes.replace(f"@SHA:{n}@", hashlib.sha256(open(os.path.join(REL, n), "rb").read()).hexdigest())
    open(os.path.join(PUB, "release-notes.md"), "w", encoding="utf-8", newline="\n").write(notes)


def repo():
    for rel in SRC_FILES:
        put(os.path.join(ROOT, rel), rel)
    for d in SRC_DIRS:
        for base, _, fs in os.walk(os.path.join(ROOT, d)):
            for f in fs:
                rel = os.path.relpath(os.path.join(base, f), ROOT)
                if not SRC_SKIP.search(rel):
                    put(os.path.join(ROOT, rel), rel)
    for f in os.listdir(os.path.join(ROOT, "tools", "public")):
        if f != "RELEASE.md":
            put(os.path.join(ROOT, "tools", "public", f), {"gitignore": ".gitignore"}.get(f, f), br.version())
        put(os.path.join(ROOT, "tools", "public", f), os.path.join("tools", "public", f))
    docs = os.path.join(ROOT, "dist", "docs")
    for lang in ("", "en", "uk"):
        for f in ("hero.jpg", "pc_games.jpg", "pc_tiles.jpg", "pc_settings.jpg", "pc_guide.jpg", "ph_home.png", "ph_remote.png",
                  "ph_keyboard.png", "ph_media.png", "ph_tiles.png"):
            put(os.path.join(docs, lang, f), os.path.join("docs", lang, f))
    import importlib.metadata as md
    lines = []
    for n in REQ:
        try:
            lines.append(f"{n}=={md.version(n)}")
        except md.PackageNotFoundError:
            pass
    winrt = sorted({d.metadata["Name"] for d in md.distributions() if (d.metadata["Name"] or "").lower().startswith("winrt-")})
    lines += [f"{n}=={md.version(n)}" for n in winrt if not any(x.lower().startswith(n.lower() + "==") for x in lines)]
    open(os.path.join(REPO, "requirements.txt"), "w", encoding="ascii", newline="\n").write("\n".join(lines) + "\n")


def put(src, rel, ver=""):
    dst = os.path.join(REPO, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if ver and src.endswith(".md"):
        open(dst, "w", encoding="utf-8", newline="\n").write(open(src, encoding="utf-8").read().replace("@VERSION@", ver))
    else:
        shutil.copy2(src, dst)


if __name__ == "__main__":
    rel = json.load(open(os.path.join(br.APP, "release.json"), encoding="utf-8"))
    if rel["version"] != br.version():
        raise SystemExit("сначала python tools\\build_release.py: в dist лежит другая версия")
    app()
    installer()
    repo()
    n = sum(len(fs) for _, _, fs in os.walk(REPO))
    br.log(f"готово: {REL}; исходники: {n} файлов, {br.size_mb(REPO):.1f} МБ")
