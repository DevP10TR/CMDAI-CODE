"""The Live Browser window of the terminal app: what the agent does in the headless browser.

It shows the page with the agent's cursor, the report of the last task and the
gallery of the last screenshots. Closing the window never stops the agent.
"""

from __future__ import annotations

import http.server
import json
import os
import socket
import socketserver
import threading
import webbrowser
from typing import Optional

from ..core.window_style import LOGO, PROSE_CSS, THEME_BUTTON, from_this_window, render_window, save_window_theme, window_theme
from .engine import get_browser_engine

_CSS = r"""
.omnibox-bar { display: flex; align-items: center; gap: 8px; padding: 7px 12px; border-bottom: 1px solid var(--border-hairline); background: var(--bg-topbar); flex-shrink: 0; }
.chips { display: flex; flex-wrap: wrap; justify-content: center; gap: 7px; margin-top: 14px; }
.chip { height: 26px; padding: 0 11px; border-radius: 999px; border: 1px solid var(--border-hairline); background: var(--bg-card); color: var(--text-secondary); font-family: var(--font-mono); font-size: 11.3px; cursor: pointer; }
.chip:hover { border-color: var(--border-strong); color: var(--text-primary); background: var(--bg-subtle); }
.omnibox {
  flex: 1; min-width: 0; height: 30px; display: flex; align-items: center; gap: 7px;
  padding: 0 4px 0 11px; border-radius: 999px; background: var(--bg-card);
  border: 1px solid var(--border-hairline); box-shadow: var(--shadow-xs); transition: border-color 0.14s ease;
}
.omnibox:focus-within { border-color: var(--accent-blue); }
.omnibox svg { color: var(--text-muted); flex-shrink: 0; }
.omnibox input {
  flex: 1; min-width: 0; border: none; outline: none; background: transparent;
  color: var(--text-primary); font-family: var(--font-mono); font-size: 11.8px;
}
.fav { width: 14px; height: 14px; border-radius: 3px; object-fit: contain; flex-shrink: 0; }
.go-btn {
  width: 22px; height: 22px; border-radius: 50%; border: none; background: var(--bg-subtle);
  color: var(--text-primary); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
}
.go-btn:hover { background: var(--accent-blue); color: #ffffff; }
.go-btn svg { color: inherit; }
.main { flex: 1; min-height: 0; display: flex; padding: 10px; overflow: auto; container-type: size; }
.main > * { margin: auto; }
.empty { display: flex; flex-direction: column; align-items: center; text-align: center; max-width: 360px; padding: 20px; }
.empty-icon {
  width: 48px; height: 48px; border-radius: var(--r-lg); background: var(--bg-card); border: 1px solid var(--border-hairline);
  color: var(--text-secondary); display: inline-flex; align-items: center; justify-content: center; margin-bottom: 12px; box-shadow: var(--shadow-xs);
}
.empty b { font-size: 14px; font-weight: 600; margin-bottom: 5px; }
.empty span { font-size: 12.3px; line-height: 1.5; color: var(--text-secondary); }
.stage {
  --ratio: 1.6;
  position: relative; width: min(100cqw, calc(100cqh * var(--ratio))); aspect-ratio: var(--ratio); flex-shrink: 0;
  border-radius: var(--r-md); overflow: hidden; border: 1px solid var(--border-strong);
  box-shadow: var(--shadow-pop); background: var(--bg-card); line-height: 0;
}
.stage.small { border-radius: var(--r-lg); }
.stage.user { border-color: var(--accent-blue); box-shadow: 0 0 0 2px var(--accent-blue-border); cursor: pointer; }
.stage > img { display: block; width: 100%; height: 100%; object-fit: fill; user-select: none; }
.cursor { position: absolute; top: 0; left: 0; pointer-events: none; z-index: 20; transition: transform 0.34s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.2s ease; will-change: transform; }
.cursor > svg { display: block; filter: drop-shadow(0 4px 6px rgba(0, 0, 0, 0.52)); transition: transform 0.12s ease; transform-origin: 2px 3px; }
.cursor.pressing > svg { transform: scale(0.88); }
.whisper {
  position: absolute; top: 18px; left: 18px; display: inline-flex; align-items: center; gap: 7px;
  padding: 4px 10px; border-radius: var(--r-sm); background: rgba(18, 18, 22, 0.72); backdrop-filter: blur(10px);
  border: 1px solid rgba(255, 255, 255, 0.09); color: #e4e4e7; font-size: 11.5px; line-height: 1.3;
  white-space: nowrap; max-width: 240px; overflow: hidden; box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
}
.whisper.flip-left { left: auto; right: 10px; }
.whisper.flip-top { top: -32px; }
#wht { overflow: hidden; text-overflow: ellipsis; }
.dots { display: inline-flex; gap: 3px; }
.dots i { width: 4px; height: 4px; border-radius: 50%; background: #ffffff; display: block; animation: wp 1.15s ease-in-out infinite; }
.dots i:nth-child(2) { animation-delay: 0.18s; }
.dots i:nth-child(3) { animation-delay: 0.36s; }
@keyframes wp { 0%, 100% { opacity: 0.22; transform: scale(0.85); } 50% { opacity: 0.95; transform: scale(1.1); } }
.tap { position: absolute; width: 0; height: 0; pointer-events: none; z-index: 15; }
.tap.active::before, .tap.active::after { content: ""; position: absolute; top: 0; left: 0; border-radius: 50%; transform: translate(-50%, -50%) scale(0.2); }
.tap.active::before { width: 46px; height: 46px; background: radial-gradient(circle, rgba(255, 255, 255, 0.55) 0%, rgba(255, 255, 255, 0.12) 48%, transparent 72%); border: 1.5px solid rgba(255, 255, 255, 0.78); animation: tb1 0.48s cubic-bezier(0.16, 1, 0.3, 1) forwards; }
.tap.active::after { width: 68px; height: 68px; border: 1.2px solid rgba(255, 255, 255, 0.45); animation: tb2 0.58s cubic-bezier(0.16, 1, 0.3, 1) forwards; }
@keyframes tb1 { 0% { opacity: 0.95; transform: translate(-50%, -50%) scale(0.22); } 100% { opacity: 0; transform: translate(-50%, -50%) scale(1.15); } }
@keyframes tb2 { 0% { opacity: 0.7; transform: translate(-50%, -50%) scale(0.25); } 100% { opacity: 0; transform: translate(-50%, -50%) scale(1.25); } }
.shutter { position: absolute; inset: 0; pointer-events: none; z-index: 28; opacity: 0; background: rgba(255, 255, 255, 0.48); }
.shutter.active { animation: shut 0.28s cubic-bezier(0.22, 1, 0.36, 1) forwards; }
@keyframes shut { 0% { opacity: 0.48; } 100% { opacity: 0; } }
.card {
  width: 100%; max-width: 680px; background: var(--bg-card); border: 1px solid var(--border-hairline);
  border-radius: var(--r-md); padding: 18px 20px; box-shadow: var(--shadow-sm); display: flex; flex-direction: column; gap: 12px;
}
.card-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.card-title { font-size: 14px; font-weight: 650; display: flex; align-items: center; gap: 8px; min-width: 0; }
.card-title span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.tags .cap-tag { max-width: 100%; overflow: hidden; text-overflow: ellipsis; }
.card .assistant-body { font-size: 13.2px; line-height: 1.6; overflow-x: auto; }
.fold { border: 1px solid var(--border-hairline); border-radius: var(--r-sm); background: var(--bg-app); overflow: hidden; }
.fold summary { cursor: pointer; padding: 8px 12px; font-size: 12px; font-weight: 600; color: var(--text-secondary); }
.fold ol { padding: 2px 14px 10px 32px; font-size: 12.2px; line-height: 1.5; color: var(--text-secondary); display: flex; flex-direction: column; gap: 4px; overflow-wrap: anywhere; }
.fold li.bad, .console-list .bad { color: var(--accent-red); }
.gallery { width: 100%; max-width: 1080px; margin: 0 auto; display: flex; flex-direction: column; gap: 12px; }
.gallery .card { max-width: none; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(250px, 100%), 1fr)); gap: 12px; }
.shot-card {
  background: var(--bg-card); border: 1px solid var(--border-hairline); border-radius: var(--r-md); overflow: hidden;
  box-shadow: var(--shadow-xs); cursor: pointer; display: flex; flex-direction: column; text-align: left; color: inherit;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
}
.shot-card:hover { border-color: var(--border-strong); box-shadow: var(--shadow-pop); }
.shot-thumb { width: 100%; aspect-ratio: 16 / 10; background: var(--bg-subtle); border-bottom: 1px solid var(--border-hairline); display: flex; align-items: center; justify-content: center; padding: 8px; }
.shot-thumb img { max-width: 100%; max-height: 100%; object-fit: contain; display: block; border-radius: var(--r-xs); }
.shot-meta { padding: 9px 12px; display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.shot-meta b { font-size: 12.6px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.console-bar { border-top: 1px solid var(--border-hairline); background: var(--bg-card); flex-shrink: 0; }
.console-bar summary { padding: 6px 12px; font-size: 11.5px; font-weight: 600; color: var(--text-secondary); display: flex; align-items: center; justify-content: space-between; cursor: pointer; list-style: none; }
.console-bar summary::-webkit-details-marker { display: none; }
.console-list { max-height: 150px; overflow-y: auto; padding: 6px 12px 10px; font-family: var(--font-mono); font-size: 11.2px; border-top: 1px solid var(--border-hairline); background: var(--bg-app); color: var(--text-secondary); display: flex; flex-direction: column; gap: 4px; overflow-wrap: anywhere; }
.preview { position: absolute; inset: 0; z-index: 60; background: var(--bg-stage); display: flex; flex-direction: column; }
@media (max-width: 480px) { .card { padding: 14px; } .main { padding: 8px; } }
"""

