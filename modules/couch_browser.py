"""
«Диванный браузер»: YouTube и свои сайты на весь экран с управлением стрелками (геймпадом).

Работает поверх того же Edge, что и диванный экран (отдельный профиль GameMaster), через протокол
отладки Chrome (CDP) — только на 127.0.0.1:
  • YouTube открывается в TV-версии (youtube.com/tv) — GameMaster представляется телевизором;
  • на остальных сайтах в каждую страницу встраивается web/spatial_nav.js
    (рамка прыгает по карточкам стрелками, Enter — открыть, Esc — назад);
  • окно сразу на весь экран.
"""
import asyncio
import json
import os
import re
from urllib.parse import urlsplit, urlunsplit, quote

from modules import appconfig, i18n

import aiohttp



def _redirects() -> list:
    """Личная настройка config.json → "site_redirects": [["регулярка имени узла", "на какой узел"]] — если сайт переехал.
    По умолчанию пусто."""
    out = []
    for it in appconfig.read().get("site_redirects") or []:
        try:
            out.append((re.compile(it[0], re.I), str(it[1])))
        except (re.error, TypeError, IndexError, KeyError):
            continue
    return out


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAV_JS_PATH = os.path.join(ROOT_DIR, "web", "spatial_nav.js")
CDP_PORT = 9223
CDP_HTTP = f"http://127.0.0.1:{CDP_PORT}"
# Так YouTube отдаёт свой телевизионный интерфейс (как на Smart TV)
TV_UA = ("Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.5) AppleWebKit/537.36 (KHTML, like Gecko) "
         "85.0.4183.93/6.5 TV Safari/537.36")

SITES = {
    "youtube": {"url": "https://www.youtube.com/tv?hl=ru", "tv": True},
}


