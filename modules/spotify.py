"""
Spotify на диване: запуск на весь экран, управление музыкой без фокуса, «что сейчас играет».

• Spotify (десктоп) пишет в заголовок окна «Исполнитель - Трек», пока играет музыка,
  и «Spotify Premium» / «Spotify Free» на паузе — отсюда берём «сейчас играет».
• Пауза / следующий / предыдущий — сообщением WM_APPCOMMAND прямо окну Spotify:
  работает, даже когда Spotify свёрнут или в трее, и без всплывающего окна громкости Windows.
• На диване окно растягивается на весь монитор (без панели задач); при «Выйти» — прежний размер.
"""
import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes

from modules.actions import windows as w

user32 = ctypes.windll.user32

WM_APPCOMMAND = 0x0319
APPCOMMAND = {"playpause": 14, "next": 11, "prev": 12, "stop": 13}
IDLE_TITLES = {"spotify", "spotify premium", "spotify free"}

SW_RESTORE = 9
SWP_NOZORDER, SWP_SHOWWINDOW, SWP_FRAMECHANGED, SWP_NOACTIVATE = 0x0004, 0x0040, 0x0020, 0x0010
HWND_TOP = 0
MONITOR_DEFAULTTONEAREST = 2


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                ("rcNormalPosition", wintypes.RECT)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


user32.GetWindowPlacement.argtypes = (wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT))
user32.SetWindowPlacement.argtypes = (wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT))
user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_MONITORINFO))
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.UINT)
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))

_lock = threading.Lock()
_saved_placement = None      # размер окна до дивана (вернём при «Выйти»)
_saved_hwnd = 0
_last_track = {"artist": "", "track": ""}
_pids = {"at": 0.0, "set": set()}


def exe_path() -> str:
    p = os.path.join(os.environ.get("APPDATA", ""), "Spotify", "Spotify.exe")
    return p if os.path.isfile(p) else ""


def installed() -> bool:
    return bool(exe_path())


def _class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def _spotify_pids() -> set:
    """PID процессов Spotify (кэш 3 с — чтобы не дёргать систему каждый такт)."""
    now = time.time()
    if now - _pids["at"] < 3:
        return _pids["set"]
    pids = set()
    for hwnd in w._enum_top_windows():
        pid = w._pid(hwnd)
        if pid in pids:
            continue
        if _class(hwnd).startswith("Chrome_WidgetWin") and w._exe(pid).lower() == "spotify.exe":
            pids.add(pid)
    _pids.update(at=now, set=pids)
    return pids


def main_window(visible_only=False) -> int:
    """Главное окно Spotify (то, у которого в заголовке трек / «Spotify Premium»). 0 — не запущен."""
    pids = _spotify_pids()
    if not pids:
        return 0
    best = 0
    for hwnd in w._enum_top_windows():
        if w._pid(hwnd) not in pids or not _class(hwnd).startswith("Chrome_WidgetWin"):
            continue
        title = w._title(hwnd)
        if not title or user32.GetWindow(hwnd, 4):   # без заголовка или чьё-то всплывающее
            continue
        vis = bool(user32.IsWindowVisible(hwnd))
        if visible_only and not vis:
            continue
        if vis:
            return int(hwnd)
        best = best or int(hwnd)
    return best


def is_spotify_window(hwnd) -> bool:
    try:
        return bool(hwnd) and w._exe(w._pid(hwnd)).lower() == "spotify.exe"
    except Exception:
        return False


def status() -> dict:
    """{'running', 'playing', 'artist', 'track'} — для «сейчас играет» на диване."""
    h = main_window()
    if not h:
        return {"running": False, "playing": False, "artist": "", "track": ""}
    title = w._title(h).strip()
    if title and title.lower() not in IDLE_TITLES:
        artist, _, track = title.partition(" - ")
        if not track:
            artist, track = "", artist
        _last_track.update(artist=artist.strip(), track=track.strip())
        return {"running": True, "playing": True, **_last_track}
    if not _last_track["track"] and time.time() - _track_probe["at"] > 15:
        # на паузе заголовок окна — просто «Spotify Premium»; трек спрашиваем у самого Spotify (порт управления)
        _track_probe["at"] = time.time()
        t = _paused_track()
        if t:
            _last_track.update(t)
    return {"running": True, "playing": False, **_last_track}


_track_probe = {"at": 0.0}


def _paused_track():
    import asyncio
    import json as _json

    async def go():
        import aiohttp
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=aiohttp.ClientTimeout(total=1.5)) as r:
                pages = [p for p in await r.json() if p.get("type") == "page" and "xpui" in p.get("url", "")]
            if not pages:
                return None
            js = ("(function(){var b=document.querySelector('[data-testid=\"now-playing-bar\"]')||document;"
                  "var t=b.querySelector('[data-testid=\"context-item-link\"]');"
                  "var a=b.querySelector('[data-testid=\"now-playing-widget-v2-byline\"]');"
                  "return t ? {track: t.textContent.trim(), artist: a ? a.textContent.trim() : ''} : null})()")
            async with s.ws_connect(pages[0]["webSocketDebuggerUrl"], max_msg_size=0, timeout=2) as ws:
                await ws.send_str(_json.dumps({"id": 1, "method": "Runtime.evaluate",
                                               "params": {"expression": js, "returnByValue": True}}))
                while True:
                    m = _json.loads((await ws.receive(timeout=2)).data)
                    if m.get("id") == 1:
                        return ((m.get("result") or {}).get("result") or {}).get("value")
    try:
        return asyncio.run(go())
    except Exception:
        return None