_BODY = f"""<div class="app-shell">
  <header class="topbar">
    <div class="top-left">
      {LOGO}
      <h1 id="win-title" class="win-title">Browser</h1>
    </div>
    <div class="top-right">
      <button id="take" class="top-btn" type="button" title="Take manual control of the browser">Take Control</button>
      <button id="stop" class="top-btn" type="button" title="Close headless browser">Stop</button>
      {THEME_BUTTON}
    </div>
  </header>
  <div class="omnibox-bar">
    <button id="reload" class="top-btn icon ghost" type="button" title="Reload page" aria-label="Reload page">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8.1 8.1 0 0 0 -15.5 -2m-.5 -4v4h4"/><path d="M4 13a8.1 8.1 0 0 0 15.5 2m.5 4v-4h-4"/></svg>
    </button>
    <div class="omnibox">
      <img id="fav" class="fav hidden" alt="" />
      <svg id="globe" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8"/><path d="M3.6 15h16.8"/><path d="M11.5 3a17 17 0 0 0 0 18"/><path d="M12.5 3a17 17 0 0 1 0 18"/></svg>
      <input id="url" type="text" aria-label="Address" placeholder="Enter URL (e.g. http://127.0.0.1:3000)..." />
      <button id="go" class="go-btn" type="button" title="Navigate" aria-label="Navigate">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M13 6l6 6l-6 6"/></svg>
      </button>
    </div>
  </div>
  <main class="main">
    <div id="empty" class="empty">
      <div class="empty-icon"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8"/><path d="M3.6 15h16.8"/><path d="M11.5 3a17 17 0 0 0 0 18"/><path d="M12.5 3a17 17 0 0 1 0 18"/></svg></div>
      <b>Open a page</b>
      <span id="empty-text">Enter an address above, or let the agent open a page. It runs in the background and does not move your mouse.</span>
      <div class="chips">
        <button class="chip" type="button" data-url="http://127.0.0.1:3000">localhost:3000</button>
        <button class="chip" type="button" data-url="http://127.0.0.1:5173">localhost:5173</button>
        <button class="chip" type="button" data-url="http://127.0.0.1:8787">localhost:8787</button>
      </div>
    </div>
    <div id="summary" class="card hidden">
      <div class="card-head">
        <div class="card-title"><img id="sum-fav" class="fav hidden" alt="" /><span id="sum-title"></span></div>
        <button id="sum-reopen" class="top-btn" type="button">Reopen URL</button>
      </div>
      <div id="sum-tags" class="tags"></div>
      <div id="sum-body" class="assistant-body"></div>
      <details id="sum-steps" class="fold"><summary></summary><ol></ol></details>
      <details id="sum-errors" class="fold"><summary></summary><ol></ol></details>
    </div>
    <div id="gallery" class="gallery hidden">
      <div class="card">
        <div class="card-head"><div class="card-title"><img id="sg-fav" class="fav hidden" alt="" /><span id="sg-title"></span></div></div>
        <div id="sg-tags" class="tags"></div>
        <div id="sg-body" class="assistant-body"></div>
      </div>
      <div id="sg-grid" class="grid"></div>
    </div>
    <div id="stage" class="stage hidden">
      <img id="img" alt="Live browser" draggable="false" />
      <div id="shutter" class="shutter"></div>
      <div id="tap" class="tap"></div>
      <div id="cur" class="cursor">
        <svg width="22" height="22" viewBox="0 0 24 24"><path d="M 2,3.0 C 2,1.1 4.1,0.3 5.5,1.5 L 18.0,12.2 C 19.6,13.6 18.8,16.2 16.7,16.4 L 11.8,16.7 C 10.1,16.8 8.6,17.5 7.4,18.7 L 5.0,21.0 C 3.6,22.3 2,21.3 2,19.4 Z" fill="#09090b" stroke="#ffffff" stroke-width="2.0" stroke-linejoin="round" stroke-linecap="round"/></svg>
        <div id="wh" class="whisper hidden"><span class="dots"><i></i><i></i><i></i></span><span id="wht">Thinking</span></div>
      </div>
    </div>
  </main>
  <details id="console" class="console-bar">
    <summary><span>Console</span><span id="cons-tag" class="cap-tag">0 errors</span></summary>
    <div id="cons-list" class="console-list"></div>
  </details>
  <div id="preview" class="preview hidden">
    <header class="topbar">
      <div class="top-left"><button id="lb-close" class="top-btn" type="button">← Gallery</button></div>
      <div class="shot-info"><span id="lb-title" class="shot-title"></span><span id="lb-dims" class="shot-dims"></span></div>
      <div class="top-right">
        <button id="lb-prev" class="top-btn icon" type="button" title="Previous (Left arrow)" aria-label="Previous">←</button>
        <span id="lb-count" class="shot-count"></span>
        <button id="lb-next" class="top-btn icon" type="button" title="Next (Right arrow)" aria-label="Next">→</button>
        <button id="lb-zoom" class="top-btn" type="button">100%</button>
        <a id="lb-dl" class="top-btn" href="#">Download</a>
      </div>
    </header>
    <div id="lb-stage" class="shot-stage"><div class="shot-frame"><img id="lb-img" alt="Screenshot" draggable="false" /></div></div>
  </div>
</div>"""