# Меню GameMaster на каждом сайте — по кнопке RT на геймпаде (GameMaster зовёт window.__gmMenu.toggle()).
# Панель снизу: «В главное меню» (закрыть сайт) · «Свернуть» (сайт остаётся, видео на паузе) ·
# «Управление» (какая кнопка что делает) · «Продолжить». Пока меню открыто, стрелки/Enter/Esc — только ему.
# Действия → window.__gmHome('menu' | 'minimize') (привязка CDP) → GameMaster показывает диван.
# Без innerHTML: YouTube включает Trusted Types и запрещает вставку HTML строкой.
PILL_JS = r"""
(function () {
  if (window.top !== window || window.__gmMenu || location.port === '5050') return;   // не на самом диване
  var yt = /youtube\.com\/tv/.test(location.href);
  var FONT = 'Segoe UI Variable Display,Segoe UI,Arial,sans-serif';
  function bind(why) { try { if (window.__gmHome) window.__gmHome(why); } catch (e) {} }
  function E(tag, css, text) { var e = document.createElement(tag); e.style.cssText = 'all:initial;box-sizing:border-box;font-family:' + FONT + ';' + (css || ''); if (text != null) e.textContent = text; return e; }
  function pauseMedia() { try { document.querySelectorAll('video,audio').forEach(function (m) { m.pause(); }); } catch (e) {} }

  // звуки меню — те же, что на экране GameMaster (синтез Web Audio, без файлов)
  var SFX = (function () {
    var ctx = null, out = null;
    function tone(f, t0, dur, type, vol, to) {
      var o = ctx.createOscillator(), g = ctx.createGain();
      o.type = type || 'sine'; o.frequency.setValueAtTime(f, t0);
      if (to) o.frequency.exponentialRampToValueAtTime(to, t0 + dur);
      g.gain.setValueAtTime(0.0001, t0); g.gain.exponentialRampToValueAtTime(vol || 0.3, t0 + 0.004);
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
      o.connect(g); g.connect(out); o.start(t0); o.stop(t0 + dur + 0.03);
    }
    var S = {
      move: function (t) { tone(2300, t, 0.04, 'triangle', 0.32, 1750); tone(4600, t, 0.022, 'sine', 0.07); },
      bump: function (t) { tone(210, t, 0.07, 'sine', 0.28, 150); },
      select: function (t) { tone(880, t, 0.09, 'triangle', 0.42); tone(1320, t + 0.05, 0.16, 'sine', 0.34); },
      back: function (t) { tone(1180, t, 0.06, 'triangle', 0.34); tone(760, t + 0.045, 0.12, 'sine', 0.28); },
      open: function (t) { tone(660, t, 0.1, 'sine', 0.3); tone(990, t + 0.05, 0.16, 'sine', 0.26); }
    };
    return function (name) {
      try {
        if (!ctx) { ctx = new (window.AudioContext || window.webkitAudioContext)(); out = ctx.createGain(); out.gain.value = 0.22; out.connect(ctx.destination); }
        if (ctx.state === 'suspended') ctx.resume();
        S[name](ctx.currentTime + 0.005);
      } catch (e) {}
    };
  })();

  var root = null, panel = null, helpBox = null, musicRow = null, mTrack = null, mSub = null, mEq = null, mPP = null;
  var rows = [[], []], r = 1, c = 0, open = false, helpOn = false, leaving = false, music = null;
  var ITEMS = [
    ['🏠', 'В главное меню', 'Закрыть и вернуться в GameMaster', 'home'],
    ['⏸', 'Свернуть', 'В GameMaster, сайт останется открытым', 'min'],
    ['🎮', 'Управление', 'Какая кнопка что делает', 'help'],
    ['▶', 'Продолжить', 'Закрыть это меню', 'close']
  ];
  var HELP = yt ? [
    ['✚ / стик', 'Выбор'], ['A', 'Открыть'], ['B', 'Назад · держать — в GameMaster'], ['RT', 'Это меню'],
    ['≡ Start', 'Пауза видео'], ['LB / RB', 'Трек Spotify назад / вперёд'], ['LB+RB+Start', 'Держать 1 с — это же меню'],
    ['Поиск', 'Клавиатура YouTube на экране']
  ] : [
    ['✚ Крестовина', 'Выбор — голубая рамка'], ['A', 'Выбрать (это ЛКМ)'], ['B', 'Назад · держать — в GameMaster'],
    ['Левый стик', 'Курсор: A — ЛКМ, B — ПКМ'], ['Правый стик', 'Прокрутка'], ['RT', 'Это меню'],
    ['X', 'Назад'], ['≡ Start', 'Пауза видео · Y — весь экран'], ['LB / RB', 'Трек Spotify назад / вперёд'],
    ['A на поиске', 'Экранная клавиатура'], ['LB+RB+Start', 'Держать 1 с — это же меню']
  ];

  function card(css) {
    return E('div', 'display:flex;align-items:center;justify-content:center;border-radius:20px;cursor:pointer;color:#f2f6ff;' +
      'background:rgba(14,22,38,.94);border:3px solid rgba(255,255,255,.14);transition:transform .14s,border-color .14s,box-shadow .14s;' + (css || ''));
  }
  function build() {
    if (root && document.documentElement.contains(root)) return;
    root = E('div', 'position:fixed;inset:0;z-index:2147483647;display:none;opacity:0;transition:opacity .18s;' +
      'background:linear-gradient(180deg,rgba(2,4,10,.1) 0%,rgba(2,4,10,.5) 50%,rgba(2,4,10,.93) 100%)');
    panel = E('div', 'position:absolute;left:50%;bottom:2.5vh;transform:translate(-50%,30px);transition:transform .22s cubic-bezier(.2,.8,.2,1.1);' +
      'display:flex;flex-direction:column;align-items:center;gap:14px;width:min(1100px,92vw)');
    var brand = E('div', 'color:#1a9fff;font-weight:800;font-size:15px;letter-spacing:5px', 'GAMEMASTER');

    // ---- музыка (Spotify): что играет + ⏮ ⏯ ⏭
    musicRow = E('div', 'display:none;align-items:center;gap:14px;width:100%;padding:12px 14px 12px 18px;border-radius:22px;' +
      'background:linear-gradient(90deg,rgba(30,215,96,.22),rgba(14,22,38,.94) 55%);border:2px solid rgba(30,215,96,.45)');
    mEq = E('div', 'flex:none;width:52px;height:52px;border-radius:50%;background:#1ed760;display:flex;align-items:center;justify-content:center;font-size:26px;color:#06170c', '♫');
    var mt = E('div', 'flex:1;min-width:0;display:flex;flex-direction:column;gap:3px');
    mTrack = E('div', 'color:#fff;font-weight:800;font-size:22px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis');
    mSub = E('div', 'color:#b7f5cf;font-size:16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis');
    mt.appendChild(mTrack); mt.appendChild(mSub);
    musicRow.appendChild(mEq); musicRow.appendChild(mt);
    rows[0] = [['⏮', 'prev'], ['⏯', 'playpause'], ['⏭', 'next']].map(function (m, i) {
      var b = card('flex:none;width:76px;height:64px;font-size:30px;');
      b.textContent = m[0]; b.__act = 'music:' + m[1];
      if (m[1] === 'playpause') mPP = b;
      b.addEventListener('mouseenter', function () { select(0, i); });
      b.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); select(0, i); press(); }, true);
      musicRow.appendChild(b);
      return b;
    });

    // ---- действия
    var row = E('div', 'display:flex;gap:16px;justify-content:center;width:100%');
    rows[1] = ITEMS.map(function (it, i) {
      var b = card('flex:1;flex-direction:column;gap:6px;padding:18px 12px;');
      b.appendChild(E('div', 'font-size:32px;line-height:1', it[0]));
      b.appendChild(E('div', 'font-size:21px;font-weight:800;color:#f2f6ff', it[1]));
      b.appendChild(E('div', 'font-size:14px;color:#8ea3c2;text-align:center', it[2]));
      b.__act = it[3];
      b.addEventListener('mouseenter', function () { select(1, i); });
      b.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); select(1, i); press(); }, true);
      row.appendChild(b);
      return b;
    });
    var hint = E('div', 'color:#c9d6e8;font-size:16px;font-weight:600;white-space:pre',
      '✚  выбрать   ·   A  выбрать   ·   LB / RB  трек   ·   B / RT  закрыть меню');
    helpBox = E('div', 'display:none;width:100%;padding:20px 26px;border-radius:20px;background:rgba(14,22,38,.96);' +
      'border:2px solid rgba(255,255,255,.14);grid-template-columns:1fr 1fr;gap:9px 30px');
    HELP.forEach(function (h) {
      var x = E('div', 'display:flex;align-items:center;gap:14px');
      x.appendChild(E('span', 'min-width:150px;text-align:center;padding:5px 12px;border-radius:10px;background:rgba(255,255,255,.12);color:#fff;font-weight:800;font-size:17px', h[0]));
      x.appendChild(E('span', 'color:#dbe6f5;font-size:18px', h[1]));
      helpBox.appendChild(x);
    });
    panel.appendChild(brand); panel.appendChild(helpBox); panel.appendChild(musicRow); panel.appendChild(row); panel.appendChild(hint);
    root.appendChild(panel);
    document.documentElement.appendChild(root);
    paintMusic();
  }
  function paintMusic() {
    if (!musicRow) return;
    var on = !!(music && music.running);
    musicRow.style.display = on ? 'flex' : 'none';
    if (!on) { if (r === 0) { r = 1; c = 0; } select(r, c); return; }
    mTrack.textContent = music.track || 'Spotify';
    mSub.textContent = (music.playing ? '▶ Играет' : '⏸ Пауза') + (music.artist ? ' · ' + music.artist : '');
    mEq.style.background = music.playing ? '#1ed760' : '#3a4558';
    mPP.textContent = music.playing ? '⏸' : '▶';
    select(r, c);
  }
  function musicOn() { return musicRow && musicRow.style.display !== 'none'; }
  function select(row, col) {
    if (row === 0 && !musicOn()) row = 1;
    r = row; c = Math.max(0, Math.min(col, rows[r].length - 1));
    [0, 1].forEach(function (k) {
      rows[k].forEach(function (b, j) {
        var on = k === r && j === c;
        b.style.transform = on ? 'scale(1.06)' : 'scale(1)';
        b.style.borderColor = on ? '#ffffff' : 'rgba(255,255,255,.14)';
        b.style.boxShadow = on ? '0 0 0 4px rgba(255,255,255,.08),0 16px 50px -10px ' + (k === 0 ? 'rgba(30,215,96,.8)' : 'rgba(26,159,255,.8)') : 'none';
      });
    });
  }
  function show(m) {
    if (leaving) return;
    if (m !== undefined) music = m;
    build(); paintMusic();
    open = true; helpOn = false; helpBox.style.display = 'none';
    // фокус из плеера (iframe) — к нам, иначе кнопки геймпада не дойдут до меню
    try { var a = document.activeElement; if (a && a.tagName === 'IFRAME') a.blur(); window.focus(); } catch (e) {}
    root.style.display = 'block'; SFX('open');
    requestAnimationFrame(function () { root.style.opacity = '1'; panel.style.transform = 'translate(-50%,0)'; });
    select(1, 0);
  }
  function hide() {
    if (!root) return;
    if (open) SFX('back');
    open = false;
    root.style.opacity = '0'; panel.style.transform = 'translate(-50%,30px)';
    setTimeout(function () { if (!open) root.style.display = 'none'; }, 200);
  }
  function leave(kind) {
    // «Возвращаюсь в меню…» — чтобы было видно, что нажатие сработало
    leaving = true; open = false; pauseMedia();
    build();
    while (root.firstChild) root.removeChild(root.firstChild);
    root.style.background = '#05080f'; root.style.display = 'flex'; root.style.opacity = '1';
    root.style.alignItems = 'center'; root.style.justifyContent = 'center'; root.style.flexDirection = 'column'; root.style.gap = '22px';
    root.appendChild(E('div', 'color:#1a9fff;font-weight:800;font-size:16px;letter-spacing:5px', 'GAMEMASTER'));
    root.appendChild(E('div', 'color:#f2f6ff;font-weight:800;font-size:44px', kind === 'min' ? 'Сворачиваю…' : 'Возвращаюсь в меню…'));
    setTimeout(function () { bind(kind === 'min' ? 'minimize' : 'menu'); }, 220);
    if (kind === 'min') setTimeout(function () {   // сайт остался открытым — убираем заставку к возвращению
      leaving = false; root.remove(); root = null; musicRow = null;
    }, 1500);
  }
  function press() {
    var k = rows[r][c].__act;
    if (k !== 'close') SFX('select');
    if (k.indexOf('music:') === 0) bind(k);
    else if (k === 'home') leave('home');
    else if (k === 'min') leave('min');
    else if (k === 'help') { helpOn = !helpOn; helpBox.style.display = helpOn ? 'grid' : 'none'; }
    else hide();
  }
  window.__gmGoHome = function () { leave('home'); };
  window.__gmMenu = {
    toggle: function (m) { if (open) hide(); else show(m); return open; },
    open: show, close: hide, isOpen: function () { return open; },
    setMusic: function (m) { music = m; paintMusic(); }
  };

  function onKey(e) {
    if (!open && !leaving) return;
    e.preventDefault(); e.stopImmediatePropagation();
    if (e.type !== 'keydown' || leaving) return;
    var k = e.key;
    if (k === 'ArrowLeft') { select(r, (c - 1 + rows[r].length) % rows[r].length); SFX('move'); }
    else if (k === 'ArrowRight') { select(r, (c + 1) % rows[r].length); SFX('move'); }
    else if (k === 'ArrowUp') { if (r === 1 && musicOn()) { select(0, 1); SFX('move'); } else SFX('bump'); }
    else if (k === 'ArrowDown') { if (r === 0) { select(1, 0); SFX('move'); } else SFX('bump'); }
    else if (k === 'Enter' || k === ' ') press();
    else if (k === 'Escape' || k === 'Backspace' || k === 'F13') { if (helpOn) { helpOn = false; helpBox.style.display = 'none'; } else hide(); }
  }
  ['keydown', 'keyup', 'keypress'].forEach(function (t) { window.addEventListener(t, onKey, true); });
})();
"""


