"""Zero-Playwright Headless Chromium/Edge CDP Engine for CMDAI CODE.

Runs an isolated headless Edge/Chrome instance via Chrome DevTools Protocol (CDP)
over `websockets` — never touches the user's physical mouse, keyboard, or personal
browser profile. Streams live virtual cursor coordinates, Frosted Whisper status,
Tap Burst click events, JPEG frames, and JS console errors to both CLI and Web UI.
"""

from __future__ import annotations

from ..core.children import adopt as adopt_child
import asyncio
import atexit
import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import TimeoutError as _FutureTimeout
from typing import Any, Callable, Dict, List, Optional, Tuple

from .page_js import LOCATE_JS, SELECT_ALL_JS, SET_VALUE_JS, SETTLE_JS, SNAPSHOT_JS


_BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

_IPHONE_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_ERRORS = ("error", "exception")
_IDLE_CLOSE_S = 180.0  # how long an unused browser stays ready for the next task

# key name -> (key, code, virtual key code, text it types)
_KEYS: Dict[str, Tuple[str, str, int, str]] = {
    "enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""), "escape": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""), "delete": ("Delete", "Delete", 46, ""),
    "space": (" ", "Space", 32, " "), "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""), "pagedown": ("PageDown", "PageDown", 34, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""), "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""), "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "control": ("Control", "ControlLeft", 17, ""), "shift": ("Shift", "ShiftLeft", 16, ""),
    "alt": ("Alt", "AltLeft", 18, ""), "meta": ("Meta", "MetaLeft", 91, ""),
}
_KEYS.update({f"f{n}": (f"F{n}", f"F{n}", 111 + n, "") for n in range(1, 13)})
_KEY_ALIASES = {
    "left": "arrowleft", "right": "arrowright", "up": "arrowup", "down": "arrowdown", "esc": "escape",
    "return": "enter", "ctrl": "control", "cmd": "meta", "del": "delete", " ": "space", "spacebar": "space",
}
_MODIFIERS = {"alt": 1, "control": 2, "meta": 4, "shift": 8}
_PUNCTUATION = {
    "-": ("Minus", 189), "=": ("Equal", 187), "[": ("BracketLeft", 219), "]": ("BracketRight", 221),
    ";": ("Semicolon", 186), "'": ("Quote", 222), ",": ("Comma", 188), ".": ("Period", 190),
    "/": ("Slash", 191), "\\": ("Backslash", 220), "`": ("Backquote", 192), "+": ("Equal", 187),
}


def parse_keys(combo: str) -> List[Tuple[str, Tuple[str, str, int, str]]]:
    """`ArrowUp`, `Control+A` or `w+Space` as (name, key data) pairs; empty when unknown."""
    text = str(combo or "")
    parts = [text] if len(text) == 1 else [p.strip() for p in text.split("+") if p.strip()]
    out = []
    for part in parts:
        name = part.lower()
        name = _KEY_ALIASES.get(name, name)
        if name in _KEYS:
            out.append((name, _KEYS[name]))
        elif len(part) == 1:
            if part.isascii() and part.isalpha():
                code, vk = f"Key{part.upper()}", ord(part.upper())
            elif part.isascii() and part.isdigit():
                code, vk = f"Digit{part}", ord(part)
            else:
                code, vk = _PUNCTUATION.get(part, ("", 0))
            out.append((name, (part, code, vk, part)))
        else:
            return []
    return out


