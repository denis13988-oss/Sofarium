"""Автоприоритет фильма: пока идёт видео, закачки уступают ему интернет; фильм закрыт / на паузе дольше
STOP_AFTER — всё снова качается на полную (уснул под фильм — к утру всё скачано).

Как понимаем, что идёт фильм:
  * диван (Edge, CDP 127.0.0.1:9223): прямо в вкладках сайтов смотрим <video> — играет ли (в т.ч. стоит
    на подгрузке) и сколько секунд уже загружено вперёд (буфер плеера + докачка наперёд из spatial_nav.js);
  * другие браузеры: у браузера открыт звуковой поток Windows (pycaw).

Что делаем:
  * Steam — лимит «вся скорость − MOVIE_RESERVE» через его собственную настройку download_throttle_rate
    (Кбит/с), на ходу, через служебный вход клиента (CEF 127.0.0.1:8080; включается файлом
    .cef-enable-remote-debugging в папке Steam, работает после перезапуска Steam).
  * Xbox — служба Gaming Services качает мимо «Оптимизации доставки», лимита скорости у неё нет.
    Поэтому её загрузчик (gamingservicesnet.exe) ставится на «стоп-кадр», пока фильму не хватает запаса:
    запас < LOW_AHEAD с (или видео встало) → пауза; запас ≥ HIGH_AHEAD с → Xbox снова качает. Так Xbox
    качает бóльшую часть времени, а фильм рывками набирает себе 7 минут вперёд.
    Делает это задача планировщика «GameMaster XboxLimit» (от SYSTEM, ставится один раз
    tools/setup_xbox_limit.cmd): сервер пишет команду в xbox_limit.txt и запускает задачу; пауза живёт,
    только пока сервер обновляет файл (сервер упал → через 20 с Xbox отпускается сам).
    Для фильма в обычном браузере (запас не виден) — «duty 50»: Xbox половину времени на паузе.
  * EA app так управлять нельзя.

Если сервер упал во время фильма, лимит Steam снимается при следующем запуске (download_priority_state.json).
"""
import base64
import json
import os
import subprocess
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "download_priority_state.json")
XBOX_CMD_FILE = os.path.join(ROOT, "xbox_limit.txt")
XBOX_TASK = "GameMaster XboxLimit"
STEAM_CDP = "http://127.0.0.1:8080"
COUCH_CDP = "http://127.0.0.1:9223"
STEAM_THROTTLE_FIELD = 8012          # CMsgClientSettings.download_throttle_rate (int32, Кбит/с; 0 = без лимита)

BROWSERS = {"msedge.exe", "firefox.exe", "chrome.exe", "opera.exe", "opera_gx.exe", "brave.exe",
            "browser.exe", "vivaldi.exe", "yandex.exe", "arc.exe", "librewolf.exe", "waterfox.exe"}
STEAM_EXE = "steam.exe"
XBOX_EXES = {"gamingservicesnet.exe", "gamingservices.exe"}

TICK = 3.0               # проверка
START_TICKS = 2          # звук в обычном браузере 2 проверки подряд → фильм
STOP_AFTER = 60.0        # видео нигде не идёт столько секунд → всё на полную
LOW_AHEAD = 90.0         # запас фильма меньше (с) → Xbox на паузу
HIGH_AHEAD = 420.0       # запас набран (с) → Xbox снова качает
MAX_SUSPEND = 300.0      # одна пауза Xbox не дольше (с)
XBOX_RERUN = 9.0         # как часто перезапускать задачу (она сама игнорирует повтор, пока работает)
DEFAULT_LINK = 100.0     # Мбит/с, пока не измерили реальную скорость интернета
ACTIVE_MBS = 0.5         # МБ/с записи на диск — значит, качает

_CREATE_NO_WINDOW = 0x08000000

# Что смотрим в каждой вкладке сайта на диване: худший (наименьший) запас среди играющих <video>.
_PROBE_JS = r"""(()=>{let best=null;
for(const v of document.querySelectorAll('video')){
  if(v.ended||v.paused)continue;
  let ahead=0;const t=v.currentTime;
  for(let i=0;i<v.buffered.length;i++){if(v.buffered.start(i)<=t+0.5&&v.buffered.end(i)>t)ahead=v.buffered.end(i)-t;}
  let pf=0;try{const s=window.__gmPFStatus&&window.__gmPFStatus();if(s&&s.length)pf=Math.max(...s.map(x=>x.readyInARow||0));}catch(e){}
  const left=isFinite(v.duration)?v.duration-t:1e9;
  const r={ahead:ahead+pf*6,ready:v.readyState,left};
  if(!best||r.ahead<best.ahead)best=r;}
return best?JSON.stringify(best):'';})()"""


