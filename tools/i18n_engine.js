// Язык интерфейса: русский — исходный, английский и украинский — по словарю выше.
// Страницы написаны по-русски; переводчик следит за ними и подменяет тексты, в том числе сообщения сервера.
// Не переводится всё, что внутри элемента с translate="no" (названия игр, сайтов, ник).
(() => {
  const D = window.GM_I18N || {}, LANGS = ['ru', 'en', 'uk'], CYR = /[А-Яа-яЁё]/;
  const pick = l => { l = String(l || '').toLowerCase().slice(0, 2); return l === 'uk' ? 'uk' : l === 'ru' || l === 'be' ? 'ru' : 'en'; };
  let saved = ''; try { saved = JSON.parse(localStorage.getItem('jarvis_lang') || '""'); } catch (e) {}
  const root = document.documentElement;
  // экран на ПК: язык подставляет сервер (настройка или язык Windows); телефон: настройка или язык Android
  const lang = LANGS.includes(root.dataset.lang) ? root.dataset.lang : LANGS.includes(saved) ? saved : pick((navigator.languages || [])[0] || navigator.language);
  root.lang = lang;
  const LOCALE = { ru: 'ru-RU', en: 'en-GB', uk: 'uk-UA' }[lang];
  const I = lang === 'uk' ? 1 : 0;
  const norm = s => s.replace(/[\s ]+/g, ' ').trim();
  const cache = new Map();
  let pats = null, frag = null;
  const rx = s => s.replace(/[.*+?^${}()|[\]\\\/]/g, '\\$&');
  function prepare() {
    pats = []; const words = [];
    Object.keys(D).forEach(k => {
      if (k.includes('¤')) {
        if (norm(k.replace(/¤/g, '')).replace(/[^А-Яа-яЁё]/g, '').length >= 1)
          pats.push([new RegExp('^' + k.split('¤').map(rx).join('([\\s\\S]*?)') + '$'), D[k][I], k.replace(/¤/g, '').length]);
      } else if (k.replace(/[^А-Яа-яЁё]/g, '').length >= 2) words.push(k);
    });
    pats.sort((a, b) => b[2] - a[2]);
    words.sort((a, b) => b.length - a.length);
    // склеенные в коде строки: переводим самые длинные знакомые куски, остальное (имена) не трогаем
    frag = new RegExp('(?<![А-Яа-яЁёІіЇїЄєҐґA-Za-z])(?:' + words.map(rx).join('|') + ')(?![А-Яа-яЁёІіЇїЄєҐґ])', 'g');
  }
  function core(s, depth) {
    if (!CYR.test(s)) return s;
    if (D[s]) return D[s][I];
    const m = /^([^А-Яа-яЁёA-Za-z0-9«(„"]+)?([\s\S]*?)([\s.,:…·!?→↑↓*]+)?$/.exec(s);   // значок в начале и знаки в конце
    if (m && (m[1] || m[3]) && D[m[2]]) return (m[1] || '') + D[m[2]][I] + (m[3] || '');
    if (!pats) prepare();
    if (depth < 4) for (const [re, to] of pats) {
      const g = re.exec(s); if (!g) continue;
      let n = 0; return to.replace(/¤/g, () => { const v = g[++n] || ''; const t = norm(v); return t && CYR.test(t) ? v.replace(t, () => (D[t] ? D[t][I] : t)) : v; });
    }
    return s.replace(/(\d) ч(?![А-Яа-яЁё])/g, (_, n) => n + [' h', ' год'][I]).replace(frag, w => (D[w] ? D[w][I] : w));
  }
  function tr(s) {
    if (lang === 'ru' || s == null) return s;
    s = String(s); if (!CYR.test(s)) return s;
    const n = norm(s); let r = cache.get(n);
    if (r === undefined) { r = core(n, 0); if (cache.size > 3000) cache.clear(); cache.set(n, r); }
    const a = /^[\s ]*/.exec(s)[0], b = /[\s ]*$/.exec(s)[0];
    return (a ? ' ' : '') + r + (b ? ' ' : '');
  }
  window.GM_LANG = lang; window.GM_LOCALE = LOCALE; window.tr = tr;
  if (lang === 'ru') return;

  const ATTR = ['placeholder', 'title', 'aria-label'];
  const done = new WeakMap();          // узел -> то, что мы в него записали: второй раз не переводим
  const skip = el => !el || /^(SCRIPT|STYLE|TEXTAREA|TITLE)$/.test(el.tagName) || (el.closest && el.closest('[translate="no"]'));
  function text(n) {
    const v = n.nodeValue;
    if (!v || done.get(n) === v || !CYR.test(v) || skip(n.parentElement)) return;
    const t = tr(v); done.set(n, t); if (t !== v) n.nodeValue = t;
  }
  function attrs(el) {
    if (el.closest('[translate="no"]')) return;
    for (const a of ATTR) { const v = el.getAttribute(a); if (v && CYR.test(v)) { const d = done.get(el) || {}; if (d[a] === v) continue; d[a] = tr(v); done.set(el, d); if (d[a] !== v) el.setAttribute(a, d[a]); } }
  }
  function walk(n) {
    if (n.nodeType === 3) { text(n); return; }
    if (n.nodeType !== 1 || /^(SCRIPT|STYLE)$/.test(n.tagName)) return;
    attrs(n);
    const w = document.createTreeWalker(n, 5); let x;
    while ((x = w.nextNode())) x.nodeType === 3 ? text(x) : attrs(x);
  }
  new MutationObserver(list => {
    for (const m of list) {
      if (m.type === 'childList') m.addedNodes.forEach(walk);
      else if (m.type === 'characterData') text(m.target);
      else attrs(m.target);
    }
  }).observe(root, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTR });
  walk(root);
  const c = window.confirm; window.confirm = s => c.call(window, tr(s));
})();
