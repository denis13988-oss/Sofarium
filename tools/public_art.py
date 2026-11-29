"""Своя графика для публичной сборки: фоны плиток (tools/public_art/*.jpg) и обложки вымышленных игр для скриншотов
(tools/public_art/demo/*.jpg). Всё рисуется кодом — чужих картинок и логотипов нет."""
import math
import os
import random

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public_art")
W, H = 1920, 1080


def rgb(h):
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float32)


def grad(stops):
    """Вертикальный градиент: [(0..1, '#rrggbb'), …]"""
    y = np.linspace(0, 1, H)
    xs = [s[0] for s in stops]
    cols = np.stack([np.interp(y, xs, [rgb(s[1])[c] for s in stops]) for c in range(3)], axis=1)
    return np.repeat(cols[:, None, :], W, axis=1).astype(np.float32)


def glow(a, x, y, r, color, k=1.0):
    yy, xx = np.mgrid[0:H, 0:W]
    d = np.sqrt((xx - x * W) ** 2 + (yy - y * H) ** 2) / (r * W)
    a += (np.clip(1 - d, 0, 1) ** 2)[..., None] * rgb(color) * k


def img(a, noise=5, seed=1):
    a = a + np.random.default_rng(seed).normal(0, noise, (H, W, 1))     # лёгкое зерно: градиент без полос
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def ridge(seed, base, amp, rough=0.55):
    """Линия гор: сумма синусов со случайными фазами."""
    r = random.Random(seed)
    x = np.linspace(0, 1, W)
    y = np.zeros(W)
    f, a = 1.3, 1.0
    for _ in range(8):
        y += a * np.sin(2 * math.pi * (f * x + r.random()))
        f *= 1.95
        a *= rough
    return (base - amp * (y - y.min()) / (np.ptp(y) + 1e-6)) * H


def layer(im, ys, color):
    d = ImageDraw.Draw(im)
    d.polygon([(0, H)] + [(i, float(y)) for i, y in enumerate(ys)] + [(W, H)], fill=tuple(int(c) for c in rgb(color)))


def stars(im, n, seed, top=0.6):
    r, d = random.Random(seed), ImageDraw.Draw(im, "RGBA")
    for _ in range(n):
        x, y, s = r.random() * W, (r.random() ** 1.4) * H * top, r.choice((1, 1, 1, 2, 3))
        d.ellipse((x, y, x + s, y + s), fill=(255, 255, 255, r.randint(60, 220)))


def disc(im, x, y, rad, color, blur=0):
    o = Image.new("RGBA", im.size, tuple(int(c) for c in rgb(color)) + (0,))
    ImageDraw.Draw(o).ellipse((x * W - rad, y * H - rad, x * W + rad, y * H + rad), fill=tuple(int(c) for c in rgb(color)) + (255,))
    if blur:
        o = o.filter(ImageFilter.GaussianBlur(blur))
    im.paste(o, (0, 0), o)


def tile(name, top, bottom, c1, c2, shape):
    a = grad([(0, top), (1, bottom)])
    glow(a, .72, .35, .55, c1, .85)
    glow(a, .2, .9, .5, c2, .5)
    im = img(a, 4, len(name))
    o = Image.new("RGBA", im.size, (0, 0, 0, 0))
    shape(ImageDraw.Draw(o))
    im.paste(o, (0, 0), o)
    soft = o.filter(ImageFilter.GaussianBlur(26))
    im.paste(soft, (0, 0), soft)
    save(im, name + ".jpg")


