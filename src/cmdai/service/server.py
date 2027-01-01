"""The SDK server: conversations over HTTP, and starting, finding and stopping that server."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core import sandbox
from ..core.local_auth import (
    SERVER_TOKEN_ENV,
    is_loopback,
    new_token,
)
from ..core.path_utils import is_within
from ..core.secret_store import write_json
from ..core.settings import get_settings
from ..mcp.client import MCPClient
from .conversations import ConversationManager, ServiceError

DEFAULT_PORT = 4096
_IDLE_SECONDS = 600.0


def service_dir() -> str:
    return os.path.abspath(os.environ.get("CMDAI_SDK_DIR") or os.path.join(os.path.expanduser("~"), ".cmdai-sdk"))


def _state_path() -> str:
    return os.path.join(service_dir(), "server.json")


def _read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class ServiceSettings:
    """What agents of the server may use. A server open to the network has its own, stricter choices."""

    def __init__(self, folder: str, network: bool, mcp_names: Optional[Callable[[], List[str]]] = None):
        self._path = os.path.join(folder, "settings.json")
        self._profile = "network" if network else "local"
        self._default = not network
        self._names = mcp_names or _mcp_names
        self._lock = threading.Lock()

    def _saved(self) -> Dict[str, Any]:
        data = _read_json(self._path).get(self._profile)
        return data if isinstance(data, dict) else {}

    def view(self) -> Dict[str, Any]:
        """Every MCP server with its state, for people and programs."""
        saved = self._saved()
        chosen = saved.get("mcp") if isinstance(saved.get("mcp"), dict) else {}
        return {
            "folders": [f for f in saved.get("folders") or [] if isinstance(f, str)],
            "mcp": {name: bool(chosen.get(name, self._default)) for name in self._names()},
            "browser": bool(saved.get("browser", self._default)),
            "subagents": bool(saved.get("subagents", True)),
        }

    def __call__(self) -> Dict[str, Any]:
        view = self.view()
        return {**view, "mcp": [name for name, on in view["mcp"].items() if on]}

    def change(self, changes: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = _read_json(self._path)
            saved = self._saved()
            for key in ("browser", "subagents"):
                if isinstance(changes.get(key), bool):
                    saved[key] = changes[key]
            if isinstance(changes.get("mcp"), dict):
                saved["mcp"] = {**(saved.get("mcp") or {}), **{str(k): bool(v) for k, v in changes["mcp"].items()}}
            folders = [f for f in saved.get("folders") or [] if isinstance(f, str)]
            if changes.get("add_folder"):
                path = os.path.realpath(str(changes["add_folder"]))
                if not os.path.isdir(path):
                    raise ServiceError(f"There is no folder '{path}'.")
                if sandbox.active() and is_within(path, service_dir()):
                    raise ServiceError("This folder holds the token of the server, so the sandbox cannot use it.")
                if path not in folders:
                    folders.append(path)
            if changes.get("remove_folder"):
                gone = os.path.normcase(os.path.realpath(str(changes["remove_folder"])))
                folders = [f for f in folders if os.path.normcase(f) != gone]
            saved["folders"] = folders
            data[self._profile] = saved
            write_json(self._path, data)
        return self.view()


def _mcp_names() -> List[str]:
    try:
        servers = MCPClient().load_config(get_settings().base_dir)
        return sorted(n for n, c in servers.items() if c.get("enabled", True))
    except Exception:
        return []


# ------------------------------------------------------------ the process


def _listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            # Without it another program could take over the same port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return sock
    except OSError:
        sock.close()
        raise


def serve(
    workdir: str,
    host: str = "127.0.0.1",
    port: int = 0,
    token: str = "",
    isolation: Optional[bool] = None,
    background: bool = False,
    say: Callable[[str], None] = print,
) -> int:
    """Run the server until it is stopped. ``background`` closes it after ten idle minutes."""
    network = not is_loopback(host)
    running = find_server()
    if running:
        say(f"[!] CMDAI CODE SDK already runs at {running['url']}. Stop it with: cmdai code --sdk --stop")
        return 1
    if isolation if isolation is not None else network:
        backend = sandbox.detect_available_sandbox()
        if backend == "none":
            say("[!] The sandbox needs Docker (running, with Linux containers)"
                + (" or bubblewrap." if sys.platform.startswith("linux") else "."))
            if network:
                say("    To open the server to the network without it, add --no-sandbox. "
                    "Anyone with the token can then run commands on this computer.")
            return 1
    else:
        backend = ""

    try:
        sock = _listen(host, port or DEFAULT_PORT)
    except OSError as exc:
        if not background:
            say(f"[!] Cannot use {host}:{port or DEFAULT_PORT}: {exc.strerror or exc}. Choose another port with --port.")
            return 1
        sock = _listen(host, 0)

    import uvicorn

    from .api import create_app

    folder = service_dir()
    os.makedirs(folder, exist_ok=True)
    settings = ServiceSettings(folder, network)
    if backend:
        image = str((get_settings().config.get("server") or {}).get("sandbox_image") or "")
        repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        sandbox.activate(backend, lambda: settings()["folders"], image, [folder, repo])
    settings.change({"add_folder": workdir})
    manager = ConversationManager(folder, settings)
    token, owner = token or new_token(), new_token()
    last = [time.monotonic()]
    uv: List[Any] = []

    def close() -> None:
        uv[0].should_exit = True

    app = create_app(manager, settings, token, owner, not network, close, lambda: last.__setitem__(0, time.monotonic()))
    uv.append(uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, timeout_graceful_shutdown=3)))
    real_port = sock.getsockname()[1]
    shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{f'[{shown}]' if ':' in shown else shown}:{real_port}"
    write_json(_state_path(), {"url": url, "pid": os.getpid(), "token": owner}, private=True)

    def watch() -> None:
        while not uv[0].should_exit:
            time.sleep(5)
            if manager.busy():
                last[0] = time.monotonic()
            elif time.monotonic() - last[0] > _IDLE_SECONDS:
                close()

    if background:
        threading.Thread(target=watch, daemon=True).start()
    say("")
    say("  ⌬  CMDAI CODE SDK")
    say(f"     Address  {url}")
    say(f"     Token    {token}")
    say(f"     Sandbox  {backend or 'off'}")
    if network:
        say("     [!] Open to the network without encryption. Put it behind HTTPS, or use a VPN.")
    say("     Chat: cmdai code --sdk   ·   Stop: Ctrl+C")
    try:
        uv[0].run(sockets=[sock])
    except KeyboardInterrupt:
        pass
    finally:
        manager.close()
        if _read_json(_state_path()).get("token") == owner:
            os.unlink(_state_path())
    return 0


def call(url: str, token: str, path: str, method: str = "GET", data: Optional[Dict[str, Any]] = None, timeout: float = 15.0) -> Dict[str, Any]:
    """One JSON request. Raises `ServiceError` with the server's own words."""
    request = urllib.request.Request(
        f"{url}{path}", method=method, data=json.dumps(data).encode("utf-8") if data is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return json.loads(reply.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            why = json.loads(exc.read().decode("utf-8", "replace"))
            text = str(why.get("error") or why)
        except (ValueError, AttributeError):
            text = f"HTTP {exc.code}"
        raise ServiceError(text, exc.code) from None
    except (OSError, ValueError) as exc:
        raise ServiceError(f"The server at {url} does not answer ({getattr(exc, 'reason', exc)}).", 0) from None


def find_server() -> Dict[str, Any]:
    """Address and owner token of the server on this computer, or {}."""
    state = _read_json(_state_path())
    if not state.get("url") or not state.get("token"):
        return {}
    try:
        call(state["url"], state["token"], "/api/v1/health", timeout=3)
    except ServiceError:
        return {}
    return state


def ensure_server(workdir: str, isolation: Optional[bool] = None, timeout: float = 60.0) -> Dict[str, Any]:
    """The server of this computer; starts one in the background when there is none."""
    state = find_server()
    if state:
        if isolation is not None:
            on = bool(call(state["url"], state["token"], "/api/v1/health").get("sandbox"))
            if on != isolation:
                raise ServiceError(f"The server already runs with the sandbox {'on' if on else 'off'}. "
                                   "Stop it first: cmdai code --sdk --stop")
    else:
        folder = service_dir()
        os.makedirs(folder, exist_ok=True)
        command = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "__main__.py"), os.path.abspath(workdir)]
        if isolation is not None:
            command.append("--sandbox" if isolation else "--no-sandbox")
        env = {k: v for k, v in os.environ.items() if k != SERVER_TOKEN_ENV}
        log = os.path.join(folder, "server.log")
        flags: Dict[str, Any] = {"start_new_session": True}
        if os.name == "nt":
            flags = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        with open(log, "wb") as out:
            process = subprocess.Popen(command, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out, **flags)
        deadline = time.monotonic() + timeout
        while not state:
            if process.poll() is not None or time.monotonic() > deadline:
                state = find_server()  # another window may have been faster
                if state:
                    break
                with open(log, "r", encoding="utf-8", errors="replace") as handle:
                    raise ServiceError(f"The server did not start.\n{handle.read()[-1500:].strip()}", 0)
            time.sleep(0.15)
            state = find_server()
    call(state["url"], state["token"], "/api/v1/settings", "PATCH", {"add_folder": os.path.abspath(workdir)})
    return state


def stop_server(timeout: float = 20.0) -> Tuple[bool, str]:
    state = find_server()
    if not state:
        return False, "CMDAI CODE SDK is not running."
    call(state["url"], state["token"], "/api/v1/shutdown", "POST", {})
    deadline = time.monotonic() + timeout
    while os.path.exists(_state_path()) and time.monotonic() < deadline:
        time.sleep(0.1)
    return True, "CMDAI CODE SDK stopped."