def _music_status():
    try:
        from modules import spotify
        return spotify.status()
    except Exception:
        return None


def _screen_dip():
    """Размер экрана в «логических» пикселях (как их видит браузер при текущем масштабе Windows)."""
    try:
        import ctypes
        u = ctypes.windll.user32
        return u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    except Exception:
        return 1280, 720


def _nav_js() -> str:
    try:
        with open(NAV_JS_PATH, "r", encoding="utf-8") as f:
            return i18n.tr_js(f.read()).replace("@GM_LANG@", i18n.lang()).replace(
                "'@GM_REDIRECTS@'", json.dumps([[r.pattern, h] for r, h in _redirects()]))
    except OSError:
        return ""


def _pill_js() -> str:
    return i18n.tr_js(PILL_JS)


def _prefetch_js() -> str:
    """Только «докачка наперёд» из начала spatial_nav.js — для встроенных плееров."""
    js = _nav_js()
    a, b = js.find("/*GM-PREFETCH-START*/"), js.find("/*GM-PREFETCH-END*/")
    return js[a:b] if a >= 0 and b > a else ""


class CouchBrowser:
    def __init__(self):
        self.ws = None
        self.session = None
        self._id = 0
        self._pending = {}
        self._sessions = {}       # sessionId -> {"targetId", "url", "tv"}
        self._tv_targets = set()  # targetId, которым нужна TV-версия
        self._reader = None
        self._lock = asyncio.Lock()
        self.on_home = None       # вызывается (в потоке) после закрытия сайта: вывести диван вперёд

    # ------------------------------------------------------------------ подключение

    async def available(self) -> bool:
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(CDP_HTTP + "/json/version", timeout=aiohttp.ClientTimeout(total=1.5)) as r:
                    return r.status == 200
        except Exception:
            return False

    async def connect(self) -> bool:
        async with self._lock:
            if self.ws and not self.ws.closed:
                return True
            try:
                if not self.session or self.session.closed:
                    self.session = aiohttp.ClientSession()
                async with self.session.get(CDP_HTTP + "/json/version", timeout=aiohttp.ClientTimeout(total=2)) as r:
                    info = await r.json()
                self.ws = await self.session.ws_connect(info["webSocketDebuggerUrl"], max_msg_size=0, heartbeat=20)
            except Exception as e:
                print(f"[CouchBrowser] Нет связи с браузером: {e}")
                self.ws = None
                return False
            self._reader = asyncio.create_task(self._read_loop())
            await self.call("Target.setDiscoverTargets", {"discover": True})
            # новые вкладки автоматически «на паузе», пока мы не встроим навигацию / TV-режим
            await self.call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True})
            # уже открытые страницы
            res = await self.call("Target.getTargets")
            for t in (res or {}).get("targetInfos", []):
                if t.get("type") == "page" and not t.get("attached"):
                    await self.call("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True})
            print("[CouchBrowser] Подключён к диванному браузеру")
            return True

    async def call(self, method, params=None, session_id=None, timeout=10):
        ws = self.ws   # своя ссылка: читатель может обнулить self.ws в любой момент
        if not ws or ws.closed:
            return None
        self._id += 1
        mid = self._id
        msg = {"id": mid, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        try:
            await ws.send_str(json.dumps(msg))
            return await asyncio.wait_for(fut, timeout)
        except Exception:
            return None
        except asyncio.TimeoutError:
            return None
        finally:
            self._pending.pop(mid, None)

    async def _read_loop(self):
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(msg.data)
                if "id" in data:
                    fut = self._pending.get(data["id"])
                    if fut and not fut.done():
                        fut.set_result(data.get("result"))
                    continue
                method = data.get("method")
                p = data.get("params", {})
                if method == "Target.attachedToTarget":
                    asyncio.create_task(self._setup_page(p["sessionId"], p["targetInfo"], p.get("waitingForDebugger")))
                elif method == "Target.detachedFromTarget":
                    self._sessions.pop(p.get("sessionId"), None)
                elif method == "Fetch.requestPaused":
                    asyncio.create_task(self._redirect_mirror(data.get("sessionId"), p))
                elif method == "Runtime.bindingCalled" and p.get("name") == "__gmHome":
                    s = self._sessions.get(data.get("sessionId"))
                    if s:
                        why = p.get("payload")
                        if why and why.startswith("music:"):
                            asyncio.create_task(self._music(why[6:]))
                        elif why == "minimize":
                            print("[CouchBrowser] Меню: «Свернуть» — сайт остаётся, показываю диван")
                            asyncio.create_task(self.minimize())
                        else:
                            print(f"[CouchBrowser] Меню сайта ({why}) — закрываю сайт, возвращаю диван")
                            asyncio.create_task(self.go_home(s["targetId"]))
        except Exception as e:
            print(f"[CouchBrowser] Соединение с браузером закрыто: {e}")
        finally:
            self.ws = None
            # браузер перезапустили/закрыли: ждущие ответа вызовы — сразу «нет ответа», вкладки — забыть
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_result(None)
            self._pending.clear()
            self._sessions.clear()

    async def _setup_page(self, sid, info, waiting):
        """Готовим каждую вкладку: TV-режим для YouTube, навигация «по квадратикам» для остальных."""
        try:
            if info.get("type") == "iframe":
                # плеер с другого сайта внутри страницы — только докачка наперёд
                try:
                    pf = _prefetch_js()
                    if pf:
                        await self.call("Page.enable", session_id=sid, timeout=3)
                        await self.call("Page.addScriptToEvaluateOnNewDocument", {"source": pf}, session_id=sid, timeout=3)
                        if not waiting:
                            await self.call("Runtime.evaluate", {"expression": pf}, session_id=sid, timeout=3)
                    await self.call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                                            "flatten": True}, session_id=sid, timeout=3)
                finally:
                    if waiting:
                        await self.call("Runtime.runIfWaitingForDebugger", session_id=sid, timeout=3)
                return
            if info.get("type") != "page":
                if waiting:
                    await self.call("Runtime.runIfWaitingForDebugger", session_id=sid)
                return
            url = info.get("url", "")
            if "localhost:5050/couch" in url or "127.0.0.1:5050/couch" in url:
                await self.call("Runtime.runIfWaitingForDebugger", session_id=sid)
                return
            tv = info["targetId"] in self._tv_targets or "youtube.com/tv" in url
            self._sessions[sid] = {"targetId": info["targetId"], "tv": tv}
            await self.call("Page.enable", session_id=sid)
            if tv:
                await self.call("Network.setUserAgentOverride", {"userAgent": TV_UA, "acceptLanguage": f"{i18n.locale()},{i18n.lang()}"}, session_id=sid)
            # window.__gmHome('...') из страницы → событие Runtime.bindingCalled → закрыть сайт, вернуть диван
            await self.call("Runtime.enable", session_id=sid)
            await self.call("Runtime.addBinding", {"name": "__gmHome"}, session_id=sid)
            await self.call("Page.addScriptToEvaluateOnNewDocument", {"source": _pill_js()}, session_id=sid)
            if not waiting:
                await self.call("Runtime.evaluate", {"expression": _pill_js()}, session_id=sid)
            if not tv and _redirects():
                await self.call("Fetch.enable", {"patterns": [{"urlPattern": "http*://*/*", "resourceType": "Document"}]}, session_id=sid)
            js = _nav_js()
            if js:
                # YouTube TV сам управляется стрелками — наша навигация там не нужна
                # (и не на самом диванном экране — его окно тоже может попасть сюда при перезапуске)
                guard = "if (!/youtube\\.com\\/tv/.test(location.href) && location.port !== '5050') {" + js + "}"
                await self.call("Page.addScriptToEvaluateOnNewDocument", {"source": guard}, session_id=sid)
                if not waiting:
                    await self.call("Runtime.evaluate", {"expression": guard}, session_id=sid)
            if not tv:
                # встроенные окна с других сайтов — тоже подключаемся (см. type == "iframe")
                await self.call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                                        "flatten": True}, session_id=sid)
            if waiting:
                await self.call("Runtime.runIfWaitingForDebugger", session_id=sid)
        except Exception as e:
            print(f"[CouchBrowser] Настройка вкладки: {e}")

    # ------------------------------------------------------------------ действия

    async def open_site(self, key: str, url: str = "") -> bool:
        site = {"url": url, "tv": False} if url else SITES.get(key)      # url — свой сайт из панели
        if site and key == "youtube" and not url:
            site = dict(site, url=site["url"].replace("hl=ru", "hl=" + i18n.lang()))
        if not site or not await self.connect():
            return False
        # Сайт уже открыт — не плодим окна, просто выводим существующее вперёд
        existing = await self.call("Target.getTargets")
        host = site["url"].split("/")[2].removeprefix("www.")
        for t in (existing or {}).get("targetInfos", []):
            if t.get("type") == "page" and (t.get("url", "").split("/") + ["", "", ""])[2].removeprefix("www.") == host:
                await self._fullscreen(t["targetId"])
                await self.call("Target.activateTarget", {"targetId": t["targetId"]})
                print(f"[CouchBrowser] {key} уже открыт — вывожу вперёд")
                return True
        # Плавно: окно сразу на весь экран и сразу с тёмной заставкой GameMaster (а не белое about:blank),
        # сайт грузится под заставкой — без белых вспышек, рамок окна и мелькания рабочего стола
        loading = f"http://localhost:5050/loading?s={quote(key)}"
        res = await self.call("Target.createTarget", {"url": loading, "newWindow": True, "windowState": "fullscreen"})
        if not (res or {}).get("targetId"):
            sw, sh = _screen_dip()
            res = await self.call("Target.createTarget", {"url": loading, "newWindow": True,
                                                          "left": 0, "top": 0, "width": sw, "height": sh})
        tid = (res or {}).get("targetId")
        if not tid:
            return False
        await self._fullscreen(tid)
        if site["tv"]:
            self._tv_targets.add(tid)
        # ждём, пока вкладка подключится и настроится (TV-режим нужно включить ДО загрузки сайта)
        sid = None
        for _ in range(40):
            sid = next((s for s, v in self._sessions.items() if v["targetId"] == tid), None)
            if sid:
                break
            await asyncio.sleep(0.1)
        if sid and site["tv"]:
            await self.call("Network.setUserAgentOverride", {"userAgent": TV_UA, "acceptLanguage": f"{i18n.locale()},{i18n.lang()}"}, session_id=sid)
        if sid:
            # ждём, пока заставка загрузится (иначе её загрузка перебьёт переход на сайт)
            for _ in range(50):
                r = await self.call("Runtime.evaluate", {"expression": "location.pathname + '|' + document.readyState",
                                                         "returnByValue": True}, session_id=sid, timeout=2)
                v = ((r or {}).get("result") or {}).get("value") or ""
                if v.startswith("/loading|") and v.endswith(("interactive", "complete")):
                    break
                await asyncio.sleep(0.1)
            # location.replace, а не Page.navigate: заставка не остаётся в истории,
            # и «назад» (B) на главной сайта не уводит обратно на неё
            r = await self.call("Runtime.evaluate", {"expression": f"location.replace({json.dumps(site['url'])}); 1"},
                                session_id=sid)
            if not r or "exceptionDetails" in r:
                await self.call("Page.navigate", {"url": site["url"]}, session_id=sid)
        else:
            await self.call("Target.closeTarget", {"targetId": tid})
            return False
        await self._fullscreen(tid)
        await self.call("Target.activateTarget", {"targetId": tid})
        print(f"[CouchBrowser] Открыл {key}: {site['url']}")
        return True

    async def site_targets(self):
        """Открытые окна сайтов (всё, кроме самого дивана)."""
        if not await self.connect():
            return []
        res = await self.call("Target.getTargets")
        return [t for t in (res or {}).get("targetInfos", [])
                if t.get("type") == "page" and "5050/couch" not in t.get("url", "")]

    async def go_home(self, target_id=None) -> int:
        """Закрыть окно сайта (или все сайты, если target_id не задан) и вернуть экран GameMaster."""
        targets = [target_id] if target_id else [t["targetId"] for t in await self.site_targets()]
        # Сначала диван — вперёд (он накрывает сайт), потом закрываем сайт: так между ними
        # не мелькает рабочий стол или другие окна
        if self.on_home:
            await asyncio.get_running_loop().run_in_executor(None, self.on_home)
        for tid in targets:
            await self.call("Target.closeTarget", {"targetId": tid}, timeout=5)
        return len(targets)

    async def _redirect_mirror(self, sid, p):
        """Сайт из site_redirects: отвечаем браузеру «переехало», путь прежний."""
        url = (p.get("request") or {}).get("url", "")
        rid = p.get("requestId")
        try:
            parts = urlsplit(url)
            for rx, host in _redirects():
                if parts.hostname and parts.hostname != host and rx.fullmatch(parts.hostname):
                    new = urlunsplit(("https", host, parts.path, parts.query, parts.fragment))
                    await self.call("Fetch.fulfillRequest", {"requestId": rid, "responseCode": 302,
                                                             "responseHeaders": [{"name": "Location", "value": new}],
                                                             "body": ""}, session_id=sid)
                    return
        except Exception as e:
            print(f"[CouchBrowser] Переадресация: {e}")
        await self.call("Fetch.continueRequest", {"requestId": rid}, session_id=sid)

    async def _music(self, cmd):
        """⏮ ⏯ ⏭ из меню сайта → Spotify, и сразу новый трек в открытых меню."""
        from modules import spotify
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, spotify.command, cmd)
        await asyncio.sleep(0.4)
        await self.push_music(await loop.run_in_executor(None, _music_status))

    async def push_music(self, status):
        if not self.ws or self.ws.closed:
            return
        js = f"window.__gmMenu && window.__gmMenu.setMusic({json.dumps(status)})"
        for sid in list(self._sessions):
            await self.call("Runtime.evaluate", {"expression": js}, session_id=sid, timeout=2)

    async def minimize(self):
        """«Свернуть»: сайт остаётся открытым (видео уже на паузе), вперёд — диван.
        Повторное нажатие плитки этого сайта вернёт его как был."""
        if self.on_home:
            await asyncio.get_running_loop().run_in_executor(None, self.on_home)

    async def toggle_menu(self, fg_title: str = "") -> bool:
        """RT на геймпаде: открыть/закрыть меню GameMaster на сайте, который сейчас на экране."""
        if not await self.connect():
            return False
        res = await self.call("Target.getTargets")
        pages = [t for t in (res or {}).get("targetInfos", [])
                 if t.get("type") == "page" and "5050/couch" not in t.get("url", "")]
        fg = (fg_title or "").lower()
        # заголовок окна Edge = «<заголовок страницы> — Личный: Microsoft Edge»
        target = next((t for t in pages if t.get("title") and t["title"].lower() in fg), None)
        if not target and len(pages) == 1:
            target = pages[0]
        if not target:
            return False
        sid = next((s for s, v in self._sessions.items() if v["targetId"] == target["targetId"]), None)
        if not sid:
            return False
        m = json.dumps(await asyncio.get_running_loop().run_in_executor(None, _music_status))
        r = await self.call("Runtime.evaluate", {"expression": f"window.__gmMenu ? window.__gmMenu.toggle({m}) : null",
                                                 "returnByValue": True}, session_id=sid, timeout=3)
        val = ((r or {}).get("result") or {}).get("value")
        if val is None:
            # страница открылась до того, как мы её подготовили — встраиваем меню сейчас и открываем
            await self.call("Runtime.evaluate", {"expression": _pill_js()}, session_id=sid, timeout=3)
            await self.call("Runtime.evaluate", {"expression": f"window.__gmMenu && window.__gmMenu.open({m})"},
                            session_id=sid, timeout=3)
        return True

    async def pause_all(self):
        """Умный сон: ставим на паузу всё видео/аудио во вкладках диванного браузера."""
        if not self.ws or self.ws.closed:
            return
        js = "document.querySelectorAll('video,audio').forEach(m => { try { m.pause(); } catch (e) {} })"
        for sid in list(self._sessions):
            await self.call("Runtime.evaluate", {"expression": js}, session_id=sid, timeout=3)

    async def _fullscreen(self, tid):
        """Окно вкладки — на весь экран (как F11)."""
        win = await self.call("Browser.getWindowForTarget", {"targetId": tid})
        if win and "windowId" in win:
            state = (win.get("bounds") or {}).get("windowState")
            if state == "fullscreen":
                return   # уже на весь экран — не дёргаем окно (иначе мигает)
            if state in ("minimized", "maximized"):
                await self.call("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": "normal"}})
            await self.call("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": "fullscreen"}})