def command(cmd: str) -> bool:
    """Пауза / следующий / предыдущий — прямо окну Spotify (без фокуса, без всплывашек Windows)."""
    code = APPCOMMAND.get(cmd)
    h = main_window()
    if not code or not h:
        return False
    return bool(user32.PostMessageW(h, WM_APPCOMMAND, h, code << 16))


def _monitor_rect(ref_hwnd) -> tuple:
    mon = user32.MonitorFromWindow(wintypes.HWND(int(ref_hwnd or 0)), MONITOR_DEFAULTTONEAREST)
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(mi)
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    r = mi.rcMonitor
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def _cover_monitor(hwnd, ref_hwnd=None):
    """Окно Spotify — ровно на весь монитор (как полноэкранное приложение, панель задач уходит)."""
    global _saved_placement, _saved_hwnd
    h = wintypes.HWND(int(hwnd))
    if _saved_hwnd != int(hwnd):
        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(wp)
        if user32.GetWindowPlacement(h, ctypes.byref(wp)):
            _saved_placement, _saved_hwnd = wp, int(hwnd)
    if user32.IsZoomed(h) or user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)
    x, y, cw, ch = _monitor_rect(ref_hwnd or hwnd)
    user32.SetWindowPos(h, wintypes.HWND(HWND_TOP), x, y, cw, ch, SWP_SHOWWINDOW | SWP_FRAMECHANGED)


def restore_window():
    """«Выйти» из дивана: вернуть Spotify прежний размер (если мы его растягивали)."""
    global _saved_placement, _saved_hwnd
    with _lock:
        if not _saved_placement or not _saved_hwnd:
            return
        h = wintypes.HWND(_saved_hwnd)
        if user32.IsWindow(h):
            wp = _saved_placement
            if wp.showCmd == 2:        # был свёрнут — разворачиваем в обычный размер, а не в иконку
                wp.showCmd = 1
            user32.SetWindowPlacement(h, ctypes.byref(wp))
        _saved_placement, _saved_hwnd = None, 0


CDP_PORT = 9224   # порт управления Spotify (только 127.0.0.1) — чтобы встроить навигацию геймпадом
NAV_JS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "spatial_nav.js")


def cdp_alive() -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False


def inject_nav(tries: int = 30) -> bool:
    """Встраиваем в Spotify ту же навигацию «по квадратикам», что и на сайтах (рамка, A — открыть,
    B — назад). Повторный вызов безопасен: скрипт сам проверяет, что уже встроен."""
    import asyncio
    import json as _json
    try:
        with open(NAV_JS_PATH, encoding="utf-8") as f:
            js = f.read()
    except OSError:
        return False

    async def go():
        import aiohttp
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=aiohttp.ClientTimeout(total=3)) as r:
                pages = [p for p in await r.json() if p.get("type") == "page" and "xpui" in p.get("url", "")]
            if not pages:
                return False
            async with s.ws_connect(pages[0]["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                await ws.send_str(_json.dumps({"id": 1, "method": "Runtime.evaluate",
                                               "params": {"expression": "document.readyState === 'complete' && !!document.querySelector('[data-testid]') && "
                                                          "((0, eval)(" + _json.dumps(js) + "), !!window.__gmNav)",
                                                          "returnByValue": True}}))
                while True:
                    m = _json.loads((await ws.receive(timeout=10)).data)
                    if m.get("id") == 1:
                        return bool(((m.get("result") or {}).get("result") or {}).get("value"))
    for _ in range(tries):
        try:
            if asyncio.run(go()):
                print("[Spotify] Навигация геймпадом встроена")
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _kill_spotify():
    subprocess.run(["taskkill", "/IM", "Spotify.exe", "/F"], capture_output=True, creationflags=0x08000000)
    _pids["at"] = 0.0
    time.sleep(1.2)


def open_fullscreen(ref_hwnd=None, timeout=25.0) -> str:
    """Открыть Spotify на весь экран поверх дивана. Возвращает ответ для тоста."""
    with _lock:
        h = main_window(visible_only=True)
        if main_window() and not cdp_alive() and not status()["playing"]:
            # Spotify запустили без порта управления (сам, из Пуска) и музыка не играет —
            # перезапускаем его с портом, чтобы работала навигация геймпадом
            _kill_spotify()
            h = 0
        if not h:
            exe = exe_path()
            try:
                if exe:
                    # второй запуск просто показывает уже работающий Spotify (из трея)
                    subprocess.Popen([exe, f"--remote-debugging-port={CDP_PORT}"], close_fds=True, creationflags=0x08000000)
                else:
                    os.startfile("spotify:")
            except OSError as e:
                return f"Spotify не запустился: {e}"
            deadline = time.time() + timeout
            while time.time() < deadline:
                time.sleep(0.05)
                _pids["at"] = 0.0          # процесс только появляется — не верим кэшу
                h = main_window(visible_only=True)
                if h:
                    r = wintypes.RECT()
                    user32.GetWindowRect(wintypes.HWND(h), ctypes.byref(r))
                    if r.right - r.left > 300:     # не маленькая заставка-логотип
                        break
                    h = 0
            if not h:
                return "Spotify не открылся — проверь, установлен ли он."
        _cover_monitor(h, ref_hwnd)
        w.focus_window(h)
        # Spotify при старте иногда сам меняет размер — поправим ещё раз чуть позже
        time.sleep(0.6)
        if user32.IsWindow(wintypes.HWND(h)):
            _cover_monitor(h, ref_hwnd)
        threading.Thread(target=inject_nav, daemon=True).start()
        return "Открываю Spotify. ✚ — выбор, A — открыть, B — назад, ≡ — пауза, LB/RB — треки."
