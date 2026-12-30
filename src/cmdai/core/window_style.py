"""One look for every window the app opens in a web browser.

The colours, rounding and shadows are those of the web UI (web/ui/styles.css),
kept here because the web UI may not be installed.
"""

from __future__ import annotations

import html
import json
from typing import Any
from urllib.parse import urlparse

TOKENS_CSS = r"""
:root,
[data-theme="light"] {
  --bg-app: #f4f5f7;
  --bg-sidebar: #f4f5f7;
  --bg-topbar: #f4f5f7;
  --bg-stage: #fafbfc;
  --bg-card: #ffffff;
  --bg-elevated: #ffffff;
  --bg-subtle: #eff1f5;
  --bg-hover: rgba(15, 23, 42, 0.05);
  --bg-active-row: #e7e8ec;
  --border-hairline: #e4e7ec;
  --border-strong: #cfd5e1;
  --text-primary: #111827;
  --text-secondary: #4b5563;
  --text-muted: #6b7280;
  --accent-blue: #2563eb;
  --accent-blue-hover: #1d4ed8;
  --accent-blue-soft: #eff6ff;
  --accent-blue-border: #bfdbfe;
  --accent-text: #1d4ed8;
  --accent-green: #15803d;
  --accent-green-soft: #dcfce7;
  --accent-red: #dc2626;
  --accent-red-soft: #fee2e2;
  --shadow-xs: 0 1px 2px rgba(15, 23, 42, 0.04);
  --shadow-sm: 0 2px 10px rgba(15, 23, 42, 0.05);
  --shadow-pop: 0 10px 30px rgba(15, 23, 42, 0.10), 0 1px 4px rgba(15, 23, 42, 0.05);
  --shadow-modal: 0 24px 60px rgba(15, 23, 42, 0.16), 0 2px 8px rgba(15, 23, 42, 0.06);
  --modal-backdrop: rgba(15, 23, 42, 0.28);
  --r-xs: 6px;
  --r-sm: 10px;
  --r-md: 14px;
  --r-lg: 20px;
  --font-sans: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  --font-mono: "JetBrains Mono", "Cascadia Mono", Consolas, monospace;
  color-scheme: light;
  --checker-a: #f8fafc;
  --checker-b: #f1f5f9;
  --code-bg: #f6f8fa;
}
[data-theme="dark"] {
  --bg-app: #09090b;
  --bg-sidebar: #0c0c0f;
  --bg-topbar: #0e0e12;
  --bg-stage: #111115;
  --bg-card: #17171c;
  --bg-elevated: #1c1c22;
  --bg-subtle: #1f1f27;
  --bg-hover: rgba(255, 255, 255, 0.06);
  --bg-active-row: #24242b;
  --border-hairline: #23232b;
  --border-strong: #32323e;
  --text-primary: #f4f4f5;
  --text-secondary: #a1a1aa;
  --text-muted: #71717a;
  --accent-blue: #3b82f6;
  --accent-blue-hover: #60a5fa;
  --accent-blue-soft: rgba(59, 130, 246, 0.14);
  --accent-blue-border: rgba(59, 130, 246, 0.34);
  --accent-text: #93c5fd;
  --accent-green: #34d399;
  --accent-green-soft: rgba(52, 211, 153, 0.14);
  --accent-red: #f87171;
  --accent-red-soft: rgba(248, 113, 113, 0.14);
  --shadow-xs: 0 1px 2px rgba(0, 0, 0, 0.32);
  --shadow-sm: 0 2px 10px rgba(0, 0, 0, 0.36);
  --shadow-pop: 0 12px 32px rgba(0, 0, 0, 0.56);
  --shadow-modal: 0 24px 64px rgba(0, 0, 0, 0.65);
  --modal-backdrop: rgba(0, 0, 0, 0.66);
  color-scheme: dark;
  --checker-a: #121217;
  --checker-b: #16161d;
  --code-bg: #0c0c0f;
}
"""

