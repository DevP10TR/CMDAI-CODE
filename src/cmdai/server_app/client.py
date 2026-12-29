"""CLI runner client `cmdai-run` for sending tasks to cmdai-server."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

import requests

from .auth import load_state


def combine_prompt_and_stdin(prompt: str, stdin_text: str) -> str:
    """Combine CLI prompt text and piped stdin input cleanly."""
    p = (prompt or "").strip()
    s = (stdin_text or "").strip()
    if p and s:
        return f"{p}\n\n<stdin>\n{s}\n</stdin>"
    return p or s


def resolve_connection(server: str = "", token: str = "") -> Tuple[str, str]:
    """Resolve server URL and token from args, env vars, or ~/.cmdai-server/state.json."""
    url = (server or os.environ.get("CMDAI_SERVER_URL", "")).strip()
    tok = (token or os.environ.get("CMDAI_SERVER_TOKEN", "")).strip()
    if not url or not tok:
        state = load_state() or {}
        if not url and state.get("port"):
            host = str(state.get("host") or "127.0.0.1")
            if host == "0.0.0.0":
                host = "127.0.0.1"
            url = f"http://{host}:{int(state['port'])}"
        if not tok and state.get("token"):
            tok = str(state["token"])
    return url.rstrip("/"), tok


def format_event_line(ev: Dict[str, Any]) -> Optional[str]:
    """Format a single SSE event for default human-readable terminal output."""
    etype = ev.get("type")
    if etype == "tool_start":
        tool = ev.get("tool") or "tool"
        args = str(ev.get("args") or "").strip()
        return f"● {tool} {args}".rstrip()
    if etype == "tool_end":
        tool = ev.get("tool") or "tool"
        if ev.get("ok", True):
            return f"✓ {tool}"
        return f"✗ {tool}: {ev.get('error') or 'failed'}"
    return None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="cmdai-code-server run", description="Run a single task on CMDAI CODE Server")
    parser.add_argument("prompt", nargs="?", default="", help="Task prompt for the agent")
    parser.add_argument("--server", default="", help="Server URL (default: auto-detect or http://127.0.0.1:8790)")
    parser.add_argument("--token", default="", help="Bearer token (default: auto-detect from state.json)")
    parser.add_argument("--workdir", default=".", help="Working directory on the server")
    parser.add_argument("--model", default="", help="Override model")
    parser.add_argument("--provider", default="", help="Override provider")
    parser.add_argument("--max-steps", type=int, default=0, help="Maximum agent turns (0 = unlimited)")
    parser.add_argument("--file", dest="files", action="append", default=[], help="Attach file(s) to prompt")
    parser.add_argument("--json", dest="json_mode", action="store_true", help="Output raw JSONL events")
    parser.add_argument("-q", "--quiet", action="store_true", help="Output only the final response text")

    args = parser.parse_args(argv)

    stdin_text = ""
    if not sys.stdin.isatty():
        stdin_text = sys.stdin.read()

    full_prompt = combine_prompt_and_stdin(args.prompt, stdin_text)
    if not full_prompt:
        print("Error: provide a prompt or pipe input via stdin.", file=sys.stderr)
        return 2

    url, token = resolve_connection(args.server, args.token)
    if not url:
        print("Error: server URL not found. Start `cmdai-code-server start` or pass --server.", file=sys.stderr)
        return 2

    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    payload = {
        "prompt": full_prompt,
        "workdir": os.path.abspath(args.workdir),
        "provider": args.provider,
        "model": args.model,
        "max_turns": args.max_steps,
        "files": args.files or None,
        "stream": True,
    }

    try:
        resp = requests.post(
            f"{url}/api/v1/run",
            headers=headers,
            json=payload,
            stream=True,
            timeout=(10, None),
        )
    except requests.RequestException as exc:
        print(f"Connection error: {exc}", file=sys.stderr)
        return 1

    if resp.status_code != 200:
        print(f"Server error ({resp.status_code}): {resp.text}", file=sys.stderr)
        return 1

    final_result: Optional[Dict[str, Any]] = None
    for raw_line in resp.iter_lines(decode_unicode=True):
        if not raw_line or not raw_line.startswith("data: "):
            continue
        data_str = raw_line[6:].strip()
        try:
            ev = json.loads(data_str)
        except json.JSONDecodeError:
            continue

        if args.json_mode:
            print(json.dumps(ev, ensure_ascii=False), flush=True)
        elif not args.quiet:
            line = format_event_line(ev)
            if line:
                print(line, flush=True)

        if ev.get("type") == "result":
            final_result = ev

    if final_result is None:
        return 1

    ok = bool(final_result.get("ok", True))
    if not args.json_mode:
        response_text = str(final_result.get("response") or "").strip()
        if response_text:
            if not args.quiet:
                print()
            print(response_text)
        if not ok and final_result.get("error"):
            print(f"Error: {final_result['error']}", file=sys.stderr)

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
