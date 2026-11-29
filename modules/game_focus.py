"""
«Всё для игры»: игру запустили через GameMaster — остальные программы пользователя (браузер, Spotify, мессенджеры,
чат-приложения…) ставятся на паузу и отдают оперативную память игре. Игра закрыта — программы продолжают работу
с того же места: ничего не закрывается и не теряется.

Что НЕ трогаем никогда: Windows и всё из папки Windows, чужие учётные записи и службы, сам GameMaster и его экран,
игру, Steam и другие лаунчеры (со всем, что они запустили), античиты, драйверы и утилиты железа (NVIDIA / AMD / звук /
мыши / геймпады), JuicyAudio, антивирусы, VPN и обходы блокировок, программы записи. Свой список исключений —
config.json "game_focus_keep": ["часть имени или пути", ...].

Включается в настройках дивана («Всё для игры»), ключ config.json "couch_game_focus".
Пауза — NtSuspendProcess, память — EmptyWorkingSet (страницы уходят в файл подкачки и возвращаются сами).
Список замороженных лежит в game_focus_state.json: если сервер упал, при следующем старте всё размораживается;
аварийно — tools\\unfreeze.cmd.
"""
import ctypes
import json
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes

try:
    import psutil
except ImportError:
    psutil = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PATH = os.path.join(ROOT, "game_focus_state.json")

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")
_u32 = ctypes.WinDLL("user32")
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.K32EmptyWorkingSet.argtypes = [wintypes.HANDLE]
_ntdll.NtSuspendProcess.argtypes = [wintypes.HANDLE]
_ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
SUSPEND_RESUME, SET_QUOTA, QUERY_LIMITED = 0x0800, 0x0100, 0x1000

# Оставляем работать (и всё, что эти программы запустили сами). Совпадение — по части имени exe.
KEEP_NAMES = (
    # лаунчеры, магазины и их помощники, античиты
    "steam", "gameoverlayui", "epicgames", "epicwebhelper", "eadesktop", "eabackground", "ealauncher", "origin",
    "upc.exe", "ubisoft", "uplay", "battle.net", "agent.exe", "rockstar", "launcher.exe", "launcherpatcher",
    "socialclub", "galaxyclient", "galaxycommunication", "xboxpcapp", "xboxapp", "gamingservices", "gamebar",
    "gameinput", "gamelaunchhelper", "easyanticheat", "beservice", "battleye", "vgc.exe", "vgtray", "gamemon",
    "gameguard", "faceit", "crashhandler", "crashreport",
    # драйверы и утилиты железа, звук
    "nvidia", "nvcontainer", "nvsphelper", "nvdisplay", "nvbroadcast", "amdrs", "radeon", "amdow", "cncmd", "atie",
    "igfx", "intel", "rtk", "realtek", "nahimic", "sonic", "dolby", "dts", "juicy", "equalizer", "voicemeeter",
    "vbaudio", "audio", "lghub", "logi", "razer", "rz", "corsair", "icue", "steelseries", "hyperx", "ngenuity",
    "roccat", "wooting", "msi", "afterburner", "rtss", "hwinfo", "armoury", "asus", "aura", "gigabyte", "rgb",
    "ds4", "dualsense", "dsx", "rewasd", "joytokey", "x360ce", "xpadder", "antimicro", "autohotkey", "ahk",
    "powertoys", "punto", "adb.exe", "xbox", "hearingguard", "юлозит",
    # части Windows вне папки Windows и надстройки над оболочкой
    "tabtip", "windhawk", "translucenttb",
    # сеть: без них игра может потерять интернет
    "vpn", "wireguard", "v2ray", "xray", "clash", "sing-box", "nekoray", "nekobox", "hiddify", "outline", "psiphon",
    "tailscale", "zerotier", "radmin", "hamachi", "warp", "cloudflare", "amnezia", "zapret", "winws", "goodbyedpi",
    "byedpi", "proxifier",
    # защита — не трогаем ни при каких настройках
    "eset", "ekrn", "egui", "defender", "msmpeng", "sechealth", "securityhealth", "kaspersky", "avp", "avast", "avg",
    "drweb", "dwengine", "bitdefender", "malwarebytes", "mbam",
    # запись и трансляция игры
    "obs64", "obs32", "obs.exe",
    # музыка фоном во время игры
    "spotify",
)
# Совпадение — по части полного пути exe.
KEEP_PATHS = ("\\steamapps\\", "\\xboxgames\\", "\\epic games\\", "\\gog galaxy\\", "\\gog games\\", "\\riot games\\",
              "\\ubisoft game launcher\\", "\\ea games\\", "\\battle.net\\", "\\rockstar games\\",
              "\\nvidia", "\\amd\\", "\\realtek", "\\juicy", "\\equalizer apo\\", "\\gamemaster\\")
