"""JavaScript the browser engine runs inside the page."""

# Every element keeps its number until the page is replaced, so a number the
# model has read still means the same element after other actions.
SNAPSHOT_JS = r"""
(() => {
  const W = window.innerWidth, H = window.innerHeight;
  const S = window.__cmdai || (window.__cmdai = { ids: new WeakMap(), els: new Map(), next: 1 });
  const SEL = 'a[href],button,input,textarea,select,summary,canvas,[role="button"],[role="tab"],[role="link"],[role="menuitem"],[role="checkbox"],[role="switch"],[role="radio"],[role="option"],[role="slider"],[contenteditable=""],[contenteditable="true"],[draggable="true"],[onclick]';
  const found = [], words = [];
  let scanned = 0, textLen = 0;
  const clean = (t) => String(t || '').trim().replace(/\s+/g, ' ');
  const visit = (root, ox, oy) => {
    const doc = root.ownerDocument || root;
    const view = doc.defaultView;
    if (!view) return;
    for (const el of root.querySelectorAll('*')) {
      if (++scanned > 6000) return;
      if (el.shadowRoot) visit(el.shadowRoot, ox, oy);
      const tag = el.tagName.toLowerCase();
      if (tag === 'iframe') {
        let inner = null;
        try { inner = el.contentDocument; } catch (e) {}
        const f = el.getBoundingClientRect();
        if (inner && f.width > 4 && f.height > 4) visit(inner, ox + f.left + el.clientLeft, oy + f.top + el.clientTop);
        continue;
      }
      let hit = el.matches(SEL);
      let st = null;
      if (!hit && /^(div|span|li|td|tr|img|svg|label|p|section|article)$/.test(tag)) {
        st = view.getComputedStyle(el);
        const up = el.parentElement;
        hit = st.cursor === 'pointer' && !(up && view.getComputedStyle(up).cursor === 'pointer');
      }
      if (!hit) continue;
      const r = el.getBoundingClientRect();
      if (r.width < 4 || r.height < 4) continue;
      st = st || view.getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) === 0) continue;
      const x = ox + r.left, y = oy + r.top;
      found.push({ el, tag, x, y, w: r.width, h: r.height, where: y + r.height <= 0 ? 'above' : y >= H ? 'below' : '' });
    }
  };
  visit(document, 0, 0);
  const seen = found.filter((f) => !f.where), rest = found.filter((f) => f.where);
  const elements = seen.concat(rest).slice(0, 90).map((f) => {
    const el = f.el;
    let id = S.ids.get(el);
    if (!id) { id = S.next++; S.ids.set(el, id); S.els.set(id, el); }
    const type = el.getAttribute('type') || '';
    const field = /^(input|textarea|select)$/.test(f.tag);
    let label = el.getAttribute('aria-label') || '';
    if (!label && field && el.labels && el.labels[0]) label = clean(Array.from(el.labels[0].childNodes).filter((n) => !n.contains(el)).map((n) => n.textContent).join(' '));
    if (!label) label = (field ? '' : el.innerText) || (/^(button|submit|reset)$/.test(type) ? el.value : '') || el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('alt') || (field ? el.name : '') || '';
    const out = {
      index: id, tag: f.tag, type, id: el.id ? '#' + el.id : '', text: clean(label).slice(0, 72), where: f.where,
      x: Math.round(f.x + f.w / 2), y: Math.round(f.y + f.h / 2), w: Math.round(f.w), h: Math.round(f.h),
    };
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') out.disabled = true;
    if (type === 'checkbox' || type === 'radio') out.checked = !!el.checked;
    else if (el.hasAttribute('aria-checked')) out.checked = el.getAttribute('aria-checked') === 'true';
    if (f.tag === 'select') {
      out.value = clean(el.selectedOptions[0] && el.selectedOptions[0].text);
      out.options = Array.from(el.options).slice(0, 12).map((o) => clean(o.text).slice(0, 40));
    } else if (field && !/^(button|submit|reset|checkbox|radio|file|image)$/.test(type)) {
      out.value = type === 'password' ? '•'.repeat(Math.min(8, el.value.length)) : clean(el.value).slice(0, 60);
    }
    return out;
  });
  if (document.body) {
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    let n, count = 0;
    while ((n = walk.nextNode()) && textLen < 4000 && ++count < 6000) {
      const t = clean(n.nodeValue);
      if (!t || /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE)$/.test(n.parentElement ? n.parentElement.tagName : '')) continue;
      range.selectNodeContents(n);
      const r = range.getBoundingClientRect();
      if (!r.width || r.bottom <= 0 || r.top >= H || r.right <= 0 || r.left >= W) continue;
      if (getComputedStyle(n.parentElement).visibility === 'hidden') continue;
      words.push(t); textLen += t.length + 1;
    }
  }
  const icon = document.querySelector('link[rel~="icon"], link[rel="apple-touch-icon"]');
  const full = Math.max(document.documentElement ? document.documentElement.scrollHeight : 0, H);
  return {
    url: location.href, title: document.title || '',
    favicon: icon && icon.href ? icon.href : (location.protocol.startsWith('http') ? location.origin + '/favicon.ico' : ''),
    elements, hidden_elements: Math.max(0, found.length - elements.length), text: words.join(' ').slice(0, 4000),
    scroll: { top: Math.round(window.scrollY), height: full, view: H },
  };
})()
"""