BASE_CSS = r"""
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  height: 100%;
  background: var(--bg-sidebar);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 13.5px;
  -webkit-font-smoothing: antialiased;
}
body { display: flex; flex-direction: column; overflow: hidden; padding: 8px; }
::-webkit-scrollbar { width: 6px; height: 6px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: var(--border-strong); border-radius: 999px; }
.hidden { display: none !important; }
button, input { font-family: inherit; }
:focus-visible { outline: 2px solid var(--accent-blue); outline-offset: 1px; }
.app-shell {
  flex: 1; min-height: 0; display: flex; flex-direction: column; position: relative;
  background: var(--bg-stage); border: 1px solid var(--border-hairline);
  border-radius: 18px; overflow: hidden;
}
.topbar {
  min-height: 48px; padding: 6px 10px 6px 14px;
  display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; flex-shrink: 0;
}
.top-left { display: flex; align-items: center; gap: 10px; min-width: 0; }
.top-right { display: flex; align-items: center; gap: 2px; flex-shrink: 0; }
.win-title { font-size: 14px; font-weight: 600; white-space: nowrap; }
.logo-host { display: inline-flex; flex-shrink: 0; color: var(--text-primary); }
.logo-mark { width: 25px; height: 25px; overflow: visible; }
.lm-p { stroke: var(--accent-blue); }
.top-btn {
  height: 28px; padding: 0 11px; border-radius: 999px;
  border: 1px solid var(--border-hairline); background: var(--bg-card);
  color: var(--text-primary); font-size: 12px; font-weight: 500; white-space: nowrap;
  cursor: pointer; text-decoration: none; display: inline-flex; align-items: center;
  justify-content: center; gap: 5px; flex-shrink: 0;
  transition: border-color 0.12s ease, background 0.12s ease;
}
.top-btn:hover { border-color: var(--border-strong); background: var(--bg-subtle); }
.topbar .top-btn, .top-btn.ghost { background: transparent; border-color: transparent; color: var(--text-secondary); }
.topbar .top-btn:hover, .top-btn.ghost:hover { background: var(--bg-hover); color: var(--text-primary); }
[data-theme="light"] .for-dark, [data-theme="dark"] .for-light { display: none; }
.top-btn.active, .topbar .top-btn.active { border-color: var(--accent-blue); background: var(--accent-blue-soft); color: var(--accent-text); }
.top-btn.icon { width: 28px; padding: 0; }
.cap-tag {
  font-size: 10.5px; font-weight: 600; padding: 2px 7px; border-radius: var(--r-xs);
  background: var(--bg-subtle); border: 1px solid var(--border-hairline);
  color: var(--text-secondary); white-space: nowrap; flex-shrink: 0;
}
.cap-tag.blue { background: var(--accent-blue-soft); border-color: var(--accent-blue-border); color: var(--accent-text); }
.cap-tag.red { background: var(--accent-red-soft); border-color: transparent; color: var(--accent-red); }
.shot-stage {
  flex: 1; min-height: 0; overflow: auto; display: flex; padding: 20px;
  background:
    repeating-conic-gradient(var(--checker-b) 0% 25%, transparent 0% 50%) 0 0 / 20px 20px,
    var(--checker-a);
}
.shot-frame {
  margin: auto; display: inline-flex; border-radius: var(--r-md); overflow: hidden;
  border: 1px solid var(--border-hairline); box-shadow: var(--shadow-pop); background: var(--bg-card);
}
.shot-frame img {
  display: block; max-width: calc(100vw - 58px); max-height: calc(100vh - 148px);
  width: auto; height: auto; cursor: zoom-in; user-select: none;
}
.shot-stage.zoomed .shot-frame img { max-width: none; max-height: none; cursor: zoom-out; }
.shot-info { flex: 1; min-width: 0; display: flex; align-items: center; justify-content: center; gap: 8px; }
.shot-title { font-size: 12.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.shot-dims, .shot-count { font-family: var(--font-mono); font-size: 11.3px; color: var(--text-muted); white-space: nowrap; }
@media (max-width: 820px) {
  .topbar { flex-wrap: wrap; }
  .topbar .top-left { flex: 1; }
  .shot-info { order: 3; flex-basis: 100%; justify-content: flex-start; }
}
@media (max-width: 720px) {
  body { padding: 0; }
  .app-shell { border-radius: 0; border: none; }
  .shot-stage { padding: 12px; }
  .shot-frame img { max-width: calc(100vw - 26px); }
}
@media (max-width: 480px) {
  .topbar .top-right { flex-wrap: wrap; }
  .top-btn { height: 32px; }
  .top-btn.icon { width: 32px; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation-duration: 0.01ms !important; animation-iteration-count: 1 !important; transition-duration: 0.01ms !important; }
}
"""

