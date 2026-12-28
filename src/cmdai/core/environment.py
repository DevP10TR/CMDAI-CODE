"""Facts about the computer and the project that the model would otherwise look up with commands."""

from __future__ import annotations

import datetime
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

_PROGRAMS = ("node", "npm", "python", "git")
_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")
_lock = threading.Lock()
_installed: Optional[str] = None
_blocks: Dict[Tuple[str, str], str] = {}


def _version(name: str) -> str:
    """'node 22.18' or '' when the program is missing or does not start."""
    path = shutil.which(name) or (shutil.which("python3") if name == "python" else None)
    # Windows also looks in the current folder, and a project must not choose what runs here.
    if not path or os.path.dirname(os.path.abspath(path)) == os.getcwd():
        return ""
    try:
        done = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=5,
            stdin=subprocess.DEVNULL, cwd=os.path.expanduser("~"),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    found = _VERSION_RE.search(done.stdout or "") if done.returncode == 0 else None
    return f"{name} {'.'.join(found.group().split('.')[:2])}" if found else ""


def installed_programs() -> str:
    """Versions of the common programs, read once per run of the app."""
    global _installed
    with _lock:
        if _installed is None:
            with ThreadPoolExecutor(max_workers=len(_PROGRAMS)) as pool:
                _installed = ", ".join(v for v in pool.map(_version, _PROGRAMS) if v)
        return _installed


def warm_up() -> None:
    """Read the versions in the background, so the first message does not wait for them."""
    threading.Thread(target=installed_programs, name="cmdai-environment", daemon=True).start()


def _system() -> str:
    if os.name == "nt":
        name = "Windows 11" if sys.getwindowsversion().build >= 22000 else "Windows 10"
        return (
            f"{name}. The command tool runs Git Bash: Unix commands, `/` in paths, "
            "`taskkill //F` for options of Windows programs."
        )
    name = f"macOS {platform.mac_ver()[0]}".strip() if sys.platform == "darwin" else platform.system()
    return f"{name}. The command tool runs Bash."


def _git(folder: str) -> str:
    """A repository further up is named: a stray one in the home folder is not the project's."""
    if os.path.exists(os.path.join(folder, ".git")):
        return "yes"
    while os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)
        if os.path.exists(os.path.join(folder, ".git")):
            return f"no, but the parent folder `{folder}` is one"
    return "no"


def environment_block(workdir: str, session_key: str = "") -> str:
    """The ENVIRONMENT part of the instructions.

    session_key keeps one text for the session: it is part of the cached prompt,
    which midnight or `git init` would otherwise invalidate.
    """
    folder = os.path.abspath(workdir)
    key = (session_key, folder)
    if session_key and key in _blocks:
        return _blocks[key]
    lines: List[str] = ["### ENVIRONMENT", f"- Workspace: `{folder}`", f"- {_system()}"]
    programs = installed_programs()
    if programs:
        lines.append(f"- Installed: {programs}")
    lines.append(f"- Git repository: {_git(folder)}. Date: {datetime.date.today().isoformat()}.")
    text = "\n".join(lines)
    if session_key:
        while len(_blocks) >= 32:
            _blocks.pop(next(iter(_blocks)), None)
        _blocks[key] = text
    return text
