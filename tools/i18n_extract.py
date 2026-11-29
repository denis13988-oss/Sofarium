"""Собирает все русские тексты, которые видит человек: экран, приложение, сообщения сервера, меню на сайтах.

    python tools\\i18n_extract.py            — чего не хватает в web/i18n.js
    python tools\\i18n_extract.py --all      — полный список

Вставки в строках ({…}, ${…}, склейка через +) обозначены «¤»: перевод хранится с тем же числом «¤».
"""
import ast
import html
import os
import re
import sys
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CYR = re.compile(r"[А-Яа-яЁё]")
ATTRS = {"placeholder", "title", "aria-label", "alt", "data-label"}
PY_SKIP = {"listener.py", "stt.py", "tts.py", "sounds.py"}


def norm(s):
    return re.sub(r"\s+", " ", s.replace(" ", " ")).strip()


class Page(HTMLParser):
    """Тексты и атрибуты разметки: по одному куску между тегами (так их видит и переводчик на странице)."""

    def __init__(self, out, where):
        super().__init__(convert_charrefs=True)
        self.out, self.where, self.skip = out, where, 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        for k, v in attrs:
            if k in ATTRS and v and CYR.search(v):
                add(self.out, v, self.where)

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1

    def handle_data(self, d):
        if not self.skip and CYR.search(d):
            add(self.out, d, self.where)


def add(out, s, where):
    s = norm(s)
    if CYR.search(s):
        out.setdefault(s, set()).add(where)


def js_strings(src):
    """Строки JS вместе с тем, что к ним приклеено через +. Комментарии и регулярные выражения пропускаются."""
    i, n, prev = 0, len(src), ""
    while i < n:
        c = src[i]
        if src.startswith("//", i):
            i = src.find("\n", i)
            if i < 0:
                return
        elif src.startswith("/*", i):
            i = src.index("*/", i) + 2
        elif c in "'\"":
            j, buf = i + 1, []
            while j < n and src[j] != c:
                if src[j] == "\\":
                    buf.append({"n": "\n", "t": "\t"}.get(src[j + 1], src[j + 1]))
                    j += 2
                else:
                    buf.append(src[j])
                    j += 1
            yield i, "".join(buf)
            i, prev = j + 1, "s"
        elif c == "`":
            j, buf = i + 1, []
            while j < n and src[j] != "`":
                if src[j] == "\\":
                    buf.append(src[j + 1])
                    j += 2
                elif src.startswith("${", j):
                    d, k = 1, j + 2
                    while d:
                        if src[k] == "`":                       # вложенный шаблон
                            k += 1
                            while src[k] != "`":
                                k += 2 if src[k] == "\\" else 1
                        elif src[k] in "'\"":
                            q = src[k]
                            k += 1
                            while src[k] != q:
                                k += 2 if src[k] == "\\" else 1
                        elif src[k] == "{":
                            d += 1
                        elif src[k] == "}":
                            d -= 1
                        k += 1
                    inner = src[j + 2:k - 1]
                    if CYR.search(inner):
                        yield from js_strings(inner)
                    buf.append("¤")
                    j = k
                else:
                    buf.append(src[j])
                    j += 1
            yield i, "".join(buf)
            i, prev = j + 1, "s"
        elif c == "/" and prev in "(,=:[!&|?{};+" + "r":
            j, cls = i + 1, False
            while j < n and (src[j] != "/" or cls):
                if src[j] == "\\":
                    j += 1
                elif src[j] == "[":
                    cls = True
                elif src[j] == "]":
                    cls = False
                j += 1
            i, prev = j + 1, "s"
        else:
            if not c.isspace():
                prev = c
            i += 1


def from_js(out, src, where):
    for _, s in js_strings(src):
        if not CYR.search(s):
            continue
        if re.search(r"<\w", s):
            Page(out, where).feed(s)
        else:
            add(out, s, where)


def from_html(out, path, where):
    src = open(path, encoding="utf-8").read()
    Page(out, where).feed(re.sub(r"<!--.*?-->", "", src, flags=re.S))
    for m in re.finditer(r"<script[^>]*>(.*?)</script>", src, re.S):
        from_js(out, m.group(1), where)
    for m in re.finditer(r'on\w+="([^"]*)"', src):
        if CYR.search(m.group(1)):
            from_js(out, html.unescape(m.group(1)), where)


def from_py(out, path, where):
    tree = ast.parse(open(path, encoding="utf-8").read())
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            ch.parent = node
    for node in ast.walk(tree):
        s = None
        if isinstance(node, ast.JoinedStr):
            s = "".join(v.value if isinstance(v, ast.Constant) else "¤" for v in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and not isinstance(getattr(node, "parent", None), (ast.JoinedStr, ast.Expr)):
            s = node.value
        if not s or not CYR.search(s):
            continue
        p, skip = node, False
        while p is not None:
            f = p.func if isinstance(p, ast.Call) else None
            if f is not None and (getattr(f, "id", "") == "print" or getattr(f, "attr", "") in ("compile", "search", "match", "findall", "sub", "startswith", "endswith", "fullmatch")):
                skip = True
            if isinstance(p, ast.Compare):
                skip = True
            p = getattr(p, "parent", None)
        if not skip:
            if len(s) > 700 or "function" in s or "</" in s:
                if "function" in s:
                    from_js(out, s, where)
                else:
                    Page(out, where).feed(re.sub(r"<style.*?</style>", "", s, flags=re.S))
            else:
                add(out, s, where)


def collect():
    out = {}
    from_html(out, os.path.join(ROOT, "web", "couch.html"), "экран")
    from_html(out, os.path.join(ROOT, "GameMasterAndroid", "app", "src", "main", "assets", "index.html"), "телефон")
    from_js(out, open(os.path.join(ROOT, "web", "spatial_nav.js"), encoding="utf-8").read(), "сайты")
    for d in ("modules", os.path.join("modules", "actions")):
        for f in sorted(os.listdir(os.path.join(ROOT, d))):
            if f.endswith(".py") and f not in PY_SKIP and f != "i18n.py":
                from_py(out, os.path.join(ROOT, d, f), f)
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    items = collect()
    for s, w in items.items():
        print(f"{','.join(sorted(w))}\t{s}")
    print(f"# всего {len(items)}", file=sys.stderr)