def find_chromium_binary() -> Optional[str]:
    for p in _BROWSER_CANDIDATES:
        if os.path.isfile(p):
            return p
    for name in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _why(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or type(exc).__name__ == "TimeoutError":
        return "The page did not respond in time."
    return str(exc) or type(exc).__name__


class BrowserEngine:
    """Thread-safe Headless CDP browser controller with live virtual cursor & frame capture."""

    def __init__(self, width: int = 1280, height: int = 800, mobile: bool = False):
        self.width = width
        self.height = height
        self.is_mobile: bool = bool(mobile)
        self.device: str = "mobile" if mobile else "desktop"
        self._proc: Optional[subprocess.Popen] = None
        self._profile_dir: Optional[str] = None
        self._session: str = ""  # the tab commands go to
        self._context: str = ""  # fresh cookies and storage for every task
        self._tabs: List[Tuple[str, str]] = []  # (target, session), the current one last
        self._idle_timer: Optional[threading.Timer] = None
        self._start_lock = threading.RLock()
        self._ws: Any = None
        self._msg_id: int = 0
        self._pending: Dict[int, asyncio.Future] = {}
        self._reader_task: Optional[asyncio.Task] = None

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="cmdai-cdp-loop")
        self._thread.start()

        self._lock = threading.Lock()
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []

        # One task at a time drives this browser.
        self.busy = threading.Lock()
        # Set by the agent, so that Stop ends even an action that is waiting.
        self.should_stop: Optional[Callable[[], bool]] = None
        self.scale: int = 0  # 0: what suits the device
        self.crashed: bool = False
        self.page_seq: int = 0  # grows with every new document
        self.http_status: int = 0
        self.text: str = ""
        self.hidden_elements: int = 0
        self.scroll_pos: Dict[str, int] = {}
        self.all_errors: List[Dict[str, Any]] = []
        self._notes: List[str] = []  # what happened besides the action: dialogs, new tabs
        self._loading: bool = False
        self._requests: Dict[str, float] = {}
        self._switching: int = 0
        self._drag_data: Any = None
        self._watched_at: float = 0.0
        self.running: bool = False
        self.take_control: bool = False
        self.stopped_by_user: bool = False
        self.url: str = "about:blank"
        self.title: str = ""
        self.favicon: str = ""
        self.last_session: Optional[Dict[str, Any]] = None
        self.elements: List[Dict[str, Any]] = []
        self.console_logs: List[Dict[str, Any]] = []
        self.latest_frame: bytes = b""
        self.frame_seq: int = 0
        self.viewer_mode: str = "browser"
        self.capture_seq: int = 0
        self.capture_label: str = ""
        self._ephemeral_shots: List[str] = []
        self.cursor: Dict[str, Any] = {
            "x": width // 2,
            "y": height // 2,
            "state": "idle",
            "label": "",
            "click_seq": 0,
        }

        atexit.register(self.close)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _run_coro(self, coro: Any, timeout: float = 25.0) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        end = time.monotonic() + timeout
        try:
            while True:
                try:
                    return fut.result(timeout=0.1)
                except (TimeoutError, _FutureTimeout):
                    if fut.done():
                        raise
                    if self.should_stop is not None and self.should_stop():
                        raise RuntimeError("Stopped.")
                    if time.monotonic() >= end:
                        raise
        except BaseException:
            fut.cancel()
            raise

    def note_viewer(self) -> None:
        """Someone is looking at the live view, so the cursor gets time to move."""
        self._watched_at = time.monotonic()

    def _show_move(self, seconds: float) -> None:
        if time.monotonic() - self._watched_at < 2.0:
            time.sleep(seconds)

    def take_notes(self) -> List[str]:
        notes, self._notes = self._notes, []
        return notes

    def page_sig(self) -> str:
        """Changes when anything on the page does, a drawn picture included."""
        raw = json.dumps([self.url, self.text, self.elements], ensure_ascii=False).encode("utf-8", "replace")
        return hashlib.md5(raw + self.latest_frame, usedforsecurity=False).hexdigest()

    def _log(self, level: str, text: str) -> None:
        entry = {"level": level, "text": text[:400], "ts": time.time()}
        self.console_logs.append(entry)
        del self.console_logs[:-80]
        if level in _ERRORS and all(e["text"] != entry["text"] for e in self.all_errors):
            self.all_errors.append(entry)
            del self.all_errors[:-40]

    def _errors(self) -> List[Dict[str, Any]]:
        return [c for c in self.console_logs if c.get("level") in _ERRORS][-10:]

    def add_listener(self, fn: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def _emit_state(self, event_type: str = "update") -> None:
        payload = self.get_state()
        payload["event"] = event_type
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(payload)
            except Exception:
                pass

    def get_state(self) -> Dict[str, Any]:
        err_count = sum(1 for c in self.console_logs if c.get("level") in ("error", "exception"))
        return {
            "running": self.running,
            "take_control": self.take_control,
            "url": self.url,
            "title": self.title,
            "favicon": self.favicon,
            "last_session": self.last_session,
            "width": self.width,
            "height": self.height,
            "mobile": self.is_mobile,
            "device": self.device,
            "cursor": dict(self.cursor),
            "frame_seq": self.frame_seq,
            "has_frame": bool(self.latest_frame),
            "mode": self.viewer_mode,
            "capture_seq": self.capture_seq,
            "capture_label": self.capture_label,
            "console_count": len(self.console_logs),
            "console_errors": err_count,
            "console_logs": self.console_logs[-25:],
        }

    def emit_capture_flash(self, label: str = "") -> None:
        """Trigger a shutter-flash animation & toast notification in the Live Viewer."""
        self.capture_seq += 1
        self.capture_label = str(label or "").strip()[:48]
        self._emit_state("capture")

    def set_cursor(self, x: Optional[int] = None, y: Optional[int] = None, state: str = "thinking", label: str = "", clicked: bool = False) -> None:
        if x is not None:
            self.cursor["x"] = max(0, min(self.width, int(x)))
        if y is not None:
            self.cursor["y"] = max(0, min(self.height, int(y)))
        self.cursor["state"] = state
        self.cursor["label"] = label
        if clicked:
            self.cursor["click_seq"] = int(self.cursor.get("click_seq", 0)) + 1
        self._emit_state("cursor")

    def set_take_control(self, enabled: bool) -> Dict[str, Any]:
        self.take_control = bool(enabled)
        if self.take_control:
            self.cursor["state"] = "idle"
            self.cursor["label"] = "User control"
        self._emit_state("take_control")
        return self.get_state()

    def _alive(self) -> bool:
        return self._ws is not None and self._proc is not None and self._proc.poll() is None

    def ensure_started(self) -> Tuple[bool, str]:
        with self._start_lock:
            if self.running and self._alive():
                return True, ""
            self._stop_idle_timer()
            if self._alive():
                try:
                    self._begin()
                    return True, ""
                except Exception:
                    pass  # it died while it waited: start a new one
            binary = find_chromium_binary()
            if not binary:
                return False, "No Chromium/Edge/Chrome browser found on this system."
            err = ""
            # Some machines have no usable graphics driver: then without it.
            for extra in ([], ["--disable-gpu"]):
                self.close()
                err = self._launch(binary, extra)
                if not err:
                    return True, ""
            self.close()
            return False, err

    def _launch(self, binary: str, extra: List[str]) -> str:
        self._profile_dir = tempfile.mkdtemp(prefix="cmdai_browser_profile_")
        args = [
            binary,
            "--headless=new",
            "--remote-debugging-port=0",
            f"--user-data-dir={self._profile_dir}",
            f"--window-size={self.width},{self.height}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-features=Translate",
            "--mute-audio",
            "--disable-smooth-scrolling",
            # The graphics card draws 3D; the page itself is put together
            # without it, because then a picture takes 0.04 s and not up to 1 s.
            "--disable-gpu-rasterization",
            "--disable-gpu-compositing",
            *extra,
            "about:blank",
        ]
        try:
            self._proc = adopt_child(subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if os.name == "nt" else 0,
            ))
        except Exception as exc:
            return f"Failed to launch headless browser: {exc}"
        port_file = os.path.join(self._profile_dir, "DevToolsActivePort")
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                with open(port_file, encoding="utf-8") as fh:
                    port, _, path = fh.read().partition("\n")
                if port.strip().isdigit() and path.strip():
                    break
            except OSError:
                pass
            if self._proc.poll() is not None:
                return "The headless browser closed right after it started."
            time.sleep(0.03)
        else:
            return "Timed out waiting for the headless browser."
        try:
            self._run_coro(self._connect_cdp(f"ws://127.0.0.1:{port.strip()}{path.strip()}"), timeout=10.0)
            self._begin()
        except Exception as exc:
            return f"Could not connect to the headless browser: {_why(exc)}"
        return ""

    def _begin(self) -> None:
        """A clean tab without the cookies and storage of the task before."""
        self._run_coro(self._open_context(), timeout=10.0)
        self.crashed = False
        self.stopped_by_user = False
        self.console_logs = []
        self.all_errors = []
        self._notes = []
        self.running = True
        self._emit_state("started")

    async def _connect_cdp(self, ws_url: str) -> None:
        import websockets
        self._ws = await websockets.connect(ws_url, max_size=64 * 1024 * 1024, ping_interval=None)
        self._reader_task = asyncio.create_task(self._cdp_reader(self._ws))
        await self._send_cdp("Target.setDiscoverTargets", {"discover": True}, session="")

    async def _open_context(self) -> None:
        self._tabs = []
        self._session = ""
        self._context = (await self._send_cdp("Target.createBrowserContext", session=""))["browserContextId"]
        res = await self._send_cdp("Target.createTarget", {
            "url": "about:blank", "browserContextId": self._context, "width": self.width, "height": self.height,
        }, session="")
        await self._enter_tab(res["targetId"])

    async def _enter_tab(self, target_id: str) -> None:
        res = await self._send_cdp("Target.attachToTarget", {"targetId": target_id, "flatten": True}, session="")
        self._session = res["sessionId"]
        self._tabs.append((target_id, self._session))
        self._requests.clear()
        self._loading = False
        self.page_seq += 1
        for domain in ("Page", "Runtime", "Network", "Log", "Inspector"):
            await self._send_cdp(f"{domain}.enable")
        await self._apply_metrics()

    async def _apply_metrics(self) -> None:
        await self._send_cdp("Emulation.setDeviceMetricsOverride", {
            "width": self.width,
            "height": self.height,
            "deviceScaleFactor": self.scale or (2 if self.is_mobile else 1),
            "mobile": self.is_mobile,
        })
        await self._send_cdp("Emulation.setTouchEmulationEnabled", {
            "enabled": self.is_mobile,
            "maxTouchPoints": 5 if self.is_mobile else 1,
        })
        await self._send_cdp("Emulation.setUserAgentOverride", (
            {"userAgent": _IPHONE_AGENT, "platform": "iPhone"} if self.is_mobile else {"userAgent": ""}
        ))

    def set_viewport(
        self,
        device: str = "desktop",
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Switch viewport between desktop (1280x800), mobile (390x844 touch), or tablet (768x1024)."""
        dev = str(device or "desktop").strip().lower()
        if dev in ("mobile", "phone", "iphone", "smartphone"):
            w, h, mob, norm_dev = int(width or 390), int(height or 844), True, "mobile"
        elif dev in ("tablet", "ipad"):
            w, h, mob, norm_dev = int(width or 768), int(height or 1024), True, "tablet"
        else:
            w, h, mob, norm_dev = int(width or 1280), int(height or 800), False, "desktop"

        self.width = max(280, min(2560, w))
        self.height = max(400, min(1600, h))
        self.is_mobile = mob
        self.device = norm_dev
        self.cursor["x"] = min(self.cursor.get("x", self.width // 2), self.width - 10)
        self.cursor["y"] = min(self.cursor.get("y", self.height // 2), self.height - 10)

        if self.running and self._ws is not None:
            async def _apply():
                await self._apply_metrics()
                await self._settle(0.15)
                await self._look()

            try:
                self._run_coro(_apply(), timeout=10.0)
                self._emit_state("frame")
            except Exception as exc:
                return {"success": False, "error": _why(exc)}

        return {"success": True, "device": dev, "width": self.width, "height": self.height, "mobile": self.is_mobile}

    async def _cdp_reader(self, ws: Any) -> None:
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(str(msg["error"].get("message") or msg["error"])))
                        else:
                            fut.set_result(msg.get("result", {}))
                else:
                    try:
                        self._on_event(msg.get("method", ""), msg.get("params") or {}, msg.get("sessionId", ""))
                    except Exception:
                        pass
        except Exception:
            pass
        if self._ws is None:
            self._fail_pending("The browser was closed.")
        elif self._ws is ws:
            self._ws = None
            self.crashed = self.running
            self.running = False
            self._fail_pending("The browser closed unexpectedly.")
            if self.crashed:
                self._emit_state("closed")

    def _fail_pending(self, reason: str) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError(reason))
        self._pending.clear()

    def _on_event(self, method: str, params: Dict[str, Any], session: str) -> None:
        if method == "Target.targetCreated":
            info = params.get("targetInfo") or {}
            if self._tabs and info.get("type") == "page" and info.get("browserContextId") == self._context:
                self._switching += 1
                asyncio.ensure_future(self._follow_tab(str(info.get("targetId"))))
            return
        if method == "Target.targetDestroyed":
            gone = params.get("targetId")
            current = bool(self._tabs) and self._tabs[-1][0] == gone
            self._tabs = [t for t in self._tabs if t[0] != gone]
            if current and self._tabs:
                self._session = self._tabs[-1][1]
                self._loading = False
                self._requests.clear()
                self.page_seq += 1
                self._notes.append("the tab closed, back on the one before")
            return
        if not any(session == s for _t, s in self._tabs):
            return
        if method == "Runtime.consoleAPICalled":
            text = " ".join(
                str(a.get("value") if a.get("value") is not None else a.get("description") or "")
                for a in (params.get("args") or [])
            ).strip()
            if text:
                self._log(str(params.get("type") or "log"), text)
        elif method == "Runtime.exceptionThrown":
            det = params.get("exceptionDetails") or {}
            self._log("exception", str((det.get("exception") or {}).get("description") or det.get("text") or "Uncaught JS exception"))
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            url = str(entry.get("url") or "")
            if entry.get("level") == "error" and not url.endswith("/favicon.ico"):
                self._log("error", f"{entry.get('text')} ({url})" if url else str(entry.get("text")))
        elif method == "Page.javascriptDialogOpening":
            # Nobody can answer it here, and until it closes the page stands still.
            kind, text = str(params.get("type") or "alert"), " ".join(str(params.get("message") or "").split())
            if kind != "beforeunload":
                self._notes.append(f"{kind} dialog accepted: \"{text[:160]}\"")
            asyncio.ensure_future(self._quiet_send("Page.handleJavaScriptDialog", {
                "accept": True, "promptText": str(params.get("defaultPrompt") or ""),
            }, session))
        elif method == "Inspector.targetCrashed":
            self._log("exception", "The page crashed.")
            self._fail_pending("The page crashed.")
        elif session != self._session:
            return
        elif method == "Input.dragIntercepted":
            self._drag_data = params.get("data")
        elif method == "Network.requestWillBeSent":
            if params.get("type") not in ("WebSocket", "EventSource", "Ping", "Media"):
                self._requests[str(params.get("requestId"))] = time.monotonic()
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            self._requests.pop(str(params.get("requestId")), None)
        elif method == "Network.responseReceived":
            if params.get("type") == "Document" and params.get("frameId") == self._tabs[-1][0]:
                self.http_status = int((params.get("response") or {}).get("status") or 0)
        elif method in ("Page.frameStartedLoading", "Page.frameStoppedLoading"):
            if params.get("frameId") == self._tabs[-1][0]:
                self._loading = method == "Page.frameStartedLoading"
        elif method == "Page.frameNavigated" and not (params.get("frame") or {}).get("parentId"):
            self.page_seq += 1

    async def _quiet_send(self, method: str, params: Dict[str, Any], session: str) -> None:
        try:
            await self._send_cdp(method, params, session=session)
        except Exception:
            pass

    async def _follow_tab(self, target_id: str) -> None:
        """A link opened a new tab: go on there, as a person would."""
        try:
            await self._enter_tab(target_id)
            await self._quiet_send("Page.bringToFront", {}, self._session)
            for _ in range(100):
                state = await self._eval_js_async("[location.href, document.readyState]")
                if state and state[0] != "about:blank" and state[1] == "complete":
                    break
                await asyncio.sleep(0.05)
            self._notes.append("a new tab opened and is now in front")
        except Exception:
            pass
        finally:
            self._switching -= 1

    async def _send_cdp(self, method: str, params: Optional[Dict[str, Any]] = None, session: Optional[str] = None) -> Dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("The browser closed unexpectedly." if self.crashed else "Browser CDP is not connected.")
        self._msg_id += 1
        cid = self._msg_id
        fut = self._loop.create_future()
        self._pending[cid] = fut
        msg: Dict[str, Any] = {"id": cid, "method": method, "params": params or {}}
        target = self._session if session is None else session
        if target:
            msg["sessionId"] = target
        try:
            await self._ws.send(json.dumps(msg))
            return await asyncio.wait_for(fut, timeout=20.0)
        finally:
            self._pending.pop(cid, None)

    async def _capture_frame_async(self) -> bytes:
        res = await self._send_cdp("Page.captureScreenshot", {"format": "jpeg", "quality": 74})
        b64 = res.get("data") or ""
        if b64:
            self.latest_frame = base64.b64decode(b64)
            self.frame_seq += 1
        return self.latest_frame

    async def _eval_js_async(self, expression: str) -> Any:
        res = await self._send_cdp("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        })
        return (res.get("result") or {}).get("value")

    async def _call_js(self, function: str, *args: Any) -> Any:
        return await self._eval_js_async(f"{function.strip()}({', '.join(json.dumps(a) for a in args)})")

    async def _settle(self, idle: float = 0.3, cap: float = 0.8, load: float = 10.0) -> None:
        """Wait until the page has loaded and stopped changing, and no longer."""
        end = time.monotonic() + load
        for _ in range(4):
            while (self._loading or self._switching) and time.monotonic() < end:
                await asyncio.sleep(0.02)
            seq = self.page_seq
            try:
                await asyncio.wait_for(self._call_js(SETTLE_JS, int(idle * 1000), int(cap * 1000)), cap + 2.0)
            except RuntimeError:
                await asyncio.sleep(0.05)  # the document was replaced meanwhile
            except asyncio.TimeoutError:
                pass
            quiet = time.monotonic() + 1.5
            while time.monotonic() < quiet and not self._loading:
                now = time.monotonic()
                if not any(now - t < 3.0 for t in list(self._requests.values())):
                    break
                await asyncio.sleep(0.03)
            if (not self._loading and not self._switching and seq == self.page_seq) or time.monotonic() >= end:
                return

    async def _look(self) -> None:
        """Read the page and take its picture."""
        snap = await self._eval_js_async(SNAPSHOT_JS)
        if not snap:
            await asyncio.sleep(0.1)
            snap = await self._eval_js_async(SNAPSHOT_JS) or {}
        self.url = str(snap.get("url") or self.url)
        self.title = str(snap.get("title") or "")
        self.favicon = str(snap.get("favicon") or "")
        self.elements = list(snap.get("elements") or [])
        self.hidden_elements = int(snap.get("hidden_elements") or 0)
        self.text = str(snap.get("text") or "")
        self.scroll_pos = dict(snap.get("scroll") or {})
        await self._capture_frame_async()

    async def _mouse(self, kind: str, x: int, y: int, **extra: Any) -> None:
        await self._send_cdp("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **extra})

    async def _click_at(self, x: int, y: int, count: int = 1) -> None:
        await self._mouse("mouseMoved", x, y)
        for n in range(1, count + 1):
            await self._mouse("mousePressed", x, y, button="left", buttons=1, clickCount=n)
            await self._mouse("mouseReleased", x, y, button="left", clickCount=n)

    def _run_action(self, work: Callable[[], Any], timeout: float, from_user: bool = False) -> Dict[str, Any]:
        """Run one action on the browser loop, then show the result of it."""
        try:
            extra = self._run_coro(work(), timeout=timeout) or {}
        except Exception as exc:
            self.set_cursor(state="idle", label="")
            return {"success": False, "error": _why(exc)}
        if not from_user:
            self.set_cursor(state="thinking", label="Thinking")
        self._emit_state("frame")
        return {"success": True, "url": self.url, "title": self.title, "console_errors": self._errors(), **extra}

    def open_url(self, url: str) -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        target = url.strip()
        if target and not target.startswith(("http://", "https://", "file://", "about:")):
            target = "http://" + target
        self.set_cursor(state="thinking", label=f"Opening {target[:32]}")
        self.console_logs = []

        async def _do() -> Dict[str, Any]:
            self.http_status = 0
            self._url_before_open = self.url
            res = await self._send_cdp("Page.navigate", {"url": target})
            reason = str(res.get("errorText") or "")
            await self._settle(0.2, 1.2)
            await self._look()
            if reason == "net::ERR_ABORTED":
                before = getattr(self, "_url_before_open", "")
                if self.url not in ("", "about:blank", before):
                    reason = f'the page "{self.title[:80]}" ({self.url.split("?")[0]}) came up instead'
                else:
                    reason = "the address starts a download instead of showing a page"
            return {"success": False, "error": f"Could not open {target}: {reason}"} if reason else {}

        res = self._run_action(_do, 34.0)
        if res["success"]:
            res.update(elements_count=len(self.elements), elements=self.elements[:25])
            if self.http_status >= 400:
                res["http_status"] = self.http_status
        return res

    def snapshot(self) -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        self.set_cursor(state="thinking", label="Reading page")
        res = self._run_action(self._look, 15.0)
        if res["success"]:
            res["elements"] = self.elements[:35]
        return res

    async def _find(self, index: Optional[int], selector: str, x: Optional[int], y: Optional[int]) -> Dict[str, Any]:
        """Where to click, or {"error": what the model should know}."""
        if x is not None and y is not None:
            await self._call_js(LOCATE_JS, None, "")
            if not (0 <= int(x) < self.width and 0 <= int(y) < self.height):
                return {"error": f"({x}, {y}) is outside the {self.width}x{self.height} view."}
            return {"x": int(x), "y": int(y), "label": f"({x}, {y})", "tag": "", "type": "", "cover": ""}
        spot = await self._call_js(LOCATE_JS, None if index is None else int(index), selector or "")
        spot = spot if isinstance(spot, dict) else {"error": "missing"}
        name = f"[{index}]" if index is not None else (selector or "the element")
        reason = {
            "missing": f"{name} is not on this page.",
            "gone": f"{name} was removed from the page; use the current list.",
            "disabled": f"{name} is disabled.",
            "hidden": f"{name} is not visible now.",
            "outside": f"{name} cannot be scrolled into view.",
        }.get(str(spot.get("error") or ""))
        return {"error": reason} if reason else spot

    def _target_action(self, state: str, verb: str, index: Any, selector: str, x: Any, y: Any, from_user: bool,
                       act: Callable[[Dict[str, Any]], Any], timeout: float = 24.0) -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        try:
            spot = self._run_coro(self._find(index, selector, x, y), timeout=8.0)
        except Exception as exc:
            return {"success": False, "error": _why(exc)}
        if spot.get("error"):
            try:
                self._run_coro(self._look(), timeout=10.0)
            except Exception:
                pass
            return {"success": False, "error": spot["error"]}
        if not from_user:
            self.set_cursor(x=spot["x"], y=spot["y"], state=state, label=f"{verb} {spot['label']}"[:40], clicked=state != "thinking")
            self._show_move(0.24)
        return self._run_action(lambda: act(spot), timeout, from_user)

    def click(self, index: Optional[int] = None, selector: str = "", x: Optional[int] = None, y: Optional[int] = None,
              from_user: bool = False, double: bool = False) -> Dict[str, Any]:
        async def _do(spot: Dict[str, Any]) -> Dict[str, Any]:
            problem = ""
            if spot["cover"] and not from_user:
                problem = f"{spot['label']} is covered by {spot['cover']}."
            elif spot["tag"] == "select":
                problem = "This is a list: use the `select` action with the option as `text`."
            elif spot["type"] == "file":
                problem = "Files cannot be chosen in this browser."
            if problem:
                await self._look()
                return {"success": False, "error": problem}
            await self._click_at(spot["x"], spot["y"], 2 if double else 1)
            await self._settle(0.3)
            await self._look()
            return {"clicked": {"x": spot["x"], "y": spot["y"], "label": spot["label"]}}
        return self._target_action("clicking", "Clicking", index, selector, x, y, from_user, _do)

    def hover(self, index: Optional[int] = None, selector: str = "", x: Optional[int] = None, y: Optional[int] = None) -> Dict[str, Any]:
        async def _do(spot: Dict[str, Any]) -> Dict[str, Any]:
            await self._mouse("mouseMoved", spot["x"], spot["y"])
            await self._settle(0.25)
            await self._look()
            return {"label": spot["label"]}
        return self._target_action("thinking", "Pointing at", index, selector, x, y, False, _do)

    def select_option(self, text: str, index: Optional[int] = None, selector: str = "") -> Dict[str, Any]:
        return self._set_value(text, index, selector)

    def _set_value(self, text: str, index: Optional[int], selector: str) -> Dict[str, Any]:
        async def _do(_spot: Dict[str, Any]) -> Dict[str, Any]:
            res = await self._call_js(SET_VALUE_JS, None if index is None else int(index), selector or "", text)
            res = res if isinstance(res, dict) else {"error": "This element takes no value."}
            if res.get("error") == "option":
                return {"success": False, "error": f"No option \"{text}\". Options: {', '.join(res.get('options') or [])}"}
            if res.get("error"):
                return {"success": False, "error": str(res["error"])}
            await self._settle(0.2)
            await self._look()
            return {"typed": str(res.get("label") or "")[:80]}
        return self._target_action("typing", "Setting", index, selector, None, None, False, _do)

    def type_text(self, text: str, index: Optional[int] = None, selector: str = "", submit: bool = False,
                  from_user: bool = False, append: bool = False) -> Dict[str, Any]:
        async def _write(replace: bool) -> Dict[str, Any]:
            if replace and await self._eval_js_async(SELECT_ALL_JS) and not text:
                await self._press("backspace", 0.0)
            if text:
                await self._send_cdp("Input.insertText", {"text": text})
            if submit:
                await self._press("enter", 0.0)
            await self._settle(0.3 if submit else 0.12)
            await self._look()
            return {"typed": text[:80]}

        if index is None and not selector:
            ok, err = self.ensure_started()
            if not ok:
                return {"success": False, "error": err}
            if not from_user:
                self.set_cursor(state="typing", label="Typing")
            return self._run_action(lambda: _write(False), 20.0, from_user)

        special = ("date", "time", "datetime-local", "month", "week", "range", "color")
        for el in self.elements:
            if index is not None and el.get("index") == index and (el.get("tag") == "select" or el.get("type") in special):
                return self._set_value(text, index, selector)

        async def _do(spot: Dict[str, Any]) -> Dict[str, Any]:
            if spot["cover"]:
                pick = f"window.__cmdai.els.get({int(index)})" if index is not None else f"document.querySelector({json.dumps(selector)})"
                await self._eval_js_async(f"{pick}.focus()")
            else:
                await self._click_at(spot["x"], spot["y"])
            return await _write(not append)
        return self._target_action("typing", "Typing in", index, selector, None, None, from_user, _do)

    async def _press(self, combo: str, seconds: float) -> None:
        keys = parse_keys(combo)
        mods = 0
        down = []
        try:
            for name, (key, code, vk, text) in keys:
                mods |= _MODIFIERS.get(name, 0)
                typed = "" if mods & 7 else text
                event = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "modifiers": mods}
                down.append((name, event))
                await self._send_cdp("Input.dispatchKeyEvent", {
                    "type": "keyDown" if typed else "rawKeyDown", "text": typed, "unmodifiedText": typed, **event,
                    # Editing keys do nothing by themselves in a headless browser.
                    **({"commands": ["selectAll"]} if name == "a" and mods & 6 else {}),
                })
            end = time.monotonic() + seconds
            await asyncio.sleep(min(seconds, 0.4))
            while time.monotonic() < end:
                for name, event in down:
                    if name not in _MODIFIERS:
                        await self._send_cdp("Input.dispatchKeyEvent", {"type": "rawKeyDown", "autoRepeat": True, **event})
                await asyncio.sleep(0.04)
        finally:
            for name, event in reversed(down):
                mods &= ~_MODIFIERS.get(name, 0)
                await self._send_cdp("Input.dispatchKeyEvent", {"type": "keyUp", **event, "modifiers": mods})

    def press(self, key: str, seconds: float = 0.0, times: int = 1) -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        if not parse_keys(key):
            return {"success": False, "error": f"Unknown key \"{key}\"."}
        hold = max(0.0, min(8.0, float(seconds or 0.0)))
        count = max(1, min(30, int(times or 1)))
        self.set_cursor(state="typing", label=f"Pressing {key}"[:40])

        async def _do() -> Dict[str, Any]:
            await self._call_js(LOCATE_JS, None, "")
            for _ in range(count):
                await self._press(key, max(hold, 0.03))
                if count > 1:
                    await asyncio.sleep(0.03)
            await self._settle(0.12, 0.4)
            await self._look()
            return {"pressed": key}
        return self._run_action(_do, 20.0 + hold * count)

    def drag(self, index: Optional[int] = None, x: Optional[int] = None, y: Optional[int] = None,
             to_index: Optional[int] = None, to_x: Optional[int] = None, to_y: Optional[int] = None) -> Dict[str, Any]:
        async def _do(spot: Dict[str, Any]) -> Dict[str, Any]:
            goal = await self._find(to_index, "", to_x, to_y)
            if goal.get("error"):
                return {"success": False, "error": goal["error"]}
            if index is not None:
                spot = await self._find(index, "", None, None)  # the page may have scrolled to the goal
                if spot.get("error"):
                    return {"success": False, "error": spot["error"]}
                goal = await self._find(to_index, "", to_x, to_y)
            ax, ay, bx, by = spot["x"], spot["y"], goal["x"], goal["y"]
            self._drag_data = None
            await self._send_cdp("Input.setInterceptDrags", {"enabled": True})
            try:
                await self._mouse("mouseMoved", ax, ay)
                await self._mouse("mousePressed", ax, ay, button="left", buttons=1, clickCount=1)
                for n in range(1, 13):
                    x_n, y_n = round(ax + (bx - ax) * n / 12), round(ay + (by - ay) * n / 12)
                    await self._mouse("mouseMoved", x_n, y_n, button="left", buttons=1)
                    await asyncio.sleep(0.015)
                    if self._drag_data is not None:
                        break
                if self._drag_data is not None:
                    for kind in ("dragEnter", "dragOver", "drop"):
                        await self._send_cdp("Input.dispatchDragEvent", {"type": kind, "x": bx, "y": by, "data": self._drag_data})
                await self._mouse("mouseReleased", bx, by, button="left", clickCount=1)
            finally:
                await self._quiet_send("Input.setInterceptDrags", {"enabled": False}, self._session)
            await self._settle(0.2)
            await self._look()
            return {"label": f"{spot['label']} to {goal['label']}"}
        return self._target_action("clicking", "Dragging", index, "", x, y, False, _do)

    def scroll(self, direction: str = "down", amount: int = 480, index: Optional[int] = None) -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        way = str(direction or "down").lower()
        size = abs(int(amount or 480))
        self.set_cursor(state="thinking", label=f"Scrolling {way}")

        async def _do() -> Dict[str, Any]:
            await self._call_js(LOCATE_JS, None, "")
            if way in ("top", "bottom"):
                await self._eval_js_async(
                    f"window.scrollTo({{top: {'0' if way == 'top' else 'document.documentElement.scrollHeight'}, behavior: 'instant'}})"
                )
            else:
                x, y = self.width // 2, self.height // 2
                if index is not None:
                    spot = await self._find(index, "", None, None)
                    if spot.get("error"):
                        return {"success": False, "error": spot["error"]}
                    x, y = spot["x"], spot["y"]
                await self._mouse(
                    "mouseWheel", x, y,
                    deltaX={"left": -size, "right": size}.get(way, 0),
                    deltaY={"up": -size, "down": size}.get(way, 0),
                )
            await self._settle(0.15)
            await self._look()
            return {"direction": way, "amount": size}
        return self._run_action(_do, 20.0)

    def register_ephemeral_shot(self, path: str) -> None:
        """Track a temporary browser working screenshot to be deleted when the engine closes."""
        p = str(path or "").strip()
        if p and p not in self._ephemeral_shots:
            self._ephemeral_shots.append(p)

    def screenshot(self, save_dir: str = "") -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        try:
            frame = self._run_coro(self._capture_frame_async(), timeout=12.0)
            out_dir = save_dir or os.path.join(tempfile.gettempdir(), "cmdai_browser_shots")
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, f"browser_{int(time.time() * 1000)}.jpg")
            with open(path, "wb") as f:
                f.write(frame)
            self.register_ephemeral_shot(path)
            self._emit_state("frame")
            return {"success": True, "path": path, "bytes": len(frame), "url": self.url}
        except Exception as exc:
            return {"success": False, "error": _why(exc)}

    def get_console(self) -> Dict[str, Any]:
        return {
            "success": True,
            "url": self.url,
            "logs": self.console_logs[-40:],
            "error_count": sum(1 for c in self.console_logs if c.get("level") in ("error", "exception")),
        }

    def go_back(self) -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        self.set_cursor(state="thinking", label="Going back")

        async def _do() -> Dict[str, Any]:
            hist = await self._send_cdp("Page.getNavigationHistory")
            idx = int(hist.get("currentIndex", 0))
            entries = hist.get("entries") or []
            if idx > 0 and (idx > 1 or entries[0].get("url") != "about:blank"):
                await self._send_cdp("Page.navigateToHistoryEntry", {"entryId": entries[idx - 1]["id"]})
                await asyncio.sleep(0.05)
            elif len(self._tabs) > 1:
                target = self._tabs[-1][0]
                await self._send_cdp("Target.closeTarget", {"targetId": target}, session="")
                for _ in range(40):
                    if all(t != target for t, _s in self._tabs):
                        break
                    await asyncio.sleep(0.02)
                await self._quiet_send("Page.bringToFront", {}, self._session)
            else:
                return {"success": False, "error": "There is no earlier page."}
            await self._settle(0.2)
            await self._look()
            return {}
        return self._run_action(_do, 22.0)

    def read_text(self) -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        self.set_cursor(state="thinking", label="Reading page")

        async def _do() -> Dict[str, Any]:
            text = str(await self._eval_js_async("document.body ? document.body.innerText : ''") or "")
            lines = [" ".join(row.split()) for row in text.splitlines()]
            return {"text": "\n".join(row for row in lines if row)[:15000]}
        return self._run_action(_do, 12.0)

    def wait_seconds(self, seconds: float = 1.5, stop: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"success": False, "error": err}
        secs = max(0.2, min(30.0, float(seconds or 1.5)))
        self.set_cursor(state="thinking", label=f"Waiting {secs:.1f}s")
        end = time.monotonic() + secs
        while time.monotonic() < end and self.running and not (stop and stop()):
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))
        res = self._run_action(self._look, 15.0)
        if res["success"]:
            res["waited"] = secs
        return res

    def _forget_page(self) -> None:
        self.scale = 0
        self.take_control = False
        self.viewer_mode = "browser"
        self.latest_frame = b""
        self.elements = []
        self.text = ""
        for shot_p in list(self._ephemeral_shots):
            try:
                if shot_p and os.path.isfile(shot_p):
                    os.remove(shot_p)
            except OSError:
                pass
        self._ephemeral_shots.clear()

    def _stop_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def release(self) -> None:
        """End of a task: the page goes, the program waits a while for the next one."""
        with self._start_lock:
            if not self._alive():
                self.close()
                return
            self.running = False
            self._tabs = []
            try:
                self._run_coro(self._send_cdp("Target.disposeBrowserContext", {"browserContextId": self._context}, session=""), timeout=4.0)
            except Exception:
                self.close()
                return
            self._forget_page()
            self._stop_idle_timer()
            self._idle_timer = threading.Timer(_IDLE_CLOSE_S, self._close_idle)
            self._idle_timer.daemon = True
            self._idle_timer.start()
        self._emit_state("closed")

    def end_turn(self) -> None:
        """The chat's turn is over: put away a page that nobody uses any more."""
        if self.running and not self.take_control and not self.busy.locked():
            self.release()

    def _close_idle(self) -> None:
        with self._start_lock:
            if not self.running:
                self.close()

    def close(self) -> Dict[str, Any]:
        with self._start_lock:
            self._stop_idle_timer()
            self.running = False
            self.stopped_by_user = True
            ws, self._ws = self._ws, None
            if ws is not None:
                try:
                    self._run_coro(ws.close(), timeout=2.0)
                except Exception:
                    pass
            if self._proc is not None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=2.0)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
                self._proc = None
            if self._profile_dir:
                for _ in range(5):  # its helper programs let go of the files a moment later
                    shutil.rmtree(self._profile_dir, ignore_errors=True)
                    if not os.path.isdir(self._profile_dir):
                        break
                    time.sleep(0.1)
                self._profile_dir = None
            self._tabs = []
            self._forget_page()
        self._emit_state("closed")
        return {"success": True, "closed": True}


_ENGINE_SINGLETON: Optional[BrowserEngine] = None
_ENGINE_LOCK = threading.Lock()


def get_browser_engine() -> BrowserEngine:
    global _ENGINE_SINGLETON
    with _ENGINE_LOCK:
        if _ENGINE_SINGLETON is None:
            _ENGINE_SINGLETON = BrowserEngine()
        return _ENGINE_SINGLETON


_SHOT_ENGINE: Optional[BrowserEngine] = None


def take_shot_engine(width: int, height: int, mobile: bool) -> BrowserEngine:
    """A browser for screenshots, apart from the one the user sees at work."""
    global _SHOT_ENGINE
    with _ENGINE_LOCK:
        if _SHOT_ENGINE is None:
            _SHOT_ENGINE = BrowserEngine()
        eng = _SHOT_ENGINE
        if not eng.busy.acquire(blocking=False):
            eng = BrowserEngine()
    eng.width, eng.height, eng.is_mobile = width, height, mobile
    eng.scale = 2
    return eng


def give_back_shot_engine(eng: BrowserEngine) -> None:
    if eng is _SHOT_ENGINE:
        eng.release()
        eng.busy.release()
    else:
        eng.close()