_JS = r"""
  const $ = (id) => document.getElementById(id);
  const show = (el, on) => el.classList.toggle('hidden', !on);
  const post = (path, body) => fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }).then((r) => r.json()).catch(() => ({}));
  const img = $('img'), cur = $('cur'), tap = $('tap'), wh = $('wh'), stage = $('stage'), urlInp = $('url'), preview = $('preview');
  let lastFrame = -1, lastClick = -1, lastCap = -1, savedUntil = 0, savedText = '', bw = 1280, bh = 800, takeCtrl = false;
  let lastCur = { x: 640, y: 400 }, reportKey = '', consKey = '', shots = [], shotIndex = 0;
  let pageTheme = document.documentElement.getAttribute('data-theme');

  function icon(el, src, other) {
    if (el.dataset.src === (src || '')) return;
    el.dataset.src = src || '';
    const done = (ok) => { show(el, ok); if (other) other.style.display = ok ? 'none' : ''; };
    el.onload = () => done(true);
    el.onerror = () => done(false);
    if (src) el.src = src; else done(false);
  }
  function tags(host, list) {
    host.replaceChildren(...list.filter(Boolean).map(([text, cls]) => {
      const t = document.createElement('span'); t.className = `cap-tag ${cls || ''}`; t.textContent = text; return t;
    }));
  }
  function fold(host, title, list, bad) {
    show(host, list.length > 0);
    host.querySelector('summary').textContent = `${title} (${list.length})`;
    host.querySelector('ol').replaceChildren(...list.map((text) => {
      const li = document.createElement('li'); li.textContent = text;
      if (bad || / failed\b/.test(text)) li.className = 'bad';
      return li;
    }));
  }
  const count = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const facts = (c) => [c.device, c.width && c.height ? `${c.width}×${c.height}` : '', c.size_bytes ? `${Math.max(1, Math.round(c.size_bytes / 1024))} KB` : ''].filter(Boolean).join(' · ');

  function openShot(i) {
    if (!shots.length) return;
    shotIndex = (i + shots.length) % shots.length;
    const c = shots[shotIndex], src = `/api/shot/${shotIndex}?v=${encodeURIComponent(reportKey)}`;
    $('lb-img').src = src;
    $('lb-dl').href = src;
    $('lb-dl').download = `${(c.label || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'screenshot'}.png`;
    $('lb-title').textContent = c.label || 'Screenshot';
    $('lb-dims').textContent = facts(c);
    $('lb-count').textContent = `${shotIndex + 1} / ${shots.length}`;
    zoom(false);
    show(preview, true);
  }
  function zoom(on) {
    $('lb-stage').classList.toggle('zoomed', on);
    $('lb-zoom').textContent = on ? 'Fit' : '100%';
  }
  const toggleZoom = () => zoom(!$('lb-stage').classList.contains('zoomed'));
  $('lb-close').onclick = () => show(preview, false);
  $('lb-prev').onclick = () => openShot(shotIndex - 1);
  $('lb-next').onclick = () => openShot(shotIndex + 1);
  $('lb-img').onclick = toggleZoom;
  $('lb-zoom').onclick = toggleZoom;
  document.addEventListener('keydown', (e) => {
    if (preview.classList.contains('hidden')) return;
    if (e.key === 'Escape') show(preview, false);
    else if (e.key === 'ArrowLeft') openShot(shotIndex - 1);
    else if (e.key === 'ArrowRight') openShot(shotIndex + 1);
  });

  function showReport(s) {
    $('sum-title').textContent = s.title || s.url || 'Browser session';
    icon($('sum-fav'), s.favicon);
    const errors = s.errors || [];
    tags($('sum-tags'), [
      s.failed && ['Failed', 'red'], s.model && [s.model], [count(s.steps_count || 0, 'step')], [`${s.elapsed || 0}s`],
      [count(s.console_errors || 0, 'error'), s.console_errors ? 'red' : ''],
    ]);
    if (s.summary_html) $('sum-body').innerHTML = s.summary_html; else $('sum-body').textContent = s.summary || '';
    fold($('sum-steps'), 'Steps', s.steps || []);
    fold($('sum-errors'), 'Errors on the page', errors, true);
    $('sum-reopen').onclick = () => { if (s.url) { urlInp.value = s.url; openUrl(); } };
  }
  function showGallery(s) {
    shots = s.captures;
    $('sg-title').textContent = s.title || s.url || 'Screenshots';
    icon($('sg-fav'), s.favicon);
    tags($('sg-tags'), [s.model && [s.model], [count(s.count || shots.length, 'capture')], s.elapsed !== undefined && [`${s.elapsed}s`]]);
    if (s.summary_html) $('sg-body').innerHTML = s.summary_html; else $('sg-body').textContent = s.summary || '';
    $('sg-grid').replaceChildren(...shots.map((c, i) => {
      const card = document.createElement('button'); card.type = 'button'; card.className = 'shot-card'; card.onclick = () => openShot(i);
      const thumb = document.createElement('div'); thumb.className = 'shot-thumb';
      const pic = document.createElement('img'); pic.src = `/api/shot/${i}?v=${encodeURIComponent(reportKey)}`; pic.alt = c.label || `Capture ${i + 1}`; pic.loading = 'lazy';
      thumb.append(pic);
      const meta = document.createElement('div'); meta.className = 'shot-meta';
      const name = document.createElement('b'); name.textContent = c.label || `Capture ${i + 1}`;
      const sub = document.createElement('span'); sub.className = 'shot-dims'; sub.textContent = facts(c);
      meta.append(name, sub); card.append(thumb, meta);
      return card;
    }));
  }

  function placeCursor() {
    const r = img.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const px = Math.round((Number(lastCur.x || 0) / bw) * r.width), py = Math.round((Number(lastCur.y || 0) / bh) * r.height);
    cur.style.transform = `translate3d(${px}px,${py}px,0)`;
    cur.style.opacity = takeCtrl ? '0.25' : '1';
    wh.classList.toggle('flip-left', px > r.width - Math.min(240, Math.round(r.width * 0.48)));
    wh.classList.toggle('flip-top', py > r.height - 64);
  }
  img.addEventListener('load', placeCursor);
  window.addEventListener('resize', placeCursor);

  function apply(st) {
    if (st.theme && st.theme !== pageTheme) { pageTheme = st.theme; applyTheme(st.theme); }
    $('win-title').textContent = st.mode === 'shots' ? 'Shots' : 'Browser';
    document.title = st.mode === 'shots' ? 'CMDAI CODE · Live Shots' : 'CMDAI CODE · Live Browser';
    bw = st.width || 1280; bh = st.height || 800; takeCtrl = !!st.take_control;
    stage.style.setProperty('--ratio', bw / bh);
    stage.classList.toggle('small', !!st.device && st.device !== 'desktop');
    stage.classList.toggle('user', takeCtrl);
    if (st.url && document.activeElement !== urlInp) urlInp.value = st.url;
    const run = !!(st.running && st.has_frame), last = run ? null : st.last_session;
    icon($('fav'), st.favicon || (last && last.favicon), $('globe'));
    const gallery = !!(last && last.mode === 'shots' && (last.captures || []).length);
    const report = !!(last && !gallery && last.summary);
    if (run) { show(preview, false); reportKey = ''; }
    const key = last ? `${last.url}|${last.elapsed}|${last.steps_count}|${last.count || 0}` : '';
    if (key && key !== reportKey) { reportKey = key; if (gallery) showGallery(last); else if (report) showReport(last); }
    show($('empty'), !run && !gallery && !report);
    show($('summary'), report);
    show($('gallery'), gallery);
    show(stage, run);
    show($('console'), !gallery);
    $('take').classList.toggle('active', takeCtrl);
    $('take').textContent = takeCtrl ? 'Release Control' : 'Take Control';

    const logs = st.console_logs || [], errors = st.console_errors || 0;
    const ck = `${st.console_count}|${errors}|${logs.length ? logs[logs.length - 1].ts : ''}`;
    if (ck !== consKey) {
      consKey = ck;
      $('cons-tag').textContent = count(errors, 'error');
      $('cons-tag').classList.toggle('red', errors > 0);
      $('cons-list').replaceChildren(...(logs.length ? logs : [{ level: '', text: 'No console output yet.' }]).map((l) => {
        const row = document.createElement('div'); row.textContent = l.level ? `[${l.level}] ${l.text}` : l.text;
        if (l.level === 'error' || l.level === 'exception') row.className = 'bad';
        return row;
      }));
    }
    if (run && st.frame_seq !== lastFrame) { lastFrame = st.frame_seq; img.src = `/api/frame?seq=${lastFrame}`; }
    if (typeof st.capture_seq === 'number') {
      if (lastCap >= 0 && st.capture_seq > lastCap) {
        $('shutter').classList.remove('active'); void $('shutter').offsetWidth; $('shutter').classList.add('active');
        savedText = `Saved · ${st.capture_label || 'Screenshot'}`; savedUntil = Date.now() + 1200;
      }
      lastCap = st.capture_seq;
    }
    if (!run || !st.cursor) return;
    lastCur = st.cursor;
    placeCursor();
    const saved = Date.now() < savedUntil && !takeCtrl;
    const talk = saved || !!(lastCur.label && lastCur.state !== 'idle' && !takeCtrl);
    show(wh, talk);
    if (talk) $('wht').textContent = saved ? savedText : lastCur.label;
    const clicks = lastCur.click_seq || 0;
    if (lastClick >= 0 && clicks > lastClick) {
      cur.classList.add('pressing'); setTimeout(() => cur.classList.remove('pressing'), 180);
      const r = img.getBoundingClientRect();
      tap.style.left = `${Math.round((lastCur.x / bw) * r.width)}px`;
      tap.style.top = `${Math.round((lastCur.y / bh) * r.height)}px`;
      tap.classList.remove('active'); void tap.offsetWidth; tap.classList.add('active');
    }
    lastClick = clicks;
  }
  let gone = 0;
  async function poll() {
    try {
      const r = await fetch('/api/state');
      if (r.ok) apply(await r.json());
      gone = 0;
    } catch (_) {
      if (++gone === 4) {
        $('empty-text').textContent = 'CMDAI CODE is not running any more. You can close this tab.';
      }
    }
  }
  (async function loop() { await poll(); setTimeout(loop, document.hidden ? 1500 : gone > 4 ? 3000 : 200); })();

  async function openUrl() {
    const url = urlInp.value.trim();
    if (!url) return;
    urlInp.blur();
    const res = await post('/api/open', { url });
    if (res.success === false) $('empty-text').textContent = res.error || 'The page did not open.';
    poll();
  }
  document.querySelectorAll('.chip').forEach((b) => { b.onclick = () => { urlInp.value = b.dataset.url; openUrl(); }; });
  $('go').onclick = openUrl;
  $('reload').onclick = openUrl;
  urlInp.onkeydown = (e) => { if (e.key === 'Enter') openUrl(); };
  $('take').onclick = async () => { await post('/api/take-control', { enabled: !takeCtrl }); poll(); };
  $('stop').onclick = async () => { await post('/api/close'); lastFrame = -1; poll(); };
  img.onclick = async (e) => {
    const r = img.getBoundingClientRect();
    if (!takeCtrl || !r.width) return;
    await post('/api/click', { x: Math.round(((e.clientX - r.left) / r.width) * bw), y: Math.round(((e.clientY - r.top) / r.height) * bh) });
    poll();
  };
  let wheelBusy = false;
  img.addEventListener('wheel', async (e) => {
    if (!takeCtrl) return;
    e.preventDefault();
    if (wheelBusy) return;
    wheelBusy = true;
    await post('/api/scroll', { direction: e.deltaY < 0 ? 'up' : 'down', amount: Math.min(800, Math.max(220, Math.abs(Math.round(e.deltaY * 2.5)))) });
    wheelBusy = false;
    poll();
  }, { passive: false });
"""