# Finds the element, brings it into view and says where to click. It also
# starts watching the page, so what the click changes is noticed.
LOCATE_JS = r"""
((index, selector) => {
  const S = window.__cmdai;
  const w = window.__cmdaiWatch || (window.__cmdaiWatch = { last: 0 });
  if (!w.obs) {
    w.obs = new MutationObserver(() => { w.last = performance.now(); });
    w.obs.observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
  }
  w.last = 0;
  let el = null;
  if (index !== null) el = S && S.els.get(index);
  else if (selector) {
    try { el = document.querySelector(selector); } catch (e) {}
    if (!el) {
      const q = selector.toLowerCase();
      const all = Array.from(document.querySelectorAll('button,a,[role="tab"],[role="button"],summary,label,input[type="submit"],input[type="button"],[onclick],li'));
      const txt = (n) => String(n.innerText || n.getAttribute('aria-label') || n.title || n.value || '').trim().replace(/\s+/g, ' ').toLowerCase();
      const vis = all.filter((n) => n.getBoundingClientRect().width > 4);
      el = vis.find((n) => txt(n) === q) || vis.find((n) => txt(n).includes(q));
    }
  }
  if (!el) return { error: 'missing' };
  if (!el.isConnected) return { error: 'gone' };
  if (el.disabled) return { error: 'disabled' };
  const spot = () => {
    let r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (r.height > window.innerHeight) y = Math.max(r.top, 0) + (Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0)) / 2;
    let v = el.ownerDocument.defaultView;
    while (v && v !== window && v.frameElement) {
      const f = v.frameElement.getBoundingClientRect();
      x += f.left + v.frameElement.clientLeft; y += f.top + v.frameElement.clientTop;
      v = v.parent;
    }
    return { x: Math.round(x), y: Math.round(y), w: r.width, h: r.height };
  };
  let p = spot();
  if (p.x < 0 || p.y < 0 || p.x >= window.innerWidth || p.y >= window.innerHeight) {
    el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    p = spot();
  }
  if (p.w < 1 || p.h < 1) return { error: 'hidden' };
  if (p.x < 0 || p.y < 0 || p.x >= window.innerWidth || p.y >= window.innerHeight) return { error: 'outside' };
  let cover = '';
  if (el.ownerDocument === document && el.getRootNode() === document) {
    const top = document.elementFromPoint(p.x, p.y);
    if (top && top !== el && !el.contains(top) && !top.contains(el) && !(el.labels && Array.from(el.labels).some((l) => l.contains(top)))) {
      cover = '<' + top.tagName.toLowerCase() + (top.id ? '#' + top.id : '') + '> ' + String(top.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 40);
    }
  }
  const label = String(el.innerText || el.getAttribute('aria-label') || el.placeholder || el.value || el.id || el.tagName.toLowerCase()).trim().replace(/\s+/g, ' ').slice(0, 40);
  return { x: p.x, y: p.y, label, cover, tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '' };
})
"""

# Waits until the page stops changing: at once when nothing moves any more,
# and never longer than `cap`, because a game never stops.
SETTLE_JS = r"""
((idle, cap) => new Promise((done) => {
  const w = window.__cmdaiWatch || { last: 0 };
  const t0 = performance.now();
  const look = () => {
    const now = performance.now();
    if (now - t0 >= cap || (w.last ? now - w.last >= 90 : now - t0 >= idle)) return done(true);
    setTimeout(look, 25);
  };
  look();
}))
"""

# Selects what is in the focused field, so that typing replaces it.
SELECT_ALL_JS = r"""
(() => {
  let el = document.activeElement;
  while (el && (el.shadowRoot || el.tagName === 'IFRAME')) {
    const inner = el.shadowRoot ? el.shadowRoot.activeElement : el.contentDocument && el.contentDocument.activeElement;
    if (!inner) break;
    el = inner;
  }
  if (!el) return false;
  if (el.select) { el.select(); return true; }
  if (el.isContentEditable) {
    const s = el.ownerDocument.defaultView.getSelection();
    s.selectAllChildren(el);
    return true;
  }
  return false;
})()
"""

# Fields that take a value but no typed text, and drop-down lists.
SET_VALUE_JS = r"""
((index, selector, value) => {
  let el = index !== null ? window.__cmdai && window.__cmdai.els.get(index) : null;
  if (!el && selector) { try { el = document.querySelector(selector); } catch (e) {} }
  if (!el || !el.isConnected) return { error: 'missing' };
  if (el.disabled) return { error: 'disabled' };
  if (el.tagName === 'SELECT') {
    const q = String(value).trim().toLowerCase();
    const opts = Array.from(el.options);
    const o = opts.find((x) => x.text.trim().toLowerCase() === q || x.value.toLowerCase() === q) || opts.find((x) => q && x.text.toLowerCase().includes(q));
    if (!o) return { error: 'option', options: opts.slice(0, 12).map((x) => x.text.trim()) };
    o.selected = true;
  } else {
    const proto = el.ownerDocument.defaultView[el.tagName === 'TEXTAREA' ? 'HTMLTextAreaElement' : 'HTMLInputElement'].prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  }
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  return { label: el.tagName === 'SELECT' ? el.selectedOptions[0].text.trim() : el.value };
})
"""
