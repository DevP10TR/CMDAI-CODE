"""Helper processes that must not outlive the app.

On Windows every adopted process joins one job object with "kill on close". The
system closes the job's only handle when the app ends, however it ends (closed
window, Task Manager, crash), and takes the whole process tree with it.
Elsewhere ``kill_all`` stops the process groups on a clean exit.

Windows opened for the user (editor, browser) are not adopted.
"""

from __future__ import annotations

import atexit
import os
import signal
import threading
from typing import Any, List, Optional

_LOCK = threading.Lock()
_JOB: Optional[int] = None
_PROCS: List[Any] = []


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes

    lib = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    for name, args, result in (
        ("CreateJobObjectW", [wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE),
        ("SetInformationJobObject", [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD], wintypes.BOOL),
        ("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        ("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
    ):
        function = getattr(lib, name)
        function.argtypes, function.restype = args, result
    return lib


def _new_job(kernel32: Any) -> Optional[int]:
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("Basic", Basic), ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = Extended()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        kernel32.CloseHandle(job)
        return None
    return job


def adopt(proc: Any) -> Any:
    """Tie a just started process (a ``Popen``, or anything with ``pid``) to this app."""
    global _JOB
    try:
        pid = int(proc.pid)
        with _LOCK:
            _PROCS.append(proc)
            if os.name == "nt":
                kernel32 = _kernel32()
                if _JOB is None:
                    _JOB = _new_job(kernel32)
                # PROCESS_TERMINATE | PROCESS_SET_QUOTA
                handle = kernel32.OpenProcess(0x0101, False, pid) if _JOB else None
                if handle:
                    kernel32.AssignProcessToJobObject(_JOB, handle)
                    kernel32.CloseHandle(handle)
    except Exception:
        pass
    return proc


def kill_all() -> None:
    """Stop every adopted process and what it started."""
    global _JOB
    with _LOCK:
        procs, _PROCS[:] = list(_PROCS), []
        job, _JOB = _JOB, None
    try:
        if job:
            kernel32 = _kernel32()
            kernel32.TerminateJobObject(job, 1)
            kernel32.CloseHandle(job)
    except Exception:
        pass
    for proc in procs:
        try:
            poll = getattr(proc, "poll", None)
            if callable(poll) and poll() is not None:
                continue
            if os.name != "nt" and os.getpgid(proc.pid) == proc.pid:
                os.killpg(proc.pid, signal.SIGKILL)
            elif callable(getattr(proc, "kill", None)):
                proc.kill()
        except Exception:
            pass


atexit.register(kill_all)