_VIEWER_SERVER: Optional[socketserver.ThreadingTCPServer] = None
_VIEWER_PORT: int = 0
_VIEWER_LOCK = threading.Lock()


class _ViewerHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_json(self, obj: dict, status: int = 200) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        eng = get_browser_engine()
        if path in ("/", "/index.html"):
            raw = render_window("CMDAI CODE · Live Browser", _BODY, PROSE_CSS + _CSS, _JS).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif path == "/api/state":
            eng.note_viewer()
            self._send_json({**eng.get_state(), "theme": window_theme()})
        elif path == "/api/frame":
            frame = eng.latest_frame
            if not frame:
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(frame)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(frame)
        elif path.startswith("/api/shot/"):
            raw_idx = path[len("/api/shot/"):].strip("/")
            ls = getattr(eng, "last_session", None)
            caps = ls.get("captures") if isinstance(ls, dict) and ls.get("mode") == "shots" else None
            try:
                idx = int(raw_idx)
            except (TypeError, ValueError):
                idx = -1
            if not isinstance(caps, list) or idx < 0 or idx >= len(caps):
                self.send_response(404)
                self.end_headers()
                return
            shot_path = str((caps[idx] or {}).get("path") or "").strip()
            if not shot_path or not os.path.isfile(shot_path):
                self.send_response(404)
                self.end_headers()
                return
            try:
                with open(shot_path, "rb") as f:
                    data = f.read()
            except OSError:
                self.send_response(500)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if not from_this_window(self.headers):
            self._send_json({"ok": False}, status=403)
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
        eng = get_browser_engine()
        if path == "/api/theme":
            self._send_json({"theme": save_window_theme(body.get("theme"))})
        elif path == "/api/open":
            self._send_json(eng.open_url(str(body.get("url") or "")))
        elif path == "/api/take-control":
            self._send_json(eng.set_take_control(bool(body.get("enabled", False))))
        elif path == "/api/click":
            self._send_json(eng.click(x=int(body.get("x", 0)), y=int(body.get("y", 0)), from_user=True))
        elif path == "/api/scroll":
            self._send_json(eng.scroll(direction=str(body.get("direction") or "down"), amount=int(body.get("amount") or 420)))
        elif path == "/api/close":
            self._send_json(eng.close())
        else:
            self._send_json({"ok": False}, status=404)


def ensure_viewer_server() -> str:
    global _VIEWER_SERVER, _VIEWER_PORT
    with _VIEWER_LOCK:
        if _VIEWER_SERVER is None:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                _VIEWER_PORT = int(s.getsockname()[1])
            srv = socketserver.ThreadingTCPServer(("127.0.0.1", _VIEWER_PORT), _ViewerHandler)
            srv.daemon_threads = True
            threading.Thread(target=srv.serve_forever, daemon=True, name="cmdai-browser-viewer").start()
            _VIEWER_SERVER = srv
        return f"http://127.0.0.1:{_VIEWER_PORT}/"


def open_live_browser_viewer(open_browser: bool = True) -> str:
    url = ensure_viewer_server()
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    return url
