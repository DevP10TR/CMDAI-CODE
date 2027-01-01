"""Standalone `cmdai code --web` runner combining CMDAI CODE's `desktop_bridge` FastAPI backend
with the lightweight Rust `cmdai-web` host serving the authentic CMDAI CODE DESKTOP UI."""

from .children import adopt as adopt_child
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from typing import Optional

from .local_auth import BRIDGE_TOKEN_ENV, TOKEN_HEADER, new_token
from .tunnel import get_app_root, get_rust_web_binary, start_web_host


def _pick_free_port(preferred: int = 8787) -> int:
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
        except OSError:
            continue
    return 8787


def _wait_for_http(url: str, token: str, timeout: float = 15.0) -> bool:
    req = urllib.request.Request(url, headers={TOKEN_HEADER: token})
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(req, timeout=1.5) as r:
                if r.status < 500:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def start_desktop_bridge_process(workdir: str, port: int, token: str) -> subprocess.Popen:
    app_root = get_app_root()
    bridge_script = os.path.join(app_root, "src", "cmdai", "desktop_bridge", "server.py")
    env = os.environ.copy()
    env[BRIDGE_TOKEN_ENV] = token
    src_dir = os.path.join(app_root, "src")
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return adopt_child(subprocess.Popen(
        [
            sys.executable,
            bridge_script,
            "--host", "127.0.0.1",
            "--port", str(port),
            "--workdir", os.path.abspath(workdir),
        ],
        cwd=app_root,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ))


def _resolve_initial_web_workdir(explicit_workdir: str) -> str:
    if explicit_workdir and os.path.isdir(explicit_workdir):
        return os.path.abspath(explicit_workdir)
    try:
        from .settings import get_settings
        cfg = get_settings().config
        ws_list = cfg.get("desktop_workspaces") or cfg.get("recent_workspaces") or []
        for ws in ws_list:
            p = ws.get("path") if isinstance(ws, dict) else ws
            if isinstance(p, str) and os.path.isdir(p):
                return os.path.abspath(p)
        last_wd = cfg.get("last_workdir") or ""
        if isinstance(last_wd, str) and os.path.isdir(last_wd):
            return os.path.abspath(last_wd)
    except Exception:
        pass
    return get_app_root()