# Экран GameMaster — отдельный профиль браузера
KEEP_CMDLINE = ("couch_profile", "gamemaster\\main.py", "mouse_guard_hook")
MIN_TRIM_MB = 20


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\") + "\\"


def _user_keep() -> tuple:
    try:
        from modules import appconfig
        v = appconfig.read().get("game_focus_keep") or []
        return tuple(str(x).lower() for x in v if isinstance(x, str) and len(x.strip()) >= 3)
    except Exception:
        return ()


CMD_NAMES = ("msedge.exe", "chrome.exe", "python.exe", "pythonw.exe")   # только у них смотрим командную строку (это медленно)


def _snapshot() -> dict:
    """pid -> сведения обо всех процессах, которые видим. Командную строку, владельца и состояние узнаём
    только там, где без них не решить (иначе обход занимает секунды)."""
    out = {}
    for p in psutil.process_iter(["pid", "ppid", "name", "exe", "create_time"]):
        i = p.info
        name = (i.get("name") or "").lower()
        cmd = ""
        if name in CMD_NAMES:
            try:
                cmd = " ".join(p.cmdline()).lower()
            except Exception:
                cmd = ""
        out[i["pid"]] = {"pid": i["pid"], "ppid": i.get("ppid") or 0, "name": name,
                         "exe": (i.get("exe") or "").lower(), "ct": i.get("create_time") or 0.0, "cmd": cmd, "proc": p}
    return out


def _mine_and_running(d: dict, my_user: str) -> bool:
    """Процесс текущего пользователя и ещё не стоит на паузе."""
    try:
        return d["proc"].username() == my_user and d["proc"].status() != "stopped"
    except Exception:
        return False


def candidates(game_folders=(), extra_keep_pids=()) -> list:
    """Кого можно поставить на паузу: процессы текущего пользователя вне папки Windows, не из списков исключений
    и не запущенные теми, кто в исключениях. Возвращает [{pid, name, ct, mb}]."""
    if not psutil:
        return []
    snap = _snapshot()
    me = os.getpid()
    try:
        my_user = psutil.Process(me).username()
    except Exception:
        return []
    windir = _norm(os.environ.get("WINDIR", r"C:\Windows"))
    folders = tuple(_norm(f) for f in game_folders if f)
    names = KEEP_NAMES + _user_keep()
    user_keep = _user_keep()

    # сам сервер, его предки (скрипт запуска) и всё, что он запустил
    keep = {me, 0, 4} | set(extra_keep_pids)
    pid = me
    for _ in range(8):
        pid = snap.get(pid, {}).get("ppid") or 0
        if not pid or pid in keep or snap.get(pid, {}).get("exe", "").startswith(windir):
            break
        keep.add(pid)

    def named_keep(d):
        exe, name = d["exe"], d["name"]
        if any(n in name for n in names) or any(s in exe for s in KEEP_PATHS) or any(s in exe for s in user_keep):
            return True
        if any(s in d["cmd"] for s in KEEP_CMDLINE):
            return True
        return bool(folders) and any(exe.startswith(f) for f in folders)

    for d in snap.values():
        if named_keep(d):
            keep.add(d["pid"])

    def protected(d):
        """Сам в исключениях или запущен кем-то из исключений (Windows-процессы потомкам защиту не передают)."""
        seen = set()
        cur = d
        while cur and cur["pid"] not in seen:
            if cur["pid"] in keep:
                return True
            seen.add(cur["pid"])
            par = snap.get(cur["ppid"])
            if not par or par["ct"] > cur["ct"] + 1:      # родителя уже нет, а его номер занял кто-то другой
                return False
            cur = par
        return False

    out = []
    for d in snap.values():
        if not d["exe"] or d["exe"].startswith(windir) or protected(d):
            continue
        if not _mine_and_running(d, my_user):
            continue
        try:
            mb = d["proc"].memory_info().rss / 1048576
        except Exception:
            mb = 0.0
        out.append({"pid": d["pid"], "name": d["name"], "ct": d["ct"], "mb": mb})
    return out


def _suspend(pid: int, trim: bool) -> bool:
    h = _k32.OpenProcess(SUSPEND_RESUME | SET_QUOTA | QUERY_LIMITED, False, pid)
    if not h:
        h = _k32.OpenProcess(SUSPEND_RESUME, False, pid)
        trim = False
    if not h:
        return False
    try:
        if _ntdll.NtSuspendProcess(h) != 0:
            return False
        if trim:
            _k32.K32EmptyWorkingSet(h)
        return True
    finally:
        _k32.CloseHandle(h)


