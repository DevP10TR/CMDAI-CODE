"""The one shell behind the `command` tool: Bash on every system.

On Windows that is Git Bash. The Bash of WSL is skipped on purpose: it runs in
a separate Linux system with other paths and other installed programs.
"""

from __future__ import annotations

from .children import adopt as adopt_child
import hashlib
import os
import platform
import shutil
import signal
import subprocess
import tempfile
import threading
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

MISSING_BASH = (
    "Bash was not found, so commands cannot run. "
    + ("Install it with: cmdai code --install-bash" if os.name == "nt"
       else "Install bash with your package manager.")
)

# Portable Git for Windows: unpacked into a folder of its own, without administrator rights
# or changes to the system. Both hashes are published with the release.
_GIT_URL = "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/"
_GIT_FILES: Dict[str, Tuple[str, str]] = {
    "amd64": ("PortableGit-2.56.1.2-64-bit.7z.exe",
              "61c3b2828a05e801c8b0f70abfd6df3d8af8c25dfd117d96aadb28f6f326f391"),
    "arm64": ("PortableGit-2.56.1.2-arm64.7z.exe",
              "6f417e0941afd7fb2db81ffea2984bb77b8df23e595cb183bc38fb3b6d43e30e"),
}
_install_lock = threading.Lock()

# The command travels in a file: Git Bash changes backslashes in long arguments,
# and Windows limits their length. Bash reads the file, deletes it, then runs it.
_BOOTSTRAP = '__cmd=$(<"$1"); rm -f -- "$1"; set --; eval "$__cmd"'

_found = ""


def _own_git_dir() -> str:
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "cmdai-git")


def _windows_candidates() -> List[str]:
    roots: List[str] = []
    git = shutil.which("git")
    if git:
        # <root>/cmd/git.exe, <root>/bin/git.exe or <root>/mingw64/bin/git.exe
        parent = os.path.dirname(os.path.dirname(os.path.abspath(git)))
        roots += [parent, os.path.dirname(parent)]
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\GitForWindows") as key:
                    roots.append(str(winreg.QueryValueEx(key, "InstallPath")[0]))
            except OSError:
                pass
    except ImportError:
        pass
    for var, tail in (("ProgramFiles", "Git"), ("ProgramFiles(x86)", "Git"), ("LOCALAPPDATA", r"Programs\Git")):
        if os.environ.get(var):
            roots.append(os.path.join(os.environ[var], tail))
    roots.append(_own_git_dir())
    return [os.path.join(root, "bin", "bash.exe") for root in roots]


def find_bash() -> str:
    """Path to Bash, or "" when it is not installed. A later install is noticed."""
    global _found
    if _found and os.path.isfile(_found):
        return _found
    if os.name == "nt":
        _found = next((p for p in _windows_candidates() if os.path.isfile(p)), "")
        if _found and not shutil.which("git"):
            # Updates and checkpoints call git by name.
            git_dir = os.path.join(os.path.dirname(os.path.dirname(_found)), "cmd")
            os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + git_dir
    else:
        _found = shutil.which("bash") or ""
    return _found


def install_bash(report: Callable[[str], None] = print) -> bool:
    """Download Git Bash when Windows has none. True when Bash is ready to use."""
    if find_bash() or os.name != "nt":
        return bool(find_bash())
    with _install_lock:
        if find_bash():
            return True
        name, sha256 = _GIT_FILES.get(platform.machine().lower(), _GIT_FILES["amd64"])
        target = _own_git_dir()
        work = target + ".new"
        report("Downloading Bash (66 MB, once)...")
        try:
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work)
            archive = os.path.join(work, name)
            digest = hashlib.sha256()
            with urllib.request.urlopen(_GIT_URL + name, timeout=60) as source, open(archive, "wb") as out:
                while chunk := source.read(1 << 20):
                    digest.update(chunk)
                    out.write(chunk)
            if digest.hexdigest() != sha256:
                raise OSError("the downloaded file is damaged or was changed")
            unpacked = os.path.join(work, "git")
            _unpack(archive, unpacked)
            if not os.path.isfile(os.path.join(unpacked, "bin", "bash.exe")):
                raise OSError("the downloaded file could not be unpacked")
            # Moved into place only when complete, so a broken download is never used.
            shutil.rmtree(target, ignore_errors=True)
            os.replace(unpacked, target)
        except (OSError, subprocess.SubprocessError) as exc:
            report(f"Bash was not installed: {exc}. Try again with: cmdai code --install-bash")
            return False
        finally:
            shutil.rmtree(work, ignore_errors=True)
        report("Bash is installed.")
        return bool(find_bash())


