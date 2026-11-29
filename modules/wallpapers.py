"""
Фоны главного экрана дивана (⚙ → Фон): подобранные обои (tools/fetch_wallpapers.py, Wallhaven) и свои картинки.
Лежат в web/wallpapers (2560×1440) + превью web/wallpapers/thumbs (480×270); свои — с префиксом my_.
Свою картинку можно и просто положить в web/wallpapers — превью сделается само.
"""
import io
import json
import os
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WALL_DIR = os.path.join(ROOT, "web", "wallpapers")
THUMB_DIR = os.path.join(WALL_DIR, "thumbs")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp")


def _titles() -> dict:
    try:
        with open(os.path.join(WALL_DIR, "wallpapers.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _thumb(name: str):
    t = os.path.join(THUMB_DIR, name)
    if os.path.isfile(t):
        return
    try:
        from PIL import Image, ImageOps
        os.makedirs(THUMB_DIR, exist_ok=True)
        with Image.open(os.path.join(WALL_DIR, name)) as im:
            ImageOps.fit(im.convert("RGB"), (480, 270), Image.LANCZOS).save(t, "JPEG", quality=82)
    except Exception as e:
        print(f"[Фон] превью {name}: {e}")


def list_all() -> list:
    """[{file, title, own}] — свои сверху (новые первыми), потом подобранные."""
    try:
        files = [f for f in os.listdir(WALL_DIR) if f.lower().endswith(IMAGE_EXT)]
    except OSError:
        return []
    titles = _titles()
    own = sorted([f for f in files if f.startswith("my_")], key=lambda f: -os.path.getmtime(os.path.join(WALL_DIR, f)))
    picked = [f for f in titles if f in files] + sorted(f for f in files if not f.startswith("my_") and f not in titles)
    out = []
    for f in own + picked:
        _thumb(f)
        out.append({"file": f, "title": titles.get(f) or ("Своя картинка" if f.startswith("my_") else os.path.splitext(f)[0]),
                    "own": f.startswith("my_")})
    return out


def exists(name: str) -> bool:
    name = os.path.basename(name or "")
    return bool(name) and os.path.isfile(os.path.join(WALL_DIR, name))


def save_upload(data: bytes) -> str:
    """Своя картинка → 16:9 2560×1440 + превью; возвращает имя файла."""
    from PIL import Image, ImageOps
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    os.makedirs(THUMB_DIR, exist_ok=True)
    name = f"my_{int(time.time())}.jpg"
    big = ImageOps.fit(img, (2560, 1440), Image.LANCZOS)
    big.save(os.path.join(WALL_DIR, name), "JPEG", quality=90, optimize=True)
    big.resize((480, 270), Image.LANCZOS).save(os.path.join(THUMB_DIR, name), "JPEG", quality=82)
    return name


def delete_own(name: str) -> bool:
    """Удалить можно только свои (my_*) — подобранные обои не трогаем."""
    name = os.path.basename(name or "")
    if not name.startswith("my_"):
        return False
    ok = False
    for p in (os.path.join(WALL_DIR, name), os.path.join(THUMB_DIR, name)):
        try:
            os.remove(p)
            ok = True
        except OSError:
            pass
    return ok
