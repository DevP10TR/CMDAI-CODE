"""The folder window of the Windows File Explorer."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Optional

_ASK = """
import ctypes, sys
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except (AttributeError, OSError):
    pass
import tkinter
from tkinter import filedialog
window = tkinter.Tk()
window.withdraw()
window.attributes("-topmost", True)
path = filedialog.askdirectory(parent=window, initialdir=sys.argv[1], title="Project folder", mustexist=True)
sys.stdout.buffer.write(str(path).encode("utf-8"))
"""


def ask_folder(start: str) -> Optional[str]:
    """Let the user pick a folder in the window of the Windows Explorer.

    Empty when they cancelled, None when the window cannot be shown.
    """
    if os.name != "nt":
        return None
    try:
        done = subprocess.run([sys.executable, "-I", "-c", _ASK, start], capture_output=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        return None
    path = done.stdout.decode("utf-8", "replace").strip()
    return None if done.returncode else os.path.abspath(path) if path else ""