def _resume(pid: int) -> bool:
    h = _k32.OpenProcess(SUSPEND_RESUME, False, pid)
    if not h:
        return False
    try:
        return _ntdll.NtResumeProcess(h) == 0
    finally:
        _k32.CloseHandle(h)


def _alive(pid: int, ct: float) -> bool:
    try:
        return abs(psutil.Process(pid).create_time() - ct) < 2
    except Exception:
        return False


def _read_state() -> dict:
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_state() -> list:
    v = _read_state().get("frozen") or []
    return [x for x in v if isinstance(x, dict) and isinstance(x.get("pid"), int)] if isinstance(v, list) else []


def _save_state(frozen: list, **extra):
    """extra: power_prev="<guid>" — запомнить схему питания; power_prev="" — забыть. Без extra схема не меняется."""
    try:
        st = _read_state()
        st.update(frozen=frozen, at=time.time(), **extra)
        if not st.get("power_prev"):
            st.pop("power_prev", None)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f)
        os.replace(tmp, STATE_PATH)
    except OSError:
        pass


# ---------------------------------------------------------------------- схема питания Windows на время игры
POWER_HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"      # «Высокая производительность»
_GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _powercfg(*args) -> str:
    try:
        r = subprocess.run(["powercfg", *args], capture_output=True, timeout=8, creationflags=0x08000000)
        return (r.stdout or b"").decode("cp866", "replace")
    except Exception:
        return ""


def power_boost() -> str:
    """Включить «Высокую производительность». Возвращает прежнюю схему (её потом вернём) или "" — ничего не меняли."""
    m = _GUID.search(_powercfg("/getactivescheme"))
    cur = m.group(0).lower() if m else ""
    if not cur or cur == POWER_HIGH or POWER_HIGH not in _powercfg("/list").lower():
        return ""
    _powercfg("/setactive", POWER_HIGH)
    m = _GUID.search(_powercfg("/getactivescheme"))
    return cur if m and m.group(0).lower() == POWER_HIGH else ""


def power_restore(prev: str) -> bool:
    if not prev or not _GUID.fullmatch(prev):
        return False
    _powercfg("/setactive", prev)
    return True


def thaw_from_state(reason: str = "") -> int:
    """Вернуть всё, что записано в файле состояния (старт сервера после сбоя, аварийная кнопка):
    разморозить программы и вернуть прежнюю схему питания."""
    st = _read_state()
    frozen = _load_state()
    n = 0
    for x in reversed(frozen):
        if _alive(x["pid"], x.get("ct", 0)) and _resume(x["pid"]):
            n += 1
    prev = st.get("power_prev") or ""
    if prev and power_restore(prev):
        print("[Focus] схема питания возвращена" + (f" ({reason})" if reason else ""))
    if frozen or prev:
        _save_state([], power_prev="")
    if frozen:
        print(f"[Focus] разморожено {n} из {len(frozen)}" + (f" ({reason})" if reason else ""))
    return n


def _summary(items: list) -> str:
    by = {}
    for x in items:
        nm = x["name"][:-4] if x["name"].endswith(".exe") else x["name"]
        by[nm] = by.get(nm, 0) + x["mb"]
    top = sorted(by.items(), key=lambda kv: -kv[1])[:8]
    return ", ".join(f"{k} {v:.0f} МБ" for k, v in top)


