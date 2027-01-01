"""Workspace boundary detection and optional OS-level command sandboxing.

``auto`` mode never prompts, inside or outside the workspace; only explicit
``deny`` rules stop a tool there. The other modes use the workspace boundary to
enforce granular ``allow`` / ``ask`` / ``deny`` rules whenever a tool attempts
to leave the working directory.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import uuid
from typing import Any, Callable, Dict, List, Sequence, Tuple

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


DEFAULT_IMAGE = "python:3.12"
_CONTAINER_ROOT = "/workspace"
# Longest command that still fits into the arguments of a Windows program.
_MAX_COMMAND = 30_000

# The sandbox of this process. `cmdai code --sdk` sets it once, before any agent runs.
_backend = ""
_image = DEFAULT_IMAGE
_roots: Callable[[], List[str]] = list
_hidden: List[str] = []


def detect_available_sandbox() -> str:
    """The sandbox this computer can use: "bwrap", "docker" or "none"."""
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "bwrap"
    if shutil.which("docker"):
        try:
            done = subprocess.run(
                ["docker", "info", "--format", "{{.OSType}}"], capture_output=True, text=True, timeout=20,
                stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return "none"
        # Installed is not enough: Docker Desktop must be running, with Linux containers.
        if done.returncode == 0 and done.stdout.strip() == "linux":
            return "docker"
    return "none"


def activate(backend: str, roots: Callable[[], List[str]], image: str = "", hidden: Sequence[str] = ()) -> None:
    """Run every agent command of this process in the sandbox from now on.

    ``roots`` returns the folders agents may work in. ``hidden`` are folders that
    commands must not read, because they hold keys or tokens.
    """
    global _backend, _roots, _image, _hidden
    if backend not in ("", "bwrap", "docker"):
        raise ValueError(f"Unknown sandbox: {backend}")
    _backend, _roots, _image, _hidden = backend, roots, image or DEFAULT_IMAGE, list(hidden)


def active() -> str:
    """The sandbox in use, or "" when commands run directly on this computer."""
    return _backend


def _root_of(cwd: str) -> str:
    cwd = os.path.realpath(cwd)
    found = [r for r in (os.path.realpath(r) for r in _roots()) if is_within(r, cwd)]
    if not found:
        raise PermissionError(f"The folder '{cwd}' is not allowed.")
    return max(found, key=len)


def isolated_command(cmd: str, cwd: str) -> Tuple[List[str], str]:
    """``(argv, container name)`` that runs ``cmd`` with access only to the project of ``cwd``."""
    if len(cmd) > _MAX_COMMAND:
        raise ValueError("The command is too long for the sandbox. Write it to a file and run the file.")
    root, cwd = _root_of(cwd), os.path.realpath(cwd)
    git = os.path.join(root, ".git")
    if _backend == "bwrap":
        home = os.path.realpath(os.path.expanduser("~"))
        argv = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
        for folder in dict.fromkeys([home, *(os.path.realpath(h) for h in _hidden)]):
            if os.path.isdir(folder) and folder != "/":
                argv += ["--tmpfs", folder]
        argv += ["--bind", root, root]
        if os.path.exists(git):
            # Its config can name programs, which Git would start outside the sandbox.
            argv += ["--ro-bind", git, git]
        argv += ["--chdir", cwd, "--unshare-pid", "--die-with-parent", "--clearenv"]
        for key, value in _inner_environment().items():
            argv += ["--setenv", key, value]
        return [*argv, "--", "bash", "-c", cmd], ""
    if _backend == "docker":
        name = f"cmdai-{uuid.uuid4().hex[:12]}"
        inside = "/".join([_CONTAINER_ROOT, *(p for p in os.path.relpath(cwd, root).split(os.sep) if p != ".")])
        argv = ["docker", "run", "--rm", "--init", "--name", name, "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--pids-limit", "512", "-v", f"{root}:{_CONTAINER_ROOT}"]
        if os.path.exists(git):
            argv += ["-v", f"{git}:{_CONTAINER_ROOT}/.git:ro"]
        if hasattr(os, "getuid"):
            argv += ["--user", f"{os.getuid()}:{os.getgid()}"]
        for key, value in _inner_environment().items():
            if key != "PATH":
                argv += ["-e", f"{key}={value}"]
        # The agent knows the project by its path on this computer.
        for spelling in dict.fromkeys([root, root.replace("\\", "/")]):
            cmd = cmd.replace(spelling, _CONTAINER_ROOT)
        return [*argv, "-w", inside, _image, "bash", "-c", cmd], name
    raise RuntimeError("The sandbox is off.")


def _inner_environment() -> Dict[str, str]:
    """What a command may know about this computer: no keys and no tokens."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp", "LANG": "C.UTF-8",
            "PYTHONUNBUFFERED": "1", "NO_COLOR": "1"}


def outer_environment() -> Dict[str, str]:
    """For the Docker client or bwrap itself; commands get `_inner_environment`."""
    return dict(os.environ)


def kill_container(name: str) -> None:
    try:
        subprocess.run(["docker", "kill", name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=20,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


def instructions() -> str:
    """What the agent has to know about the sandbox."""
    if not _backend:
        return ""
    place = f"at {_CONTAINER_ROOT}" if _backend == "docker" else "at its usual path"
    return ("### SANDBOX\n"
            f"Commands run in an isolated Linux system with Bash. The project is {place}, everything outside of it "
            "is hidden or read-only, and `.git` is read-only, so you cannot commit. Programs that you start "
            "there are not reachable from the user's browser.")
