"""Собирает web/i18n.js (и копию для приложения) из tools/i18n/*.json и проверяет переводы.

    python tools\\i18n_build.py
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tools", "i18n")
OUT = [os.path.join(ROOT, "web", "i18n.js"), os.path.join(ROOT, "GameMasterAndroid", "app", "src", "main", "assets", "i18n.js")]
CYR = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ]")
RUS_ONLY = re.compile(r"[ЫыЭэЁёЪъ]")


def load():
    d = {}
    for f in sorted(os.listdir(SRC)):
        if f.endswith(".json"):
            for k, v in json.load(open(os.path.join(SRC, f), encoding="utf-8")).items():
                d[re.sub(r"\s+", " ", k).strip()] = v
    return d


def problems(d):
    out = []
    for k, (en, uk) in d.items():
        if en == k and uk == k:
            continue                                     # служебное, намеренно без перевода
        for name, v in (("en", en), ("uk", uk)):
            if not v.strip():
                out.append(f"{name}: пусто: {k}")
            if v.count("¤") != k.count("¤"):
                out.append(f"{name}: не то число вставок: {k} → {v}")
        if CYR.search(en):
            out.append(f"en: осталась кириллица: {k} → {en}")
        if RUS_ONLY.search(uk):
            out.append(f"uk: русские буквы: {k} → {uk}")
    return out


def build():
    d = load()
    bad = problems(d)
    body = "window.GM_I18N = " + json.dumps({k: v for k, v in d.items() if v[0] != k or v[1] != k}, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/") + ";\n"
    engine = open(os.path.join(ROOT, "tools", "i18n_engine.js"), encoding="utf-8").read()
    for p in OUT:
        open(p, "w", encoding="utf-8", newline="\n").write(body + engine)
    return d, bad


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    d, bad = build()
    print(f"строк в словаре: {len(d)}, {os.path.getsize(OUT[0]) // 1024} КБ")
    print("\n".join(bad) if bad else "проблем нет")