class GameFocus:
    def __init__(self):
        self.frozen = []            # [{pid, name, ct, mb}] — заморожено нами прямо сейчас
        self.folder = ""            # папка игры, ради которой заморозили (пусто — игровой сессии нет)
        self.grace_until = 0.0      # до этого времени ждём появления процессов игры
        self.paused = False         # игрок ушёл в GameMaster / открыл программу — разморожено до возврата в игру
        self.power_prev = ""        # схема питания, которая была до игры (вернём, когда игра закроется)
        self._fg_hits = 0
        self._lock = threading.RLock()

    def _end_session(self):
        """Игровая сессия кончилась: забыть игру и вернуть прежнюю схему питания."""
        self.folder, self.paused = "", False
        if self.power_prev:
            try:
                power_restore(self.power_prev)
                print("[Focus] схема питания возвращена")
            except Exception as e:
                print(f"[Focus] схема питания: {e}")
            self.power_prev = ""
        _save_state([{"pid": x["pid"], "ct": x["ct"], "name": x["name"]} for x in self.frozen], power_prev="")

    @staticmethod
    def enabled() -> bool:
        try:
            from modules import couch_auto
            return bool(couch_auto.load_settings().get("couch_game_focus", False))
        except Exception:
            return False

    def status(self) -> dict:
        with self._lock:
            return {"enabled": self.enabled(), "active": bool(self.folder), "frozen": len(self.frozen),
                    "freed_mb": int(sum(x["mb"] for x in self.frozen)), "paused": self.paused}

    # ------------------------------------------------------------------ заморозка / разморозка
    def _freeze(self):
        from modules import game_launch
        game = game_launch.game_pids(self.folder) if self.folder else set()
        have = {x["pid"] for x in self.frozen}
        todo = [x for x in candidates([self.folder], extra_keep_pids=game) if x["pid"] not in have]
        if not todo:
            return
        t0 = time.time()
        planned = self.frozen + todo
        _save_state([{"pid": x["pid"], "ct": x["ct"], "name": x["name"]} for x in planned])   # сначала запись, потом пауза
        done = []
        for x in sorted(todo, key=lambda x: -x["mb"]):
            if _suspend(x["pid"], x["mb"] >= MIN_TRIM_MB):
                done.append(x)
        self.frozen += done
        _save_state([{"pid": x["pid"], "ct": x["ct"], "name": x["name"]} for x in self.frozen])
        if done:
            print(f"[Focus] на паузе {len(done)} процессов, игре отдано ~{sum(x['mb'] for x in done):.0f} МБ "
                  f"за {time.time() - t0:.1f} с: {_summary(done)}")

    def _thaw(self, reason: str):
        if not self.frozen:
            return
        n = 0
        for x in reversed(self.frozen):
            if _alive(x["pid"], x["ct"]) and _resume(x["pid"]):
                n += 1
        print(f"[Focus] {reason} — продолжают работу {n} из {len(self.frozen)} процессов")
        self.frozen = []
        _save_state([])

    # ------------------------------------------------------------------ события
    def game_starting(self, folder: str, grace: float = 150.0):
        """Игру запускают (или возвращаются в неё) через GameMaster."""
        if not psutil or not folder or not self.enabled():
            return
        with self._lock:
            self.folder = folder
            self.grace_until = max(self.grace_until, time.time() + grace)
            self.paused = False
            self._fg_hits = 0
            if not self.power_prev:
                try:
                    self.power_prev = power_boost()
                    if self.power_prev:
                        _save_state(_load_state(), power_prev=self.power_prev)
                        print("[Focus] схема питания: «Высокая производительность» на время игры")
                except Exception as e:
                    print(f"[Focus] схема питания: {e}")
            try:
                self._freeze()
            except Exception as e:
                print(f"[Focus] не удалось заморозить: {e}")

    def release(self, reason: str = "по просьбе", keep_session: bool = True):
        """Игрок открыл что-то другое из GameMaster — размораживаем. Вернётся в игру — заморозим снова."""
        with self._lock:
            if not self.folder and not self.frozen:
                return
            self._thaw(reason)
            if keep_session and self.folder:
                self.paused = True
                self._fg_hits = 0
            else:
                self._end_session()

    def tick(self):
        with self._lock:
            if not self.folder:
                return
            from modules import game_launch
            pids = game_launch.game_pids(self.folder)
            now = time.time()
            if pids:
                self.grace_until = max(self.grace_until, now + 20)
            elif now > self.grace_until:
                self._thaw("игра закрыта")
                self._end_session()
                return
            if not self.enabled():
                self._thaw("режим выключен в настройках")
                self._end_session()
                return
            if self.paused and pids:      # вернулся в игру (её окно впереди два замера подряд) — снова замораживаем
                fg = _u32.GetForegroundWindow()
                pid = wintypes.DWORD(0)
                if fg:
                    _u32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
                self._fg_hits = self._fg_hits + 1 if pid.value in pids else 0
                if self._fg_hits >= 2:
                    self.paused = False
                    self._fg_hits = 0
                    self._freeze()

    def run(self):
        while True:
            try:
                self.tick()
            except Exception as e:
                print(f"[Focus] {e}")
            time.sleep(4)

    def start(self):
        try:
            thaw_from_state("после перезапуска сервера")
        except Exception as e:
            print(f"[Focus] {e}")
        threading.Thread(target=self.run, name="game-focus", daemon=True).start()


FOCUS = GameFocus()

if __name__ == "__main__":      # аварийная разморозка: python -m modules.game_focus
    print("разморожено:", thaw_from_state("вручную"))
