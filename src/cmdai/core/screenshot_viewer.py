"""The window that shows one screenshot, with arrows when there are more.

One local server on a free port serves every screenshot of the session.
"""

from __future__ import annotations

import atexit
import hashlib
import html
import http.server
import json
import mimetypes
import os
import socketserver
import threading
import webbrowser
from typing import Any, Dict, List, Optional

from .window_style import LOGO, THEME_BUTTON, as_script_value, from_this_window, render_window, save_window_theme


_BODY = f"""<div class="app-shell">
  <header class="topbar">
    <div class="top-left">{LOGO}<h1 class="win-title">Screenshot</h1></div>
    <div class="shot-info">
      <span class="shot-title" title="__TITLE__">__TITLE__</span>
      <span id="dims" class="shot-dims">__SIZE_KB__</span>
    </div>
    <div class="top-right">
      <a class="top-btn icon __NAV_CLASS__" href="__PREV_URL__" title="Previous (Left arrow)" aria-label="Previous">←</a>
      <span class="shot-count __NAV_CLASS__">__NAV_LABEL__</span>
      <a class="top-btn icon __NAV_CLASS__" href="__NEXT_URL__" title="Next (Right arrow)" aria-label="Next">→</a>
      <button id="zoom" class="top-btn" type="button">100%</button>
      <button id="copy-path" class="top-btn" type="button" title="__FULL_PATH__">Copy Path</button>
      <a class="top-btn" href="__IMG_URL__" download="__DOWNLOAD_NAME__">Download</a>
      {THEME_BUTTON}
    </div>
  </header>
  <main id="stage" class="shot-stage">
    <div class="shot-frame"><img id="img" src="__IMG_URL__" alt="Screenshot" draggable="false" /></div>
  </main>
</div>"""

_JS = r"""
  const stage = document.getElementById('stage'), img = document.getElementById('img');
  const zoomBtn = document.getElementById('zoom'), copyBtn = document.getElementById('copy-path');
  const info = __INFO__;
  function updateDims() {
    if (img.naturalWidth) document.getElementById('dims').textContent = [`${img.naturalWidth}×${img.naturalHeight}`, info.size].filter(Boolean).join(' · ');
  }
  if (img.complete) updateDims();
  img.addEventListener('load', updateDims);
  function toggleZoom() { zoomBtn.textContent = stage.classList.toggle('zoomed') ? 'Fit' : '100%'; }
  img.addEventListener('click', toggleZoom);
  zoomBtn.addEventListener('click', toggleZoom);
  copyBtn.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(info.path); copyBtn.textContent = 'Copied!'; } catch (_) { copyBtn.textContent = 'Copy failed'; }
    setTimeout(() => { copyBtn.textContent = 'Copy Path'; }, 1400);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowLeft' && info.prev) location.href = info.prev;
    if (e.key === 'ArrowRight' && info.next) location.href = info.next;
  });
"""


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


_LOCK = threading.Lock()
_SERVER: Optional[_ThreadingHTTPServer] = None
_PORT: int = 0
_SHOTS: Dict[str, Dict[str, Any]] = {}


