"""CLI entry point for `cmdai-server` (start, status, stop)."""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

import psutil
import requests
import uvicorn

from . import __version__
from .api import create_app
from .auth import clear_state, generate_token, load_state, save_state
from .client import main as client_main
from .updater import DEFAULT_BRANCH, apply_update, check_for_updates, find_repo_root


def _cmd_start(host: str, port: int, token: str) -> int:
    tok = (token or os.environ.get("CMDAI_SERVER_TOKEN", "")).strip() or generate_token()
    app = create_app(token=tok)
    save_state(pid=os.getpid(), host=host, port=port, token=tok)

    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    print(f"CMDAI CODE Server v{__version__} (headless)")
    print(f"Listening : http://{display_host}:{port}")
    print(f"Token     : {tok}")
    print("Endpoints : /health, /api/v1/run, /api/v1/sessions, /api/v1/sessions/{{id}}/events")
    print("Press Ctrl+C to stop.\n")

    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        clear_state()
    return 0


def _cmd_status() -> int:
    state = load_state()
    if not state:
        print("CMDAI CODE Server: stopped (no state file)")
        return 1

    pid = int(state.get("pid") or 0)
    host = str(state.get("host") or "127.0.0.1")
    port = int(state.get("port") or 8790)
    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    alive = pid > 0 and psutil.pid_exists(pid)

    health_info = ""
    if alive:
        try:
            resp = requests.get(f"http://{display_host}:{port}/health", timeout=2.0)
            if resp.status_code == 200:
                data = resp.json()
                health_info = f" (sessions: {data.get('sessions', 0)})"
        except Exception:
            health_info = " (health check unreachable)"

    if alive:
        print(f"CMDAI CODE Server: running (pid={pid}) at http://{display_host}:{port}{health_info}")
        return 0

    clear_state()
    print("CMDAI CODE Server: stopped (stale state cleaned)")
    return 1


def _cmd_stop() -> int:
    state = load_state()
    if not state:
        print("CMDAI CODE Server: not running")
        return 1

    pid = int(state.get("pid") or 0)
    if pid > 0 and psutil.pid_exists(pid):
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            proc.wait(timeout=5)
            print(f"CMDAI CODE Server (pid={pid}) stopped.")
        except Exception as exc:
            print(f"Failed to stop pid={pid}: {exc}", file=sys.stderr)
            return 1
    else:
        print("CMDAI CODE Server: process already exited.")
    clear_state()
    return 0


def _cmd_update(branch: str, yes: bool, check_only: bool) -> int:
    repo_root = find_repo_root()
    if repo_root is None:
        print("Error: could not locate git repository root for cmdai-code-server.", file=sys.stderr)
        return 1

    print(f"Checking updates on branch '{branch}'...")
    info = check_for_updates(repo_root, branch=branch)
    if not info.get("ok"):
        print(f"Update check failed: {info.get('error')}", file=sys.stderr)
        return 1

    if info.get("up_to_date"):
        print(f"CMDAI CODE Server is already up to date ({branch}).")
        return 0

    behind = int(info.get("behind") or 0)
    print(f"Found {behind} new commit(s) on origin/{branch}:")
    for line in info.get("commits") or []:
        print(f"  - {line}")

    if check_only:
        return 0

    if not yes:
        try:
            ans = input("Update now? [y/N]: ").strip().lower()
        except EOFError:
            ans = ""
        if ans not in ("y", "yes", "t", "tak"):
            print("Update cancelled.")
            return 0

    res = apply_update(repo_root, branch=branch, reinstall_deps=True)
    if not res.get("ok"):
        print(f"Update failed: {res.get('error')}", file=sys.stderr)
        return 1

    print("Update complete! Restart cmdai-code-server if it is currently running.")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "run":
        return client_main(raw_argv[1:])

    parser = argparse.ArgumentParser(prog="cmdai-code-server", description="Standalone CMDAI CODE Server")
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Start the headless agent server")
    p_start.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_start.add_argument("--port", type=int, default=8790, help="Bind port (default: 8790)")
    p_start.add_argument("--token", default="", help="Bearer token (auto-generated if omitted)")

    sub.add_parser("status", help="Show server status")
    sub.add_parser("stop", help="Stop the running server")
    sub.add_parser("run", help="Run a single task on the server")

    p_update = sub.add_parser("update", help="Check and install updates from git")
    p_update.add_argument("--branch", default=DEFAULT_BRANCH, help=f"Git branch (default: {DEFAULT_BRANCH})")
    p_update.add_argument("--yes", "-y", action="store_true", help="Install update without confirmation")
    p_update.add_argument("--check", action="store_true", help="Only check for updates without installing")

    args = parser.parse_args(raw_argv)
    if args.command == "start":
        return _cmd_start(host=args.host, port=args.port, token=args.token)
    if args.command == "status":
        return _cmd_status()
    if args.command == "stop":
        return _cmd_stop()
    if args.command == "update":
        return _cmd_update(branch=args.branch, yes=args.yes, check_only=args.check)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