def print_web_start_screen(web_url: str, backend_port: int, workdir: str,
                           branch: str = "web") -> None:
    """Hero screen for the running web UI, in the same shape as `cmdai --help`.

    Falls back to plain lines when rich/branding are unavailable, so the web UI
    still starts on a bare interpreter.
    """
    try:
        from .branding import get_hero_logo, get_plain_logo

        logo = get_hero_logo()
        plain_lines = get_plain_logo().splitlines()
        width = max((len(l) for l in plain_lines), default=0)
        tagline = "CMDAI CODE Web UI  ·  Rust host for the browser interface"
        pad = " " * max(0, (width - len(tagline)) // 2)
        header = f"\n{pad}[bold white]{tagline}[/]\n"
    except Exception:
        logo = ""
        header = ""

    try:
        from rich.console import Console
        from rich.table import Table
        from rich import box

        console = Console(highlight=False)
        if logo:
            for line in logo.splitlines():
                console.print(line)
            console.print(header, markup=True, highlight=False)

        def _section(title, rows):
            tbl = Table(title=f"[bold #58a6ff]{title}[/]", title_justify="left",
                        box=box.SIMPLE_HEAD, show_header=False, pad_edge=True,
                        padding=(0, 2), expand=False)
            tbl.add_column("Left", style="bold #e6edf3", no_wrap=True)
            tbl.add_column("Right", style="#8b949e")
            for left, right in rows:
                tbl.add_row(left, right)
            console.print(tbl)

        _section("Web UI", [
            ("Web UI", web_url),
            ("Workspace", os.path.abspath(workdir)),
            ("Branch", branch),
            ("Backend", f"127.0.0.1:{backend_port}"),
        ])
        _section("Controls", [
            ("Web UI link", "private: whoever opens it can edit files and run commands"),
            ("Ctrl+C", "stop the web UI and its backend"),
            ("cmdai code --web", "open another window on a different port"),
            ("/tunnel", "expose this session through a Cloudflare tunnel"),
        ])
    except Exception:
        print(f"\n  CMDAI CODE Web UI  [branch: {branch}]")
        print(f"  ● Web UI    : {web_url}")
        print(f"  ● Workspace : {os.path.abspath(workdir)}")
        print("  Press Ctrl+C to stop.\n")


def install_web_ui(app_root: str = "") -> int:
    """Explicitly install (or update) the Rust web UI on its `web` branch.

    `cmdai code --web` only STARTS the web UI, so installing has its own command.
    Installs only when the binary is missing, otherwise fast-forwards the web
    branch - the same rule the rest of the component system follows.
    """
    from .components import ensure_installed, get_component, print_web_install_screen
    from .updater import ask_in_terminal, check_update, update_component

    root = app_root or get_app_root()
    comp = get_component("web_ui")

    if comp.is_installed(root):
        print("\n  Web UI is already installed - checking for updates...")
        offer = check_update(root, components=["web_ui"])
        if not offer.items:
            print(f"  [!] {offer.error}" if offer.error else "  ✔ Web UI is up to date.")
            return 1 if offer.error else 0
        if not ask_in_terminal(offer):
            return 0
        done, detail = update_component("web_ui", root, channel="stable", rev=offer.approved["web_ui"])
        if done:
            print("  ✔ Web UI updated.")
            return 0
        print(f"  [!] update failed: {detail}")
        return 1

    print_web_install_screen(comp, root, channel="stable")
    print(f"\n  · Installing the Web UI from branch '{comp.branch_for('stable')}'...")
    print("    First build takes a few minutes; later launches are instant.\n")

    ok, detail = ensure_installed("web_ui", root)
    if not ok:
        print(f"  [!] install failed: {detail}")
        return 1
    print("  ✔ Web UI installed. Start it with: cmdai code --web")
    return 0


def run_web_ui(
    workdir: str = "",
    port: int = 8787,
    open_browser: bool = True,
    provider: str = "",
    model: str = "",
    install: bool = False,
) -> int:
    app_root = get_app_root()

    # `cmdai code --web install` is the ONLY path that builds the Rust host.
    if install:
        return install_web_ui(app_root)

    # The web UI has its own branch ('web'), no channel split.
    web_branch = "web"
    rust_bin = get_rust_web_binary()

    # This command only STARTS the web UI. If it is missing, print the install
    # panel and stop: building Rust is a multi-minute job and nobody expects a
    # launch command to start compiling. Installation is a separate, explicit
    # step - `cmdai code --update --component web` or the Settings row.
    if not rust_bin:
        try:
            from .components import get_component, print_web_install_screen
            print_web_install_screen(get_component("web_ui"), app_root, channel="stable")
        except Exception:
            print("\n  CMDAI CODE Web UI is not installed.")
            print("  Install it with: cmdai code --update --component web")
        return 1

    workdir = _resolve_initial_web_workdir(workdir)

    backend_port = _pick_free_port(7860)
    web_port = _pick_free_port(port)
    token = new_token()
    # The link carries the token; the plain address answers 401.
    web_url = f"http://127.0.0.1:{web_port}/r/{token}"

    # Shown only while the backend boots, then wiped so the logo comes first.
    live = sys.stdout.isatty()
    if live:
        print("  Starting...", end="", flush=True)

    bridge_proc = start_desktop_bridge_process(workdir, backend_port, token)
    # A cold start imports gguf/whisper and friends, which can take well over
    # 15 s on a first run; the old fixed limit reported a failure for a backend
    # that was still booting.
    ready = _wait_for_http(f"http://127.0.0.1:{backend_port}/api/bootstrap", token, timeout=60.0)
    if live:
        print("\r             \r", end="", flush=True)
    if not ready:
        print("  [!] Backend failed to start in time.")
        try:
            bridge_proc.terminate()
        except Exception:
            pass
        return 1

    web_proc = start_web_host(rust_bin, web_port, backend_port, token, local=True)

    print_web_start_screen(web_url, backend_port, workdir, branch=web_branch)

    if open_browser:
        time.sleep(0.35)
        try:
            webbrowser.open(web_url)
        except Exception:
            pass

    def _cleanup(*_):
        for p in (web_proc, bridge_proc):
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass
        sys.exit(0)

    signal.signal(signal.SIGINT, _cleanup)
    try:
        web_proc.wait()
    finally:
        for p in (web_proc, bridge_proc):
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass
    return 0
