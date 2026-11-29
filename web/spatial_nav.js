/*GM-PREFETCH-START*/
/* GameMaster: докачка видео наперёд для плееров на hls.js (и flowplayer).
 *
 * Сервер с видео отдаёт одно соединение медленно (~2–3 Мбит/с — впритык к битрейту 720p, отсюда вечное
 * «подгружается»), но несколько соединений сразу — в разы быстрее. Встраиваемся в hls.js своим загрузчиком
 * кусков: качаем до AHEAD кусков вперёд в CONC потоков, плеер берёт готовые куски из запаса мгновенно.
 * Запас ~10 минут (до MAX_BYTES в памяти), просмотренное сразу выбрасывается.
 * Любая ошибка — кусок качается обычным путём, hls.js сам повторит. Выключить: window.__gmPFOff().
 */
(() => {
  if (window.__gmPrefetch) return;
  window.__gmPrefetch = true;
  const AHEAD = 100;            // кусков вперёд (обычно 6 с каждый → ~10 мин)
  const CONC = 6;               // потоков (больше 6 на один сервер браузер всё равно не откроет)
  const MAX_BYTES = 350e6;      // потолок памяти под запас
  const TIMEOUT = 45000;        // одна попытка куска
  const all = [];

  function install(hls) {
    if (!hls || hls.__gmPF || !hls.config || !hls.config.loader) return;
    hls.__gmPF = true;
    const cfg = hls.config;
    // некоторые плееры держат запас всего 30–60 с — поднимаем до 3 мин (буфер браузера это вмещает)
    if (cfg.maxBufferLength < 180) cfg.maxBufferLength = 180;
    if (cfg.maxMaxBufferLength < 300) cfg.maxMaxBufferLength = 300;
    if (cfg.maxBufferSize < 200e6) cfg.maxBufferSize = 200e6;
    const Base = cfg.loader;
    const prevF = cfg.fLoader;
    const Stats = new Base(cfg).stats.constructor;
    const cache = new Map();    // url -> {sn, level, p, ctl, done, bytes}
    let inflight = 0, wantFrom = -1, level = -1, frags = null, off = false;

    const fragsOf = (f) => { const l = hls.levels && hls.levels[f.level]; return l && l.details && l.details.fragments; };
    const bytes = () => { let s = 0; cache.forEach(e => { s += e.bytes || 0; }); return s; };

    async function fetchRetry(url, e) {
      let last;
      for (let i = 0; i < 3; i++) {
        e.ctl = new AbortController();
        const t = setTimeout(() => e.ctl.abort(), TIMEOUT);
        try {
          const r = await fetch(url, { signal: e.ctl.signal });
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return await r.arrayBuffer();
        } catch (err) {
          last = err;
          if (e.cancelled) throw err;
          await new Promise(r => setTimeout(r, 500 * (i + 1)));
        } finally { clearTimeout(t); }
      }
      throw last || new Error('failed');
    }

    function start(url, sn, lvl) {
      const e = { sn, level: lvl, done: false, bytes: 0, cancelled: false, ctl: null };
      inflight++;
      e.p = fetchRetry(url, e).then(b => { e.done = true; e.bytes = b.byteLength; return b; });
      e.p.catch(() => { if (cache.get(url) === e) cache.delete(url); })
         .finally(() => { inflight--; setTimeout(pump, 0); });
      cache.set(url, e);
      return e;
    }

    function pump() {
      if (off || !frags || wantFrom < 0) return;
      cache.forEach((e, u) => {
        if (e.level !== level || e.sn < wantFrom - 1 || e.sn > wantFrom + AHEAD) {
          if (!e.done) { e.cancelled = true; try { e.ctl && e.ctl.abort(); } catch (x) {} }
          cache.delete(u);
        }
      });
      const first = frags[0] && frags[0].sn;
      for (let sn = wantFrom; sn <= wantFrom + AHEAD && inflight < CONC; sn++) {
        const f = frags[sn - first];
        if (!f || !f.url) break;
        if (cache.has(f.url)) continue;
        if (bytes() > MAX_BYTES) break;
        start(f.url, sn, level);
      }
    }

    class PFLoader {
      constructor() { this.stats = new Stats(); this.context = null; this.cb = null; this.dead = false; this.inner = null; }
      load(context, config, callbacks) {
        const f = context.frag;
        const list = !off && f && typeof f.sn === 'number' && !context.rangeStart && !context.rangeEnd && fragsOf(f);
        if (!list) {   // init-сегменты, куски по диапазону и т.п. — обычным путём
          this.inner = prevF ? new prevF(cfg) : new Base(cfg);
          this.stats = this.inner.stats;
          return this.inner.load(context, config, callbacks);
        }
        this.context = context; this.cb = callbacks;
        const st = this.stats;
        st.loading.start = performance.now();
        frags = list; level = f.level; wantFrom = f.sn;
        pump();
        const url = context.url;
        const e = cache.get(url) || start(url, f.sn, f.level);
        e.p.then(buf => {
          if (cache.get(url) === e) cache.delete(url);   // плеер забрал — память освобождаем
          setTimeout(pump, 0);
          if (this.dead) return;
          const now = performance.now();
          st.loading.first = st.loading.first || now;
          st.loading.end = now;
          st.loaded = st.total = buf.byteLength;
          st.chunkCount = 1;
          this.cb.onSuccess({ url, data: buf, code: 200 }, st, context, null);
        }, err => {
          if (this.dead) return;
          st.loading.end = performance.now();
          this.cb.onError({ code: 0, text: String((err && err.message) || err) }, context, null, st);
        });
      }
      abort() {
        if (this.inner) return this.inner.abort();
        this.dead = true;
        this.stats.aborted = true;
        if (this.cb && this.cb.onAbort) this.cb.onAbort(this.stats, this.context, null);
      }
      destroy() { if (this.inner) this.inner.destroy(); this.dead = true; this.cb = null; this.context = null; }
      getCacheAge() { return null; }
      getResponseHeader() { return null; }
    }

    cfg.fLoader = PFLoader;
    all.push({
      hls,
      off() { off = true; cfg.fLoader = prevF; cache.forEach(e => { e.cancelled = true; try { e.ctl && e.ctl.abort(); } catch (x) {} }); cache.clear(); },
      status() {
        let ready = 0, readyFrom = wantFrom;
        while (true) { const f = frags && frags[readyFrom - (frags[0] || {}).sn]; const e = f && cache.get(f.url); if (!e || !e.done) break; ready++; readyFrom++; }
        return { wantFrom, cached: cache.size, readyInARow: ready, MB: Math.round(bytes() / 1e6), inflight };
      },
    });
    console.log('[GameMaster] докачка наперёд включена');
  }

  window.__gmPFOff = () => all.forEach(x => x.off());
  window.__gmPFStatus = () => all.map(x => x.status());

  const hook = (H) => {
    if (!H || !H.prototype || H.__gmHooked) return;
    H.__gmHooked = true;
    const ls = H.prototype.loadSource;
    if (ls) H.prototype.loadSource = function (...a) { try { install(this); } catch (e) {} return ls.apply(this, a); };
    const tr = H.prototype.trigger;
    if (tr) H.prototype.trigger = function (...a) { if (!this.__gmPF) { try { install(this); } catch (e) {} } return tr.apply(this, a); };
  };
  if (window.Hls) hook(window.Hls);
  else {
    let real;
    try {
      Object.defineProperty(window, 'Hls', {
        configurable: true, enumerable: true,
        get() { return real; },
        set(v) { real = v; try { hook(v); } catch (e) {} },
      });
    } catch (e) {}
  }
  // hls.js спрятан внутри плеера (flowplayer().engine.hlsjs) — ищем его сами
  const scan = () => {
    try {
      const fp = window.flowplayer;
      if (typeof fp !== 'function') return;
      document.querySelectorAll('.flowplayer').forEach(el => {
        let api = null;
        try { api = fp(el); } catch (e) {}
        const h = api && api.engine && api.engine.hlsjs;
        if (h && h.config) { hook(h.constructor); install(h); }
      });
    } catch (e) {}
  };
  setInterval(scan, 1500);
})();
/*GM-PREFETCH-END*/

