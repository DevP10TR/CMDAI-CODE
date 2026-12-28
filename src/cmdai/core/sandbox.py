"""Workspace boundary detection and optional OS-level command sandboxing.

``auto`` mode never prompts, inside or outside the workspace; only explicit
``deny`` rules stop a tool there. The other modes use the workspace boundary to
enforce granular ``allow`` / ``ask`` / ``deny`` rules whenever a tool attempts
to leave the working directory.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import sys
from typing import Any, Dict, List, Optional, Tuple

from .path_utils import from_bash_path, is_within, normalize_separators

_FILE_TOOLS = {
    "read",
    "write",
    "edit",
    "multi_edit",
    "multiedit",
    "ls",
    "glob",
    "search",
    "code_search",
    "delete",
}

_CMD_TOOLS = {
    "command",
    "shell",
    "bash",
    "terminal",
    "sh",
    "cmd",
    "run_command",
}

_PATH_ARG_KEYS = (
    "path",
    "file",
    "targetfile",
    "target_file",
    "filepath",
    "file_path",
    "filename",
    "file_name",
    "dest",
    "target",
    "dir",
    "directory",
    "cwd",
)

# Regexes for detecting out-of-workspace references inside shell commands
_LEAD = r'(?:^|[\s"\'=<>;|&(])'
_WIN_ABS_PATH_RE = re.compile(_LEAD + r'([A-Za-z]:[\\/][^\s"\'`;|&<>]*)')
_POSIX_ABS_PATH_RE = re.compile(_LEAD + r'(/(?:[^\s"\'`;|&<>]+))')
_PARENT_TRAVERSAL_RE = re.compile(r'(?:^|[\s"\'=/\\])\.\.(?:[/\\]|$|\s|["\'])')
_HOME_REF_RE = re.compile(_LEAD + r'(~(?:[/\\][^\s"\'`;|&<>]*)?)')
_ENV_DIR_RE = re.compile(
    r'\$\{?(HOME|USERPROFILE|APPDATA|LOCALAPPDATA|TEMP|TMP|TMPDIR|PROGRAMFILES|SYSTEMROOT|WINDIR)\b\}?([^\s"\'`;|&<>]*)'
)
# Folders of Git Bash itself. Other "/words" on Windows are usually URLs or options.
_BASH_ROOT_RE = re.compile(r'/(?:tmp|usr|etc|home|bin|dev|opt|var|proc|mingw64|cmd|lib)(?:/|$)')


def _extract_tool_path(args: Dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return ""
    for key in _PATH_ARG_KEYS:
        val = args.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _resolve_against_workdir(raw_path: str, workdir: str) -> str:
    clean = normalize_separators(from_bash_path(raw_path))
    expanded = os.path.expanduser(clean)
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    return os.path.abspath(os.path.join(os.path.abspath(workdir or "."), expanded))


def is_command_out_of_workspace(cmd: str, workdir: str) -> Tuple[bool, str]:
    """Heuristically detect whether a shell command references paths outside *workdir*."""
    text = str(cmd or "").strip()
    if not text or not workdir:
        return False, ""

    abs_work = os.path.abspath(workdir)

    # 1. Explicit parent directory traversal (`..`)
    if _PARENT_TRAVERSAL_RE.search(text):
        return True, "command references parent directory ('..')"

    # 2. Home directory reference (`~` or `~/...`)
    m_home = _HOME_REF_RE.search(text)
    if m_home:
        cand = os.path.abspath(os.path.expanduser(m_home.group(1)))
        if not is_within(abs_work, cand):
            return True, f"command references path outside workspace ({m_home.group(1)})"

    # 3. Windows absolute paths (e.g. C:\Windows, D:\other)
    for m in _WIN_ABS_PATH_RE.finditer(text):
        cand = os.path.abspath(normalize_separators(m.group(1)))
        if not is_within(abs_work, cand):
            return True, f"command references path outside workspace ({m.group(1)})"

    # 4. Folders named by a variable ($HOME, ${TEMP}/x)
    for m in _ENV_DIR_RE.finditer(text):
        base = os.path.expanduser("~") if m.group(1) == "HOME" else os.environ.get(m.group(1), "")
        if base and not is_within(abs_work, os.path.abspath(base + m.group(2))):
            return True, f"command references path outside workspace ({m.group(0)})"

    # 5. POSIX absolute paths, which Git Bash also uses on Windows (/c/Users, /tmp)
    for m in _POSIX_ABS_PATH_RE.finditer(text):
        raw = m.group(1).rstrip(")")
        if raw in ("/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr"):
            continue
        cand = from_bash_path(raw)
        if os.name == "nt" and cand == raw and not _BASH_ROOT_RE.match(raw):
            continue
        if not is_within(abs_work, os.path.abspath(cand)):
            return True, f"command references path outside workspace ({raw})"

    return False, ""


def is_out_of_workspace_tool(
    tool_name: str,
    args: Dict[str, Any],
    workdir: str,
) -> Tuple[bool, str]:
    """Return ``(True, reason)`` if *tool_name* with *args* escapes *workdir*."""
    if not workdir:
        return False, ""
    name = str(tool_name or "").lower().strip()
    abs_work = os.path.abspath(workdir)

    if name in _FILE_TOOLS:
        raw_path = _extract_tool_path(args or {})
        if not raw_path:
            return False, ""
        resolved = _resolve_against_workdir(raw_path, abs_work)
        if not is_within(abs_work, resolved):
            return True, f"path '{raw_path}' is outside workspace '{abs_work}'"
        return False, ""

    if name in _CMD_TOOLS:
        cmd_text = str((args or {}).get("cmd") or (args or {}).get("command") or "").strip()
        cwd_arg = str((args or {}).get("cwd") or "").strip()
        if cwd_arg:
            resolved_cwd = _resolve_against_workdir(cwd_arg, abs_work)
            if not is_within(abs_work, resolved_cwd):
                return True, f"cwd '{cwd_arg}' is outside workspace '{abs_work}'"
        return is_command_out_of_workspace(cmd_text, abs_work)

    return False, ""


def detect_available_sandbox() -> str:
    """Return the best available OS-level sandbox backend on the current host."""
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "bwrap"
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "seatbelt"
    if shutil.which("docker"):
        return "docker"
    return "none"


def build_sandboxed_command(
    cmd: str,
    workdir: str,
    sandbox_mode: str = "off",
    docker_image: str = "python:3.12-slim",
) -> Tuple[Optional[List[str]], str]:
    """Wrap *cmd* in an OS-level sandbox argv if requested and available.

    Returns ``(argv_or_None, backend_used)``. When ``argv`` is ``None``, the
    caller should run *cmd* normally without sandboxing.
    """
    mode = str(sandbox_mode or "off").lower().strip()
    if mode in ("", "off", "none", "false"):
        return None, "off"

    abs_work = os.path.abspath(workdir or ".")
    if mode == "auto":
        mode = detect_available_sandbox()

    if mode == "bwrap" and sys.platform.startswith("linux") and shutil.which("bwrap"):
        argv = [
            "bwrap",
            "--ro-bind", "/", "/",
            "--bind", abs_work, abs_work,
            "--dev", "/dev",
            "--proc", "/proc",
            "--tmpfs", "/tmp",
            "--chdir", abs_work,
            "--unshare-pid",
            "--",
            "sh", "-c", cmd,
        ]
        return argv, "bwrap"

    if mode == "seatbelt" and sys.platform == "darwin" and shutil.which("sandbox-exec"):
        escaped = abs_work.replace('"', '\\"')
        profile = (
            "(version 1)"
            "(allow default)"
            "(deny file-write*)"
            f'(allow file-write* (subpath "{escaped}") (subpath "/tmp") (subpath "/private/tmp"))'
        )
        return ["sandbox-exec", "-p", profile, "sh", "-c", cmd], "seatbelt"

    if mode == "docker" and shutil.which("docker"):
        argv = [
            "docker", "run", "--rm",
            "-v", f"{abs_work}:/workspace",
            "-w", "/workspace",
            docker_image,
            "sh", "-c", cmd,
        ]
        return argv, "docker"

    return None, "none"