def save(im, rel):
    p = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    im.convert("RGB").save(p, quality=88, optimize=True)
    print(rel, os.path.getsize(p) // 1024, "КБ")


def tiles():
    def rings(d):
        for i in range(9):
            r = 120 + i * 95
            d.ellipse((W * .72 - r, H * .42 - r, W * .72 + r, H * .42 + r), outline=(120, 200, 255, 120 - i * 12), width=5)
    def hexes(d):
        for i in range(-1, 12):
            for j in range(-1, 8):
                cx, cy, r = i * 190 + (j % 2) * 95, j * 165, 92
                k = max(0.0, 1 - math.hypot(cx - W * .72, cy - H * .4) / 1000)
                d.polygon([(cx + r * math.cos(math.pi / 6 + t * math.pi / 3), cy + r * math.sin(math.pi / 6 + t * math.pi / 3)) for t in range(6)],
                          outline=(150, 255, 160, int(150 * k)), width=4)
    def rays(d):
        for i in range(36):
            t = i * math.pi / 18
            d.line((W * .72 + 190 * math.cos(t), H * .42 + 190 * math.sin(t), W * .72 + 1500 * math.cos(t), H * .42 + 1500 * math.sin(t)), fill=(255, 150, 150, 46), width=14)
    def bars(d):
        r = random.Random(4)
        for i in range(56):
            h = (80 + 520 * abs(math.sin(i * .21)) * (.45 + .55 * r.random()))
            x = 40 + i * 33
            d.rounded_rectangle((x, H * .62 - h / 2, x + 16, H * .62 + h / 2), 8, fill=(120, 255, 190, 105))
    tile("steam", "#071a33", "#0a0f1e", "#1c5fa8", "#123a7a", rings)
    tile("xbox", "#04140a", "#050d09", "#1f7a35", "#0c5a3a", hexes)
    tile("youtube", "#26060c", "#12060a", "#a01830", "#601028", rays)
    tile("spotify", "#04160f", "#05100c", "#128a55", "#0a4a50", bars)


def demos():
    # Ночной рейс — город в дожде
    a = grad([(0, "#0b0620"), (.55, "#3a0f5c"), (.8, "#c0265f"), (1, "#f2743d")]); glow(a, .5, .78, .5, "#ff5a7a", .7)
    im = img(a, 4, 2); stars(im, 150, 3, .4); r = random.Random(8)
    for depth, col, lit in ((.9, "#2a0d47", 0), (1.0, "#160728", 1)):
        x = 0
        while x < W:
            w, h = r.randint(60, 150), int(H * (.18 + .34 * r.random()) * depth)
            d = ImageDraw.Draw(im, "RGBA"); d.rectangle((x, H - h, x + w, H), fill=tuple(int(c) for c in rgb(col)) + (255,))
            if lit:
                for yy in range(H - h + 18, H - 20, 30):
                    for xx in range(x + 12, x + w - 16, 24):
                        if r.random() < .33:
                            d.rectangle((xx, yy, xx + 9, yy + 13), fill=r.choice(((255, 190, 110, 230), (110, 220, 255, 220), (255, 110, 190, 220))))
            x += w + r.randint(0, 12)
    save(im, r"demo\night.jpg")
    # Северный хребет — горы на закате
    a = grad([(0, "#12284a"), (.45, "#4a6f9e"), (.7, "#f3b27a"), (1, "#ffd9a0")]); glow(a, .68, .55, .35, "#ffcf8a", .8); im = img(a, 3, 4)
    disc(im, .68, .5, 74, "#fff1cf", 2)
    for i, (b, am, c) in enumerate(((.72, .34, "#8c93ad"), (.8, .3, "#5c6a8c"), (.9, .26, "#34456b"), (1.0, .22, "#16233f"))):
        layer(im, ridge(20 + i, b, am, .5), c)
    save(im, r"demo\ridge.jpg")
    # Лунная база
    a = grad([(0, "#02040c"), (.7, "#0b1530"), (1, "#1a2746")]); glow(a, .25, .3, .3, "#2f5fb0", .5); im = img(a, 3, 5); stars(im, 900, 6, 1)
    disc(im, .25, .32, 190, "#3c74c8", 1); disc(im, .285, .29, 190, "#0a1226", 26)
    layer(im, ridge(41, .9, .16, .6), "#59606f"); layer(im, ridge(42, 1.0, .16, .62), "#2c313d"); d = ImageDraw.Draw(im)
    for x, s in ((1180, 150), (1430, 105), (1000, 80)):
        d.pieslice((x - s, 880 - s, x + s, 880 + s), 180, 360, fill=(196, 204, 220)); d.pieslice((x - s * .62, 880 - s * .62, x + s * .62, 880 + s * .62), 180, 360, fill=(255, 196, 110))
    save(im, r"demo\moon.jpg")
    # Тихий лес
    a = grad([(0, "#0d2b2b"), (.5, "#2f7a63"), (1, "#b9e0a5")]); glow(a, .5, .45, .4, "#e9ffc4", .55); im = img(a, 3, 6); r = random.Random(12)
    for depth, (n, col, sc) in enumerate(((46, "#5fa386", .45), (34, "#357a63", .7), (24, "#17493f", 1.0), (16, "#0a2622", 1.45))):
        d = ImageDraw.Draw(im)
        for i in range(n):
            x, h, y = (i + r.random()) * W / n, (300 + 160 * r.random()) * sc, H * (.7 + depth * .11)
            for k in range(5):
                yy, w = y - h * (1 - k * .2), h * (.09 + k * .05)
                d.polygon([(x, yy - h * .12), (x - w, yy + h * .2), (x + w, yy + h * .2)], fill=tuple(int(c) for c in rgb(col)))
        d.rectangle((0, min(H - 1, H * (.7 + depth * .11)), W, H), fill=tuple(int(c) for c in rgb(col)))
    save(im, r"demo\forest.jpg")
    # Красные пески
    a = grad([(0, "#3a0f1a"), (.5, "#b3432b"), (1, "#ffb25e")]); glow(a, .3, .5, .4, "#ffd27a", .6); im = img(a, 3, 7); disc(im, .3, .46, 120, "#fff0c0", 3)
    for i, (b, am, c) in enumerate(((.7, .1, "#c25a35"), (.8, .12, "#93372a"), (.92, .14, "#5c1f22"), (1.02, .14, "#2f1016"))):
        layer(im, ridge(60 + i, b, am, .33), c)
    save(im, r"demo\sands.jpg")
    # Глубина
    a = grad([(0, "#2fb7c9"), (.4, "#0b5d86"), (1, "#03101f")]); glow(a, .55, -.05, .6, "#c8fff2", .7); im = img(a, 3, 8); r, d = random.Random(3), ImageDraw.Draw(im, "RGBA")
    for _ in range(170):
        x, y, s = r.random() * W, r.random() * H, r.randint(3, 18); d.ellipse((x, y, x + s, y + s), outline=(210, 255, 250, r.randint(40, 150)), width=2)
    layer(im, ridge(71, 1.0, .24, .62), "#02202f"); layer(im, ridge(72, 1.06, .2, .65), "#010c16")
    save(im, r"demo\deep.jpg")


if __name__ == "__main__":
    tiles()
    demos()
