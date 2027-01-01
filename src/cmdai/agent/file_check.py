"""Check one file right after the agent wrote it, with whatever tools this computer has."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from typing import Any, List, Optional

from .verifier import verify_code_syntax

MAX_ERRORS = 20
_TIMEOUT = 8.0
# A check slower than this is named on the tool row, so it does not look stuck.
_SLOW_AFTER = 0.7
_SYNTAX_EXTS = (".py", ".pyw", ".json", ".toml")
_NODE_EXTS = (".js", ".mjs", ".cjs")
_TSC_EXTS = (".ts", ".tsx", ".mts", ".cts")
# Only checks that parse the file and never run it.
_PARSERS = {
    ".php": ["php", "-n", "-l"],
    ".rb": ["ruby", "-c"],
    ".go": ["gofmt", "-e", "-l"],
}


def check_file(path: str, content: str, ctx: Any = None) -> Optional[List[str]]:
    """Real errors in the file, [] when it is fine, None when nothing here can check it.

    A checker that is missing, slow or broken never fails the write.
    """
    notify = getattr(ctx, "on_file_check", None)
    timer = None
    shown = threading.Event()

    def _slow() -> None:
        shown.set()
        _tell(notify, True)

    if callable(notify):
        timer = threading.Timer(_SLOW_AFTER, _slow)
        timer.daemon = True
        timer.start()
    try:
        return _check(path, content, ctx)
    except Exception:
        return None
    finally:
        if timer is not None:
            timer.cancel()
            timer.join(timeout=2.0)
            if shown.is_set():
                _tell(notify, False)


def _tell(notify: Any, active: bool) -> None:
    try:
        notify(active)
    except Exception:
        pass


def describe(errors: Optional[List[str]]) -> str:
    """The line the model reads after a write."""
    if errors is None:
        return ""
    if not errors:
        return "File check: OK"
    shown = "\n".join(errors[:MAX_ERRORS])
    more = f"\n... and {len(errors) - MAX_ERRORS} more" if len(errors) > MAX_ERRORS else ""
    return f"File check: errors found. The file is saved as written; fix only these places.\n{shown}{more}"


def _check(path: str, content: str, ctx: Any) -> Optional[List[str]]:
    ext = os.path.splitext(path)[1].lower()
    workdir = getattr(ctx, "workdir", None) or os.path.dirname(os.path.abspath(path))
    checked = False
    if (ext in _SYNTAX_EXTS and not _allows_json_comments(path)) or (ext in _NODE_EXTS and shutil.which("node")):
        checked = True
        valid, error = verify_code_syntax(path, content)
        if not valid:
            return [error]

    from ..core import sandbox
    if sandbox.active():
        # Language servers and project tools run code from the project, outside the sandbox.
        return [] if checked else None

    found = _language_server(path, workdir)
    if found is None:
        if ext in (".py", ".pyw"):
            found = _ruff(path, workdir)
        elif ext in _TSC_EXTS:
            found = _tsc(path, workdir, ctx)
        elif ext in _PARSERS:
            found = _parser(_PARSERS[ext], path, workdir)
        elif ext in (".sh", ".bash"):
            from ..core.shell import find_bash
            found = _parser([find_bash(), "-n"], path, workdir)
    if found is None:
        return [] if checked else None
    return found


def _allows_json_comments(path: str) -> bool:
    """tsconfig.json and editor settings are JSON with comments."""
    low = path.replace("\\", "/").lower()
    return bool(re.search(r"/(ts|js)config[^/]*\.json$|/\.vscode/[^/]*$|/\.eslintrc\.json$|/devcontainer\.json$", low))


def _run(cmd: List[str], cwd: str, timeout: float = _TIMEOUT) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _language_server(path: str, workdir: str) -> Optional[List[str]]:
    from .lsp_client import get_lsp_client

    client, language = get_lsp_client(path, workdir)
    found = client.get_diagnostics(path, language) if client is not None and language else None
    if found is None:
        return None
    return [d["message"] for d in found if d.get("severity") == "error"]


def _parser(cmd: List[str], path: str, workdir: str) -> Optional[List[str]]:
    exe = shutil.which(cmd[0]) if cmd[0] else None
    if not exe:
        return None
    res = _run([exe, *cmd[1:], path], workdir)
    if res.returncode == 0:
        return []
    lines = [line.strip() for line in (res.stderr or res.stdout).splitlines() if line.strip()]
    return lines or None


def _up(folder: str):
    while True:
        yield folder
        parent = os.path.dirname(folder)
        if parent == folder:
            return
        folder = parent


def _ruff_rules(path: str) -> List[str]:
    """The project's own ruff rules, else only mistakes that break the program."""
    for folder in _up(os.path.dirname(os.path.abspath(path))):
        if any(os.path.isfile(os.path.join(folder, n)) for n in ("ruff.toml", ".ruff.toml")):
            return []
        try:
            with open(os.path.join(folder, "pyproject.toml"), encoding="utf-8", errors="replace") as f:
                if "[tool.ruff" in f.read():
                    return []
        except OSError:
            pass
    return ["--select", "E9,F63,F7,F82"]


def _ruff(path: str, workdir: str) -> Optional[List[str]]:
    exe = shutil.which("ruff")
    if not exe:
        return None
    res = _run([exe, "check", "--no-cache", "--output-format=json", *_ruff_rules(path), path], workdir)
    if res.returncode not in (0, 1):
        return None
    return [f"Line {(d.get('location') or {}).get('row', 1)}: {d.get('code') or 'syntax'} {d.get('message', '')}"
            for d in json.loads(res.stdout or "[]")]


def _tsc(path: str, workdir: str, ctx: Any) -> Optional[List[str]]:
    """TypeScript errors in this file, under the project's own tsconfig.json."""
    path = os.path.abspath(path)
    exe = shutil.which("tsc")
    project = ""
    for folder in _up(os.path.dirname(path)):
        if not project and os.path.isfile(os.path.join(folder, "tsconfig.json")):
            project = folder
        own = shutil.which("tsc", path=os.path.join(folder, "node_modules", ".bin"))
        if own:
            # It belongs to the project, so the user's rules for commands decide.
            allowed = getattr(ctx, "may_run_silently", None)
            if allowed is not None and allowed("tsc --noEmit"):
                exe = own
            break
        if os.path.normcase(folder) == os.path.normcase(os.path.abspath(workdir)):
            break
    if not exe:
        return None
    base = project or os.path.dirname(path)
    res = _run([exe, "--noEmit", "--pretty", "false", *(["-p", project] if project else [path])], base)
    errors, seen = [], False
    for line in res.stdout.splitlines():
        match = re.match(r"(.+?)\((\d+),\d+\): error (TS(\d+): .*)$", line.strip())
        if not match:
            continue
        seen = True
        # Without a tsconfig.json only syntax errors (TS1xxx) are certain.
        if not project and not re.fullmatch(r"1\d{3}", match[4]):
            continue
        if os.path.normcase(os.path.realpath(os.path.join(base, match[1]))) == os.path.normcase(os.path.realpath(path)):
            errors.append(f"Line {match[2]}: {match[3]}")
    return errors if res.returncode == 0 or seen else None