def _build_handler():
    class _ScreenshotHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path.startswith("/img/"):
                shot_id = path[len("/img/"):].split(".", 1)[0]
                with _LOCK:
                    entry = _SHOTS.get(shot_id)
                if not entry or not os.path.isfile(entry["path"]):
                    self.send_error(404, "Screenshot not found")
                    return
                try:
                    with open(entry["path"], "rb") as f:
                        data = f.read()
                except OSError:
                    self.send_error(500, "Failed to read screenshot")
                    return
                mime, _ = mimetypes.guess_type(entry["path"])
                mime = mime or "image/png"
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            if path.startswith("/view/"):
                shot_id = path[len("/view/"):].strip("/")
                with _LOCK:
                    entry = _SHOTS.get(shot_id)
                if not entry or not os.path.isfile(entry["path"]):
                    self.send_error(404, "Screenshot not found")
                    return
                img_path = entry["path"]
                title = entry["title"] or os.path.basename(img_path)
                try:
                    sz = os.path.getsize(img_path)
                    size_kb = f"{max(1, sz // 1024)} KB"
                except OSError:
                    size_kb = ""
                ext = os.path.splitext(img_path)[1] or ".png"
                dl_name = os.path.basename(img_path) or f"screenshot{ext}"
                gal_ids = entry.get("gallery_ids") or []
                idx = int(entry.get("index", 0) or 0)
                if len(gal_ids) > 1:
                    prev_id = gal_ids[(idx - 1) % len(gal_ids)]
                    next_id = gal_ids[(idx + 1) % len(gal_ids)]
                    nav_class = ""
                    nav_label = f"{idx + 1} / {len(gal_ids)}"
                    prev_url = f"/view/{prev_id}"
                    next_url = f"/view/{next_id}"
                else:
                    nav_class = "hidden"
                    nav_label = ""
                    prev_url = "#"
                    next_url = "#"
                body = (
                    _BODY
                    .replace("__SIZE_KB__", html.escape(size_kb, quote=True))
                    .replace("__NAV_CLASS__", nav_class)
                    .replace("__NAV_LABEL__", html.escape(nav_label, quote=True))
                    .replace("__PREV_URL__", prev_url)
                    .replace("__NEXT_URL__", next_url)
                    .replace("__IMG_URL__", f"/img/{shot_id}{ext}")
                    .replace("__DOWNLOAD_NAME__", html.escape(dl_name, quote=True))
                    .replace("__FULL_PATH__", html.escape(img_path, quote=True))
                    .replace("__TITLE__", html.escape(title, quote=True))
                )
                info = as_script_value({
                    "size": size_kb, "path": img_path,
                    "prev": "" if nav_class else prev_url, "next": "" if nav_class else next_url,
                })
                page = render_window(f"CMDAI CODE · {title}", body, script=_JS.replace("__INFO__", info)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(page)
                return

            self.send_error(404, "Not found")

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if self.path != "/api/theme" or length > 1000 or not from_this_window(self.headers):
                self.send_error(404, "Not found")
                return
            try:
                save_window_theme(json.loads(self.rfile.read(length) or b"{}").get("theme"))
            except (ValueError, AttributeError):
                pass
            self.send_response(204)
            self.end_headers()

    return _ScreenshotHandler


def _shutdown_server() -> None:
    global _SERVER, _PORT
    with _LOCK:
        srv = _SERVER
        _SERVER = None
        _PORT = 0
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass


def _ensure_server() -> int:
    global _SERVER, _PORT
    with _LOCK:
        if _SERVER is not None and _PORT > 0:
            return _PORT
        srv = _ThreadingHTTPServer(("127.0.0.1", 0), _build_handler())
        port = int(srv.server_address[1])
        threading.Thread(
            target=srv.serve_forever,
            daemon=True,
            name=f"cmdai-screenshot-web-{port}",
        ).start()
        _SERVER = srv
        _PORT = port
        atexit.register(_shutdown_server)
        return port


def _make_shot_id(abs_path: str) -> str:
    try:
        mtime_ns = os.stat(abs_path).st_mtime_ns
    except OSError:
        mtime_ns = 0
    return hashlib.sha1(f"{abs_path}:{mtime_ns}".encode("utf-8")).hexdigest()[:12]


def open_screenshot_in_web(
    image_path: str,
    title: str = "",
    *,
    gallery: Optional[List[Dict[str, Any]]] = None,
    index: int = 0,
    open_browser: bool = True,
) -> str:
    """Register a screenshot (and optional gallery sequence) on the local HTTP viewer and open it."""
    abs_path = os.path.abspath(image_path)
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Screenshot file not found: {abs_path}")
    port = _ensure_server()

    if gallery and len(gallery) > 1:
        items: List[Dict[str, str]] = []
        for g in gallery:
            if not isinstance(g, dict):
                continue
            gp = str(g.get("path") or "").strip()
            if not gp or not os.path.isfile(gp):
                continue
            g_abs = os.path.abspath(gp)
            g_id = _make_shot_id(g_abs)
            g_ttl = str(g.get("label") or g.get("target") or "").strip() or os.path.basename(g_abs)
            items.append({"id": g_id, "path": g_abs, "title": g_ttl})

        if items:
            gal_ids = [it["id"] for it in items]
            with _LOCK:
                for i, it in enumerate(items):
                    _SHOTS[it["id"]] = {
                        "path": it["path"],
                        "title": it["title"],
                        "gallery_ids": gal_ids,
                        "index": i,
                    }
            target_idx = index if 0 <= index < len(items) else 0
            if items[target_idx]["path"] != abs_path:
                for i, it in enumerate(items):
                    if it["path"] == abs_path:
                        target_idx = i
                        break
            target_id = items[target_idx]["id"]
            url = f"http://127.0.0.1:{port}/view/{target_id}"
            if open_browser:
                webbrowser.open(url)
            return url

    shot_id = _make_shot_id(abs_path)
    with _LOCK:
        _SHOTS[shot_id] = {
            "path": abs_path,
            "title": (title or "").strip() or os.path.basename(abs_path),
            "gallery_ids": [],
            "index": 0,
        }
    url = f"http://127.0.0.1:{port}/view/{shot_id}"
    if open_browser:
        webbrowser.open(url)
    return url