def _cfg():
    try:
        with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _cdp_eval(ws_url: str, expr: str, timeout=3.0, await_promise=False):
    import websocket
    ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
    try:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                            "params": {"expression": expr, "awaitPromise": await_promise, "returnByValue": True}}))
        while True:
            m = json.loads(ws.recv())
            if m.get("id") == 1:
                res = m.get("result", {})
                if res.get("exceptionDetails"):
                    raise RuntimeError(str(res["exceptionDetails"])[:200])
                return res.get("result", {}).get("value")
    finally:
        ws.close()


def _cdp_targets(base: str, timeout=2.0):
    import urllib.request
    with urllib.request.urlopen(base + "/json/list", timeout=timeout) as r:
        return json.load(r)


# ---------------- Steam ----------------

def steam_dir():
    try:
        import psutil
        for p in psutil.process_iter(["name", "exe"]):
            if (p.info["name"] or "").lower() == STEAM_EXE and p.info["exe"]:
                return os.path.dirname(p.info["exe"])
    except Exception:
        pass
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            return os.path.normpath(winreg.QueryValueEx(k, "SteamPath")[0])
    except Exception:
        return None


def ensure_steam_debug_flag() -> bool:
    """True, если файл уже был. Создаёт его (заработает после перезапуска Steam)."""
    d = steam_dir()
    if not d:
        return False
    f = os.path.join(d, ".cef-enable-remote-debugging")
    if os.path.exists(f):
        return True
    try:
        open(f, "w").close()
        print("[Приоритет] Включил управление лимитом Steam — заработает после перезапуска Steam")
    except Exception as e:
        print(f"[Приоритет] Не удалось создать {f}: {e}")
    return False


def steam_set_limit(mbps: float) -> bool:
    kbps = max(0, int(round(mbps * 1000)))
    b64 = base64.b64encode(_varint(STEAM_THROTTLE_FIELD << 3) + _varint(kbps)).decode()
    try:
        t = next((t for t in _cdp_targets(STEAM_CDP, 4)
                  if t.get("title") == "SharedJSContext" and t.get("webSocketDebuggerUrl")), None)
        if not t:
            raise RuntimeError("нет SharedJSContext")
        _cdp_eval(t["webSocketDebuggerUrl"],
                  f"(async()=>{{await SteamClient.Settings.SetSetting('{b64}');return 1}})()", 4, True)
        return True
    except Exception as e:
        print(f"[Приоритет] Steam: лимит не поставлен ({e})")
        return False


# ---------------- Xbox (задача планировщика от SYSTEM) ----------------