# Formatted text: headings, lists, tables and code.
PROSE_CSS = r"""
.assistant-body {
    font-size: 14px;
    line-height: 1.68;
    color: var(--text-primary);
    word-break: break-word;
}
.assistant-body p { margin: 0 0 10px 0; }
.assistant-body p:last-child { margin-bottom: 0; }
.assistant-body h1, .assistant-body h2, .assistant-body h3, .assistant-body h4 {
    font-weight: 650;
    color: var(--text-primary);
    margin: 14px 0 6px 0;
    line-height: 1.35;
}
.assistant-body h1 { font-size: 17px; }
.assistant-body h2 { font-size: 15.5px; }
.assistant-body h3 { font-size: 14.5px; }
.assistant-body h4 { font-size: 13.8px; }
.assistant-body ul, .assistant-body ol {
    margin: 6px 0 10px 20px;
    display: flex;
    flex-direction: column;
    gap: 4px;
}
.assistant-body blockquote {
    border-left: 3px solid var(--border-strong);
    padding: 4px 12px;
    margin: 8px 0;
    color: var(--text-secondary);
    background: var(--bg-subtle);
    border-radius: 0 var(--r-xs) var(--r-xs) 0;
}
.assistant-body hr {
    border: none;
    border-top: 1px solid var(--border-hairline);
    margin: 12px 0;
}
.assistant-body a {
    color: var(--accent-blue);
    text-decoration: none;
}
.assistant-body a:hover { text-decoration: underline; }
.assistant-body table {
    width: 100%;
    border-collapse: collapse;
    margin: 10px 0;
    font-size: 13px;
}
.assistant-body th, .assistant-body td {
    border: 1px solid var(--border-hairline);
    padding: 6px 10px;
    text-align: left;
}
.assistant-body th {
    background: var(--bg-subtle);
    font-weight: 600;
}
.assistant-body code:not(pre code), .msg-user-bubble code:not(pre code) {
    font-family: var(--font-mono);
    font-size: 12.2px;
    background: var(--bg-subtle);
    padding: 1px 5px;
    border-radius: var(--r-xs);
    border: 1px solid var(--border-hairline);
}
.code-wrap {
    margin: 10px 0;
    border-radius: var(--r-sm);
    border: 1px solid var(--border-hairline);
    background: var(--code-bg);
    overflow: hidden;
}
.code-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 5px 12px;
    font-family: var(--font-mono);
    font-size: 11px;
    color: var(--text-muted);
    border-bottom: 1px solid var(--border-hairline);
}
.code-copy {
    background: transparent;
    border: 1px solid var(--border-hairline);
    color: var(--text-secondary);
    border-radius: var(--r-xs);
    padding: 2px 7px;
    font-size: 11px;
    cursor: pointer;
}
.code-copy:hover { border-color: var(--border-strong); color: var(--text-primary); }
.code-wrap pre {
    padding: 12px 14px;
    overflow-x: auto;
    font-family: var(--font-mono);
    font-size: 12.2px;
    line-height: 1.5;
}
"""

# The same mark and paths as in the web UI (LOGO_MARK in web/ui/app.js).
LOGO = (
    '<span id="brand-logo" class="logo-host" role="img" aria-label="CMDAI CODE"><svg class="logo-mark" viewBox="0 0 24 24" '
    'fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path class="lm-c" d="M20.6 7L12 2L3.4 7V17L12 22L20.6 17"/>'
    '<path class="lm-p" d="M16 10L12 7.7L8.2 9.9V14.1L12 16.3L16 14"/></svg></span>'
)

THEME_BUTTON = (
    '<button id="theme" class="top-btn icon" type="button" title="Light or dark theme" aria-label="Light or dark theme">'
    '<svg class="for-dark" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 3v1M12 20v1M3 12h1M20 12h1'
    'M5.6 5.6l.7 .7M17.7 17.7l.7 .7M18.4 5.6l-.7 .7M6.3 17.7l-.7 .7"/></svg>'
    '<svg class="for-light" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M12 3c.13 0 .26 0 .39 0a7.5 7.5 0 0 0 7.92 12.45a9 9 0 1 1 -8.31 -12.45z"/>'
    '</svg></button>'
)