/*
 * GameMaster «по квадратикам»: навигация по сайту стрелками, как на телевизоре.
 * Встраивается GameMaster в страницы сайтов в диванном браузере.
 *   ← ↑ → ↓  — перейти к ближайшей кнопке/карточке/ссылке в этом направлении
 *   Enter    — нажать выделенное
 *   Esc / Backspace — назад
 * Когда видео на весь экран или курсор в поле ввода — стрелки работают как обычно (перемотка, текст).
 */
(function () {
  if (window.__gmNav) return;
  window.__gmNav = true;

  // Личные переадресации (config.json → site_redirects): ссылки на переехавший сайт правим на тот адрес, где мы сейчас
  const REDIR = (() => { const r = '@GM_REDIRECTS@'; return Array.isArray(r) ? r.filter(x => x[1] === location.host).map(x => new RegExp('^(?:' + x[0] + ')$', 'i')) : []; })();
  if (REDIR.length) {
    const fixUrl = u => {
      try { const x = new URL(u, location.href); if (x.host !== location.host && REDIR.some(r => r.test(x.host))) { x.protocol = location.protocol; x.host = location.host; return x.href; } } catch (e) {}
      return u;
    };
    const fix = a => { const f = fixUrl(a.href); if (f !== a.href) a.href = f; };
    const fixLinks = r => { if (r.matches && r.matches('a[href]')) fix(r); if (r.querySelectorAll) r.querySelectorAll('a[href]').forEach(fix); };
    window.addEventListener('click', (e) => { const a = e.target && e.target.closest && e.target.closest('a[href]'); if (a) fix(a); }, true);
    const start = () => {
      fixLinks(document);
      new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => { if (n.nodeType === 1) fixLinks(n); })))
        .observe(document.documentElement, { childList: true, subtree: true });
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
  }

  // Spotify (десктоп): то же управление «по квадратикам»; строка трека — A запускает её (как двойной клик)
  const SPOTIFY = location.host === 'xpui.app.spotify.com';
  const SEL = 'a[href], button, [role="button"], [role="link"], [role="tab"], [role="menuitem"], input:not([type="hidden"]):not([type="range"]), ' +
              'select, textarea, [tabindex]:not([tabindex="-1"]), [onclick], summary, video, iframe, label[for]' +
              (SPOTIFY ? ', [data-testid="tracklist-row"]' : '');
  let current = null;
  let box = null;
  let hideTimer = null;

  function ensureBox() {
    if (box && document.documentElement.contains(box)) return box;
    box = document.createElement('div');
    box.id = '__gm_focus';
    box.style.cssText = [
      'position:fixed', 'z-index:2147483647', 'pointer-events:none', 'border:4px solid #00d4ff', 'border-radius:12px',
      'box-shadow:0 0 0 3px rgba(0,0,0,.55), 0 0 28px 6px rgba(0,212,255,.55), inset 0 0 18px rgba(0,212,255,.25)',
      'transition:all .14s ease-out', 'display:none', 'background:rgba(0,212,255,.07)'
    ].join(';');
    (document.body || document.documentElement).appendChild(box);
    return box;
  }

  function visible(el) {
    if (!el || !el.getBoundingClientRect || el.id === '__gm_focus') return false;
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) return false;
    if (r.bottom < -2000 || r.top > innerHeight + 4000) return false;  // далеко за экраном — не берём
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) < 0.05) return false;
    if (el.disabled) return false;
    // элемент не перекрыт и реально кликабелен (проверяем центр, если он на экране)
    return true;
  }

  function candidates() {
    // огромные контейнеры (прокручиваемая область с tabindex) — не цель: иначе они «съедают» все карточки внутри
    const huge = el => {
      if (/^(VIDEO|IFRAME)$/.test(el.tagName)) return false;
      const r = el.getBoundingClientRect();
      return r.height > innerHeight * 1.3 || (r.width > innerWidth * 0.6 && r.height > innerHeight * 0.45);
    };
    const all = Array.from(document.querySelectorAll(SEL)).filter(el => visible(el) && !huge(el));
    // убираем вложенные дубли: если кликабельный элемент лежит внутри другого кандидата — оставляем внешний
    const set = new Set(all);
    const outer = all.filter(el => {
      let p = el.parentElement;
      while (p) { if (set.has(p) && p.tagName !== 'BODY') return false; p = p.parentElement; }
      return true;
    });
    // постер и название фильма ведут на одну страницу — оставляем самый крупный (постер)
    const bestByHref = new Map();
    for (const el of outer) {
      const href = el.tagName === 'A' && el.getAttribute('href');
      if (!href || href === '#' || href.startsWith('javascript')) continue;
      const r = rect(el), area = r.width * r.height;
      const prev = bestByHref.get(href);
      if (!prev || area > prev.area) bestByHref.set(href, { el, area });
    }
    // значок-кнопка поверх поля поиска (лупа) — рамка встаёт на само поле, а не на значок
    const fields = outer.filter(isTextField).map(el => rect(el));
    const notIcon = el => {
      if (isTextField(el) || !fields.length) return true;
      const c = center(rect(el));
      return !fields.some(f => c.x >= f.left && c.x <= f.right && c.y >= f.top && c.y <= f.bottom);
    };
    return outer.filter(el => {
      if (!notIcon(el)) return false;
      const href = el.tagName === 'A' && el.getAttribute('href');
      if (!href || href === '#' || href.startsWith('javascript')) return true;
      return bestByHref.get(href).el === el;
    });
  }

  function rect(el) { return el.getBoundingClientRect(); }
  function center(r) { return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; }

  function draw() {
    const b = ensureBox();
    if (!current || !document.documentElement.contains(current)) { b.style.display = 'none'; return; }
    const r = rect(current);
    b.style.display = 'block';
    b.style.left = (r.left - 6) + 'px';
    b.style.top = (r.top - 6) + 'px';
    b.style.width = (r.width + 12) + 'px';
    b.style.height = (r.height + 12) + 'px';
  }

  window.__gmCurrent = () => current;   // для проверок
  function setCurrent(el) {
    current = el;
    if (!el) return draw();
    const r = rect(el);
    if (r.top < 60 || r.bottom > innerHeight - 40 || r.left < 0 || r.right > innerWidth) {
      el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'smooth' });
      setTimeout(draw, 260); setTimeout(draw, 520);
    }
    // в чужой iframe (плеер) фокус не уводим — иначе стрелки и «назад» перестанут доходить до нас;
    // в плеер входим только по Enter
    // поле ввода только подсвечиваем (фокус открыл бы подсказки поиска) — клавиатура откроется по A
    if (isTextField(el)) { if (document.activeElement && document.activeElement.blur) { try { document.activeElement.blur(); } catch (e) {} } }
    else if (el.tagName !== 'IFRAME') { try { el.focus({ preventScroll: true }); } catch (e) {} }
    else if (document.activeElement && document.activeElement.blur) { try { document.activeElement.blur(); } catch (e) {} }
    draw();
  }

  function firstOnScreen() {
    let c = candidates().filter(el => { const r = rect(el); return r.top >= 0 && r.bottom <= innerHeight; });
    if (SPOTIFY) {   // в Spotify начинаем с главной части (плейлисты), а не с поиска / боковых панелей
      const m = document.querySelector('[data-testid="main-view-container"], main');
      const inMain = m ? c.filter(el => m.contains(el)) : [];
      if (inMain.length) c = inMain;
    }
    c.sort((a, b) => { const ra = rect(a), rb = rect(b); return (ra.top - rb.top) * 3 + (ra.left - rb.left); });
    // пропускаем совсем мелкие ссылки шапки, если на экране есть крупные карточки
    const big = c.find(el => { const r = rect(el); return r.width * r.height > 12000; });
    return big || c[0] || candidates()[0] || null;
  }

  function move(dir) {
    if (!current || !document.documentElement.contains(current) || !visible(current)) { setCurrent(firstOnScreen()); return; }
    const from = rect(current), fc = center(from);
    let best = null, bestScore = Infinity;
    // Spotify: ↑ ↓ — внутри своей области (главная часть / левая колонка / правая панель / плеер внизу),
    // между областями — ← →; если в своей области дальше ничего нет — можно и в соседнюю
    const REG = 'main, [data-testid="main-view-container"], nav, aside, footer, [data-testid="now-playing-bar"], header';
    const region = el => (SPOTIFY && el.closest(REG)) || null;
    const myRegion = region(current);
    let pool = candidates();
    if (SPOTIFY && myRegion && (dir === 'up' || dir === 'down')) {
      const same = pool.filter(el => region(el) === myRegion);
      const ahead = same.some(el => { const c = center(rect(el)); return dir === 'down' ? c.y > fc.y + 4 : c.y < fc.y - 4; });
      if (ahead) pool = same;
    }
    for (const el of pool) {
      if (el === current || el.contains(current) || current.contains(el)) continue;
      const r = rect(el), c = center(r);
      let main, side;
      if (dir === 'right') { main = r.left - from.right + (c.x - fc.x) * 0.1; side = Math.abs(c.y - fc.y); if (c.x <= fc.x + 4) continue; }
      else if (dir === 'left') { main = from.left - r.right + (fc.x - c.x) * 0.1; side = Math.abs(c.y - fc.y); if (c.x >= fc.x - 4) continue; }
      else if (dir === 'down') { main = r.top - from.bottom + (c.y - fc.y) * 0.1; side = Math.abs(c.x - fc.x); if (c.y <= fc.y + 4) continue; }
      else { main = from.top - r.bottom + (fc.y - c.y) * 0.1; side = Math.abs(c.x - fc.x); if (c.y >= fc.y - 4) continue; }
      if (main < -from.height) continue;
      // ← → — только по своей строке: не прыгаем на элемент далеко внизу/вверху страницы
      if ((dir === 'left' || dir === 'right') && Math.abs(c.y - fc.y) > Math.max(from.height, r.height) / 2 + 60) continue;
      // по строке/колонке — предпочтительнее; уход вбок штрафуем сильнее
      const score = Math.max(main, 0) + side * 2.2;
      if (score < bestScore) { bestScore = score; best = el; }
    }
    if (best) { setCurrent(best); return; }
    if (dir === 'left' || dir === 'right') return;   // край строки — стоим на месте
    // в этом направлении ничего нет — прокручиваем страницу и пробуем снова
    const dy = dir === 'down' ? innerHeight * 0.6 : dir === 'up' ? -innerHeight * 0.6 : 0;
    const dx = dir === 'right' ? innerWidth * 0.6 : dir === 'left' ? -innerWidth * 0.6 : 0;
    window.scrollBy({ top: dy, left: dx, behavior: 'smooth' });
    setTimeout(draw, 350);
  }

  function activate() {
    if (!current) { setCurrent(firstOnScreen()); return; }
    const el = current;
    if (el.tagName === 'VIDEO') { el.paused ? el.play() : el.pause(); return; }
    if (SPOTIFY && el.matches('[data-testid="tracklist-row"]')) {
      // у строки трека есть своя кнопка «Play …» (видна при наведении) — жмём её
      const play = el.querySelector('button[aria-label^="Play"], button[aria-label^="Воспроизвести"], button[aria-label^="Слушать"], button[aria-label^="Відтворити"]');
      if (play) { play.click(); return; }
      const rr = rect(el), cx = rr.left + rr.width / 2, cy = rr.top + rr.height / 2;
      for (const t of ['mousedown', 'mouseup', 'click', 'mousedown', 'mouseup', 'click']) {
        el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy, detail: 1 }));
      }
      el.dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy, detail: 2 }));
      return;
    }
    if (el.tagName === 'IFRAME') { try { el.focus(); } catch (e) {} return; }   // войти в плеер
    if (isTextField(el)) { openKeyboard(el); return; }   // поле поиска — экранная клавиатура для геймпада
    if (el.tagName === 'SELECT') { el.focus(); if (el.click) el.click(); return; }
    // обычная ссылка — просто переходим по адресу (сайты иногда перехватывают клик по обложке)
    const href = el.tagName === 'A' && el.getAttribute('href');
    if (!SPOTIFY && href && href !== '#' && !href.startsWith('javascript') && /^https?:/.test(el.href)) {
      location.assign(fixUrl(el.href));
      return;
    }
    // настоящий клик: сначала события мыши (на некоторых сайтах меню открываются по mousedown)
    const r = rect(el), x = r.left + r.width / 2, y = r.top + r.height / 2;
    for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup']) {
      el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window, clientX: x, clientY: y }));
    }
    el.click();
    setTimeout(draw, 300);
    if (SPOTIFY) spotifyRefocus();
  }

  // Spotify — одна страница без перезагрузок: после перехода (A на карточке, «назад») рамку — на новую страницу
  // адрес у Spotify не меняется — узнаём новую страницу по заголовку главной части
  const pageSig = () => {
    const m = document.querySelector('[data-testid="main-view-container"], main');
    const h = m && m.querySelector('h1, h2');
    return document.title + '|' + (h ? h.textContent : '');
  };
  let lastPath = pageSig();
  function spotifyRefocus() {
    setTimeout(() => {
      const p = pageSig();
      if (p !== lastPath) {
        lastPath = p;
        const m = document.querySelector('[data-testid="main-view-container"], main');
        if (!current || !m || !m.contains(current) || !document.documentElement.contains(current)) setCurrent(firstOnScreen());
      }
    }, 900);
  }
  if (SPOTIFY) {
    window.addEventListener('popstate', spotifyRefocus);
    setInterval(spotifyRefocus, 1500);   // переход мышью / кнопками самого Spotify
  }

  // ------------------------------------------------------------ экранная клавиатура (поиск с геймпада)
  const KB = {
    ru: ['1234567890', 'йцукенгшщзхъ', 'фывапролджэ', 'ячсмитьбю.-'],
    en: ['1234567890', 'qwertyuiop', 'asdfghjkl', 'zxcvbnm.-:'],
    uk: ['1234567890', 'йцукенгшщзхї', 'фівапролджє', 'ґячсмитьбю.-'],
  };
  let kb = null;   // { el, root, keys, sel, lang, preview }

  function isTextField(el) {
    if (!el) return false;
    if (el.tagName === 'TEXTAREA' || el.isContentEditable) return true;
    return el.tagName === 'INPUT' && !/^(button|submit|checkbox|radio|reset|image|range|file|color|hidden)$/i.test(el.type || '');
  }

  function setValue(el, v) {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const d = Object.getOwnPropertyDescriptor(proto, 'value');
    if (d && d.set) d.set.call(el, v); else el.value = v;   // так видят изменение и сайты на React/Vue
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  }

  function kbKey(label, act, grow) {
    const k = document.createElement('div');
    k.textContent = label;
    k.__act = act;
    k.style.cssText = 'all:initial;box-sizing:border-box;font-family:Segoe UI,Arial,sans-serif;display:flex;align-items:center;justify-content:center;' +
      `flex:${grow || 1};min-width:0;height:58px;border-radius:12px;background:rgba(255,255,255,.08);color:#f2f6ff;font-size:24px;font-weight:700;` +
      'border:3px solid transparent;transition:transform .1s,background .1s;cursor:pointer';
    k.addEventListener('mousedown', (e) => { e.preventDefault(); kbSelect(kb.keys.indexOf(k)); kbPress(); });
    return k;
  }

  function kbRender() {
    const box = kb.grid;
    while (box.firstChild) box.removeChild(box.firstChild);
    kb.keys = [];
    const rows = KB[kb.lang].map(r => r.split(''));
    rows.forEach((r) => {
      const row = document.createElement('div');
      row.style.cssText = 'all:initial;display:flex;gap:8px;width:100%';
      r.forEach(ch => { const k = kbKey(kb.shift ? ch.toUpperCase() : ch, { ch }); row.appendChild(k); kb.keys.push(k); });
      box.appendChild(row);
    });
    const last = document.createElement('div');
    last.style.cssText = 'all:initial;display:flex;gap:8px;width:100%';
    [
      kbKey({ ru: 'EN', en: 'UA', uk: 'RU' }[kb.lang], { lang: 1 }, 1.2),
      kbKey('⇧', { shift: 1 }, 1),
      kbKey('Пробел', { ch: ' ' }, 4),
      kbKey('⌫', { back: 1 }, 1.4),
      kbKey('Очистить', { clear: 1 }, 1.8),
      kbKey('🔍 Найти', { done: 1 }, 2.4),
    ].forEach(k => { last.appendChild(k); kb.keys.push(k); });
    box.appendChild(last);
    kbSelect(Math.min(kb.sel || 0, kb.keys.length - 1));
  }

  function kbSelect(i) {
    kb.sel = Math.max(0, Math.min(i, kb.keys.length - 1));
    kb.keys.forEach((k, j) => {
      const on = j === kb.sel;
      k.style.background = on ? '#1a9fff' : (k.__act.done ? 'rgba(26,159,255,.25)' : 'rgba(255,255,255,.08)');
      k.style.borderColor = on ? '#fff' : 'transparent';
      k.style.transform = on ? 'scale(1.08)' : 'scale(1)';
    });
  }

  function kbMove(dir) {
    const from = kb.keys[kb.sel].getBoundingClientRect(), fx = from.left + from.width / 2, fy = from.top + from.height / 2;
    let best = -1, bestScore = Infinity;
    kb.keys.forEach((k, j) => {
      if (j === kb.sel) return;
      const r = k.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
      let main, side;
      if (dir === 'left') { main = fx - x; side = Math.abs(y - fy); }
      else if (dir === 'right') { main = x - fx; side = Math.abs(y - fy); }
      else if (dir === 'up') { main = fy - y; side = Math.abs(x - fx); }
      else { main = y - fy; side = Math.abs(x - fx); }
      if (main <= 4) return;
      const score = (dir === 'left' || dir === 'right') ? main + side * 10 : main + side * 0.8;
      if (score < bestScore) { bestScore = score; best = j; }
    });
    if (best < 0) {   // край ряда — переходим на другой конец (как на приставке)
      const row = kb.keys.filter(k => Math.abs(k.getBoundingClientRect().top - from.top) < 5);
      if (dir === 'left') best = kb.keys.indexOf(row[row.length - 1]);
      else if (dir === 'right') best = kb.keys.indexOf(row[0]);
    }
    if (best >= 0) kbSelect(best);
  }

  function kbTextOf(el) { return el.isContentEditable ? el.textContent : el.value; }
  function kbText() { return kbTextOf(kb.el); }
  function kbSet(v) {
    if (kb.el.isContentEditable) { kb.el.textContent = v; kb.el.dispatchEvent(new Event('input', { bubbles: true })); }
    else setValue(kb.el, v);
    kb.preview.textContent = v || ' ';
    kb.preview.style.color = v ? '#fff' : '#6b7a90';
    if (!v) kb.preview.textContent = 'Что ищем?';
  }

  function kbPress() {
    const a = kb.keys[kb.sel].__act;
    const t = kbText();
    if (a.ch != null) { kbSet(t + (kb.shift ? a.ch.toUpperCase() : a.ch)); if (kb.shift) { kb.shift = false; kbRender(); } }
    else if (a.back) kbSet(t.slice(0, -1));
    else if (a.clear) kbSet('');
    else if (a.lang) { kb.lang = { ru: 'en', en: 'uk', uk: 'ru' }[kb.lang]; kbRender(); }
    else if (a.shift) { kb.shift = !kb.shift; kbRender(); }
    else if (a.done) kbSubmit();
  }

  function kbSubmit() {
    const el = kb.el;
    closeKeyboard();
    try { el.focus({ preventScroll: true }); } catch (e) {}
    for (const t of ['keydown', 'keypress', 'keyup']) {
      el.dispatchEvent(new KeyboardEvent(t, { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }));
    }
    const form = el.form || (el.closest && el.closest('form'));
    if (form) {
      setTimeout(() => { try { form.requestSubmit ? form.requestSubmit() : form.submit(); } catch (e) { try { form.submit(); } catch (e2) {} } }, 60);
    }
  }

  function openKeyboard(el) {
    if (kb) closeKeyboard();
    const root = document.createElement('div');
    root.id = '__gm_kb';
    root.style.cssText = 'all:initial;position:fixed;inset:0;z-index:2147483646;background:linear-gradient(180deg,rgba(2,4,10,.2) 0%,rgba(2,4,10,.85) 50%,rgba(2,4,10,.96) 100%)';
    const panel = document.createElement('div');
    panel.style.cssText = 'all:initial;box-sizing:border-box;position:absolute;left:50%;bottom:4vh;transform:translateX(-50%);width:min(1000px,94vw);' +
      'display:flex;flex-direction:column;gap:10px;padding:22px;border-radius:24px;background:rgba(14,22,38,.97);border:2px solid rgba(255,255,255,.15);' +
      'box-shadow:0 30px 80px rgba(0,0,0,.6);font-family:Segoe UI,Arial,sans-serif';
    const preview = document.createElement('div');
    preview.style.cssText = 'all:initial;box-sizing:border-box;font-family:Segoe UI,Arial,sans-serif;display:block;padding:14px 20px;margin-bottom:6px;' +
      'border-radius:14px;background:rgba(0,0,0,.45);border:2px solid #1a9fff;color:#fff;font-size:28px;font-weight:700;min-height:62px;white-space:nowrap;overflow:hidden';
    const hint = document.createElement('div');
    hint.textContent = '✚ выбрать букву   ·   A — выбрать   ·   B — закрыть   ·   «🔍 Найти» — искать';
    hint.style.cssText = 'all:initial;white-space:pre;font-family:Segoe UI,Arial,sans-serif;color:#8ea3c2;font-size:16px;font-weight:600;text-align:center;margin-top:6px';
    const grid = document.createElement('div');
    grid.style.cssText = 'all:initial;display:flex;flex-direction:column;gap:8px;width:100%';
    panel.appendChild(preview); panel.appendChild(grid); panel.appendChild(hint);
    root.appendChild(panel);
    document.documentElement.appendChild(root);
    const UI = '@GM_LANG@', dl = document.documentElement.lang || '';
    const start = dl.startsWith('uk') || (/[а-яёіїє]/i.test(document.title) && UI === 'uk') ? 'uk' : /[а-яё]/i.test(document.title) || dl.startsWith('ru') ? 'ru' : UI === 'uk' ? 'uk' : 'en';
    kb = { el, root, grid, preview, keys: [], sel: 10, lang: start, shift: false };
    try { el.blur(); } catch (e) {}
    // сайт пишет подсказку прямо в поле («Поиск фильмов и сериалов») — начинаем с пустого
    const v0 = el.isContentEditable ? '' : (el.value || '');
    if (v0 && (v0 === el.defaultValue || /^(поиск|найти|search|введите)/i.test(v0))) setValue(el, '');
    kbRender();
    kbSet(kbText());
  }

  function closeKeyboard() {
    if (!kb) return;
    kb.root.remove();
    const el = kb.el;
    kb = null;
    current = el; draw();
  }

  function typingNow() {
    const a = document.activeElement;
    if (!a) return false;
    if (a.isContentEditable) return true;
    if (a.tagName === 'TEXTAREA') return true;
    if (a.tagName === 'INPUT' && !/^(button|submit|checkbox|radio|reset|image|range)$/i.test(a.type || '')) return true;
    return false;
  }

  function videoFullscreen() {
    const fs = document.fullscreenElement || document.webkitFullscreenElement;
    return !!(fs && (fs.tagName === 'VIDEO' || fs.querySelector && fs.querySelector('video')));
  }

  window.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.altKey || e.metaKey) return;
    const k = e.key;
    const arrows = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right' };
    if (kb) {
      // открыта экранная клавиатура: геймпад ходит по буквам; с телефона можно печатать как обычно
      e.preventDefault(); e.stopPropagation();
      if (arrows[k]) kbMove(arrows[k]);
      else if (k === 'Enter') kbPress();
      else if (k === 'Escape') closeKeyboard();
      else if (k === 'Backspace') kbSet(kbText().slice(0, -1));
      else if (k.length === 1) kbSet(kbText() + k);
      return;
    }
    if (videoFullscreen()) return;  // в полноэкранном видео стрелки — перемотка/громкость плеера
    if (typingNow()) {
      // поле ввода, в которое попали не рамкой (кликом) — A/Enter на пустом поле открывает клавиатуру
      if (k === 'Enter' && isTextField(document.activeElement) && !kbTextOf(document.activeElement)) {
        e.preventDefault(); e.stopPropagation(); openKeyboard(document.activeElement); return;
      }
      // в поле ввода: ↑/↓ уводят из поля, ←/→ двигают курсор по тексту
      if (k === 'ArrowUp' || k === 'ArrowDown' || k === 'Escape') {
        e.preventDefault(); e.stopPropagation(); document.activeElement.blur(); move(arrows[k] || 'down');
      }
      return;
    }
    if (arrows[k]) { e.preventDefault(); e.stopPropagation(); move(arrows[k]); show(); }
    else if (k === 'Enter') { if (current) { e.preventDefault(); e.stopPropagation(); activate(); } }
    else if (k === 'Escape' || k === 'Backspace') {
      e.preventDefault();
      // назад некуда (это первая страница окна) — «назад» значит обратно в GameMaster
      const cantBack = window.navigation ? !window.navigation.canGoBack : history.length <= 1;
      if (cantBack && window.__gmGoHome) window.__gmGoHome('back'); else history.back();
    }
  }, true);

  // мышь — рамку прячем, чтобы не мешала; вернётся при первой стрелке
  window.addEventListener('mousemove', () => { if (box) box.style.opacity = '0'; }, { passive: true });
  function show() { if (box) box.style.opacity = '1'; }
  window.addEventListener('scroll', () => requestAnimationFrame(draw), { passive: true });
  window.addEventListener('resize', () => requestAnimationFrame(draw));

  function init() {
    ensureBox();
    setTimeout(() => { if (!current) setCurrent(firstOnScreen()); }, 600);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