def xbox_task_installed() -> bool:
    try:
        r = subprocess.run(["schtasks", "/query", "/tn", XBOX_TASK], capture_output=True,
                           creationflags=_CREATE_NO_WINDOW, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def xbox_command(cmd: str, run=True) -> bool:
    """cmd: off | suspend | duty N | qos K | dl M. run=False — только подтвердить (обновить файл)."""
    try:
        with open(XBOX_CMD_FILE, "w", encoding="ascii") as f:
            f.write(cmd)
        if not run:
            return True
        r = subprocess.run(["schtasks", "/run", "/tn", XBOX_TASK], capture_output=True,
                           creationflags=_CREATE_NO_WINDOW, timeout=10)
        if r.returncode != 0:
            print(f"[Приоритет] Xbox: задача не запустилась ({(r.stderr or r.stdout).decode('cp866', 'replace').strip()})")
            return False
        return True
    except Exception as e:
        print(f"[Приоритет] Xbox: {e}")
        return False


# ---------------- наблюдение ----------------

class _Rates:
    """Скорость записи на диск у лаунчеров (кто сейчас качает) и общий входящий трафик."""

    def __init__(self):
        self.prev = {}
        self.prev_net = None

    def sample(self):
        import psutil
        now = time.time()
        disk = {"steam": 0.0, "xbox": 0.0}
        cur = {}
        for p in psutil.process_iter(["name"]):
            n = (p.info["name"] or "").lower()
            key = "steam" if n == STEAM_EXE else "xbox" if n in XBOX_EXES else None
            if not key:
                continue
            try:
                cur[p.pid] = (key, p.io_counters().write_bytes, now)
            except Exception:
                continue
        for pid, (key, wb, t) in cur.items():
            old = self.prev.get(pid)
            if old and t > old[2]:
                disk[key] += max(0, wb - old[1]) / (t - old[2]) / 1e6
        self.prev = cur
        net = None
        rx = psutil.net_io_counters().bytes_recv
        if self.prev_net and now > self.prev_net[1]:
            net = max(0, rx - self.prev_net[0]) * 8 / (now - self.prev_net[1]) / 1e6
        self.prev_net = (rx, now)
        return disk, net


def couch_videos():
    """Играющие видео во вкладках сайтов дивана: [{ahead, ready, left}] (пусто — ничего не играет)."""
    out = []
    try:
        targets = _cdp_targets(COUCH_CDP, 1.5)
    except Exception:
        return out
    for t in targets:
        if t.get("type") not in ("page", "iframe") or not t.get("webSocketDebuggerUrl"):
            continue
        u = t.get("url", "")
        if not u.startswith("http") or "localhost:5050" in u or "127.0.0.1:5050" in u:
            continue
        try:
            v = _cdp_eval(t["webSocketDebuggerUrl"], _PROBE_JS, 2.0)
            if v:
                out.append(json.loads(v))
        except Exception:
            continue
    return out


_couch_pids = {"at": 0.0, "pids": set()}


def _is_couch_process(pid: int) -> bool:
    """Процесс принадлежит браузеру дивана (Edge с профилем couch_profile)?"""
    import psutil
    now = time.time()
    if now - _couch_pids["at"] > 30:
        pids = set()
        for p in psutil.process_iter(["name", "cmdline"]):
            try:
                if (p.info["name"] or "").lower() == "msedge.exe" and "couch_profile" in " ".join(p.info["cmdline"] or []):
                    pids.add(p.pid)
            except Exception:
                continue
        _couch_pids.update(at=now, pids=pids)
    return pid in _couch_pids["pids"]


def _browser_audio():
    """(звуковой поток открыт в обычном браузере, где-то в браузере сейчас есть звук)"""
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    other_active = loud = False
    for s in AudioUtilities.GetAllSessions():
        try:
            if not s.Process or s.Process.name().lower() not in BROWSERS or s.State != 1:
                continue
            if s._ctl.QueryInterface(IAudioMeterInformation).GetPeakValue() > 0.003:
                loud = True
            if not _is_couch_process(s.Process.pid):
                other_active = True
        except Exception:
            continue
    return other_active, loud


class DownloadPriority:
    def __init__(self):
        c = _cfg()
        self.reserve = float(c.get("movie_reserve_mbps", 25))
        self.steam_normal = float(c.get("steam_normal_limit_mbps", 0))
        # По умолчанию выключено: функция включает у Steam служебный вход (файл .cef-enable-remote-debugging в его папке)
        # и управляет его лимитом скорости — на чужом компьютере так делать без спроса нельзя.
        # Включить: config.json → "movie_priority": true.
        self.enabled = bool(c.get("movie_priority", False))
        self.state = self._load()
        self.link = float(self.state.get("link_mbps") or DEFAULT_LINK)
        self.net_hist = []
        self.movie = False
        self.audio_ticks = 0
        self.last_movie = 0.0
        self.steam_applied = None
        self.steam_retry_at = 0.0
        self.xbox_cmd = "off"
        self.xbox_since = 0.0
        self.xbox_last_run = 0.0
        self.xbox_ok = False
        self.disk = {"steam": 0.0, "xbox": 0.0}
        self.videos = []

    def _load(self):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save(self):
        try:
            self.state["link_mbps"] = round(self.link, 1)
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(self.state, f)
        except Exception:
            pass

    def start(self):
        if not self.enabled:
            print("[Приоритет] Выключен в config.json (movie_priority=false)")
            return
        threading.Thread(target=self._run, name="download-priority", daemon=True).start()

    # --- Steam ---
    def _steam(self, mbps):
        if self.steam_applied is not None and (mbps == self.steam_applied or (
                mbps and self.steam_applied and abs(mbps - self.steam_applied) / self.steam_applied < 0.15)):
            return
        if time.time() < self.steam_retry_at:          # Steam не запущен — не долбим каждые 3 с
            return
        if self.steam_applied is None and not mbps:
            # первый проход, фильма нет: лимит Steam не трогаем (раньше здесь сбрасывался в «без лимита»
            # даже тот, что человек выставил себе сам). После сбоя посреди фильма лимит снимает _recover().
            self.steam_applied = 0
            return
        if steam_set_limit(mbps if mbps else self.steam_normal):
            self.steam_applied = mbps
            print(f"[Приоритет] Steam: {'без лимита' if not mbps else f'{mbps:.0f} Мбит/с'}")
        else:
            self.steam_retry_at = time.time() + 60

    # --- Xbox ---
    def _xbox(self, cmd, why=""):
        now = time.time()
        if not self.xbox_ok:
            return
        if cmd != self.xbox_cmd:
            if xbox_command(cmd):
                if cmd == "suspend" or self.xbox_cmd == "suspend" or cmd.startswith("duty") or self.xbox_cmd.startswith("duty"):
                    print(f"[Приоритет] Xbox: {'пауза' if cmd == 'suspend' else 'притормозил' if cmd.startswith('duty') else 'качает'}{why}")
                self.xbox_cmd, self.xbox_since, self.xbox_last_run = cmd, now, now
            return
        if cmd in ("suspend",) or cmd.startswith("duty"):
            # подтверждаем каждые TICK; задачу перезапускаем (после её 15-минутного лимита она завершается)
            run = now - self.xbox_last_run > XBOX_RERUN
            xbox_command(cmd, run=run)
            if run:
                self.xbox_last_run = now

    def _xbox_plan(self, now):
        if not self.movie:
            return "off", ""
        if self.videos:                                  # фильм на диване — знаем его запас
            v = min(self.videos, key=lambda x: x["ahead"])
            full = min(HIGH_AHEAD, max(0.0, v["left"] - 5))
            starving = v["ahead"] < LOW_AHEAD or v["ready"] < 3
            if self.xbox_cmd == "suspend":
                if v["ahead"] >= full or now - self.xbox_since > MAX_SUSPEND:
                    return "off", f" (запас фильма {v['ahead']:.0f} с)"
                return "suspend", ""
            if starving and v["ahead"] < full:
                return "suspend", f" (запас фильма {v['ahead']:.0f} с)"
            return "off", f" (запас фильма {v['ahead']:.0f} с)"
        return "duty 50", " (фильм в обычном браузере)"

    def _recover(self):
        """Прошлый запуск оборвался с включённым лимитом Steam — снять."""
        if self.xbox_ok:
            xbox_command("off")
        if not self.state.get("limited"):
            return
        print("[Приоритет] Прошлый запуск остался с лимитами — снимаю")
        for _ in range(20):                         # Steam мог ещё не запуститься
            if steam_set_limit(self.steam_normal):
                break
            time.sleep(15)
        self.state["limited"] = False
        self._save()

    def _run(self):
        import comtypes
        comtypes.CoInitialize()
        ensure_steam_debug_flag()
        self.xbox_ok = xbox_task_installed()
        if not self.xbox_ok:
            print("[Приоритет] Xbox: задача не установлена (tools/setup_xbox_limit.cmd) — Xbox не трогаю")
        print(f"[Приоритет] Включён: пока идёт видео, фильму {self.reserve:.0f} Мбит/с, Xbox уступает, пока фильм набирает запас")
        rates = _Rates()
        self._recover()
        while True:
            time.sleep(TICK)
            try:
                now = time.time()
                self.disk, net = rates.sample()
                if net is not None and not self.movie:
                    self.net_hist.append((now, net))
                    self.net_hist = [x for x in self.net_hist if now - x[0] < 3600]
                    peak = max(x[1] for x in self.net_hist)
                    if peak > max(20.0, self.link):
                        self.link = peak
                        self._save()
                self.videos = couch_videos()
                try:
                    other_active, loud = _browser_audio()
                except Exception:
                    other_active = loud = False
                self.audio_ticks = self.audio_ticks + 1 if (other_active or loud) else 0
                playing = bool(self.videos) or self.audio_ticks >= START_TICKS
                if playing:
                    self.last_movie = now
                    if not self.movie:
                        self.movie = True
                        self.state["limited"] = True
                        self._save()
                        print(f"[Приоритет] Идёт фильм — фильму {self.reserve:.0f} Мбит/с из ~{self.link:.0f}")
                elif self.movie and now - self.last_movie > STOP_AFTER:
                    self.movie = False
                    self.state["limited"] = False
                    self._save()
                    print("[Приоритет] Фильм закончился — закачки на полную")
                self._steam(max(5.0, self.link - self.reserve) if self.movie else 0)
                cmd, why = self._xbox_plan(now)
                self._xbox(cmd, why)
            except Exception as e:
                print(f"[Приоритет] Ошибка: {e}")
                time.sleep(10)

    def status(self):
        return {"movie": self.movie, "link_mbps": round(self.link), "reserve_mbps": self.reserve,
                "steam_limit": self.steam_applied, "xbox": self.xbox_cmd, "videos": self.videos,
                "disk_MBps": {k: round(v, 1) for k, v in self.disk.items()}, "xbox_task": self.xbox_ok}