# `save` keeps the choice for all windows; a file on disk has nowhere to send it.
THEME_JS = r"""
  const themeBtn = document.getElementById('theme');
  function applyTheme(t) {
    document.documentElement.setAttribute('data-theme', t);
  }
  applyTheme(document.documentElement.getAttribute('data-theme') || 'light');
  if (themeBtn) themeBtn.onclick = () => {
    const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    applyTheme(next);
    fetch('/api/theme', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ theme: next }) }).catch(() => {});
  };
"""

# assets/logo.svg
ICON = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='9"
    "' fill='%2318181b'/%3E%3Cg transform='translate(4.6 4.6) scale(.95)' fill='none' stroke-width='2.8' "
    "stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M20.6 7L12 2L3.4 7V17L12 22L20.6 17' str"
    "oke='%23fff'/%3E%3Cpath d='M16 10L12 7.7L8.2 9.9V14.1L12 16.3L16 14' stroke='%233b82f6'/%3E%3C/g%3E%"
    "3C/svg%3E"
)


def window_theme() -> str:
    """The light or dark theme shared by the web UI and all windows."""
    try:
        from .settings import get_settings
        theme = str((get_settings().config.get("settings") or {}).get("theme") or "").strip().lower()
    except Exception:
        theme = ""
    return theme if theme == "dark" else "light"


def save_window_theme(theme: Any) -> str:
    clean = "dark" if str(theme or "").strip().lower() == "dark" else "light"
    try:
        from .settings import get_settings
        settings = get_settings()
        if window_theme() != clean:
            settings.config.setdefault("settings", {})["theme"] = clean
            settings.save_config()
    except Exception:
        pass
    return clean


def from_this_window(headers: Any) -> bool:
    """False for a request another web site makes to the app's local server."""
    host = str(headers.get("Host") or "")
    origin = headers.get("Origin")
    return host.split(":")[0] in ("127.0.0.1", "localhost") and (not origin or urlparse(origin).netloc == host)


def render_window(title: str, body: str, css: str = "", script: str = "") -> str:
    return (
        f'<!DOCTYPE html>\n<html lang="en" data-theme="{window_theme()}">\n<head>\n<meta charset="UTF-8" />\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        f"<title>{html.escape(title)}</title>\n"
        f'<link rel="icon" type="image/svg+xml" href="{ICON}" />\n'
        f"<style>{TOKENS_CSS}{BASE_CSS}{css}</style>\n</head>\n<body>\n{body}\n"
        f"<script>\n{THEME_JS}{script}</script>\n</body>\n</html>\n"
    )


def render_notice(title: str, text: str, good: bool = True) -> str:
    """A small page with one message, such as the one shown after signing in."""
    path = "M5 12l5 5l10 -10" if good else "M18 6l-12 12M6 6l12 12"
    body = (
        '<div class="app-shell"><main class="notice"><div class="notice-card">'
        f'<span class="notice-icon{"" if good else " bad"}"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" '
        f'stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="{path}"/></svg></span>'
        f"<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p>"
        f"{LOGO}</div></main></div>"
    )
    css = """
.notice { flex: 1; display: flex; padding: 20px; overflow: auto; }
.notice-card {
  margin: auto; width: 100%; max-width: 400px; padding: 30px 26px; text-align: center;
  display: flex; flex-direction: column; align-items: center; gap: 10px;
  background: var(--bg-card); border: 1px solid var(--border-hairline);
  border-radius: var(--r-lg); box-shadow: var(--shadow-sm);
}
.notice-card h1 { font-size: 17px; font-weight: 650; }
.notice-card p { color: var(--text-secondary); line-height: 1.55; margin-bottom: 10px; }
.notice-icon {
  width: 46px; height: 46px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center;
  background: var(--accent-green-soft); color: var(--accent-green);
}
.notice-icon.bad { background: var(--accent-red-soft); color: var(--accent-red); }
"""
    return render_window(f"CMDAI CODE · {title}", body, css)


def as_script_value(value: Any) -> str:
    """A value to write into a <script>, whatever characters it holds."""
    return json.dumps(value).replace("<", "\\u003c")