def _unpack(archive: str, folder: str) -> None:
    subprocess.run([archive, "-y", f"-o{folder}"], check=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)


def popen(cmd: str, **kwargs: Any) -> "subprocess.Popen[Any]":
    """Start `cmd` in Bash. `kill_tree` later stops it with everything it started."""
    from . import sandbox
    if sandbox.active():
        return _popen_isolated(cmd, kwargs)
    bash = find_bash()
    if not bash:
        raise FileNotFoundError(MISSING_BASH)
    fd, script = tempfile.mkstemp(prefix="cmdai_cmd_", suffix=".sh")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(cmd.replace("\r\n", "\n").encode("utf-8", "surrogateescape"))
        if os.name == "nt":
            kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)
        else:
            kwargs.setdefault("start_new_session", True)
        proc = subprocess.Popen([bash, "-c", _BOOTSTRAP, "bash", script.replace("\\", "/")], **kwargs)
    except BaseException:
        os.unlink(script)
        raise
    proc._cmdai_script = script  # type: ignore[attr-defined]
    adopt_child(proc)  # before its own job, which then nests inside the app's
    if os.name == "nt":
        proc._cmdai_job = _new_job(proc)  # type: ignore[attr-defined]
    return proc


def _popen_isolated(cmd: str, kwargs: Dict[str, Any]) -> "subprocess.Popen[Any]":
    """`popen` inside the sandbox. It never falls back to running outside of it."""
    from . import sandbox

    argv, container = sandbox.isolated_command(cmd, kwargs.get("cwd") or os.getcwd())
    kwargs = {**kwargs, "cwd": None, "env": sandbox.outer_environment()}
    if os.name == "nt":
        kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)
    else:
        kwargs.setdefault("start_new_session", True)
    proc = subprocess.Popen(argv, **kwargs)
    proc._cmdai_container = container  # type: ignore[attr-defined]
    adopt_child(proc)  # before its own job, which then nests inside the app's
    if os.name == "nt":
        proc._cmdai_job = _new_job(proc)  # type: ignore[attr-defined]
    return proc


def run(cmd: str, timeout: Optional[float] = None, **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """`subprocess.run` for one Bash command that leaves nothing running after a timeout."""
    proc = popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException as exc:
        kill_tree(proc)
        out, err = proc.communicate()
        if isinstance(exc, subprocess.TimeoutExpired):
            exc.stdout, exc.stderr = out, err
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def kill_tree(proc: "subprocess.Popen[Any]") -> None:
    """Stop a process from `popen` and every process it started."""
    container = getattr(proc, "_cmdai_container", "")
    if container:
        # Ending the Docker client alone would leave the container running.
        from .sandbox import kill_container
        kill_container(container)
    job = getattr(proc, "_cmdai_job", None)
    if job is not None:
        job.terminate()
    elif os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        except OSError:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        # Still there when Bash was stopped before it read the file.
        os.unlink(getattr(proc, "_cmdai_script", ""))
    except OSError:
        pass


class _Job:
    """Windows job object. Git Bash hides its children from `taskkill /T`; a job does not lose them."""

    def __init__(self, kernel32: Any, handle: int):
        self._kernel32 = kernel32
        self._handle = handle

    def terminate(self) -> None:
        self._kernel32.TerminateJobObject(self._handle, 1)

    def __del__(self) -> None:
        self._kernel32.CloseHandle(self._handle)


def _new_job(proc: "subprocess.Popen[Any]") -> Optional[_Job]:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    signatures: Dict[str, Any] = {
        "CreateJobObjectW": ([wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE),
        "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (args, result) in signatures.items():
        function = getattr(kernel32, name)
        function.argtypes, function.restype = args, result
    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        return None
    job = _Job(kernel32, handle)
    return job if kernel32.AssignProcessToJobObject(handle, int(proc._handle)) else None  # type: ignore[attr-defined]
