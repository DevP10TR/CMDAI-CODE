"""Cross-platform helpers for Windows, Linux, and macOS."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from typing import Optional


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def is_windows() -> bool:
    return sys.platform == "win32"


def is_apple_silicon() -> bool:
    return is_macos() and platform.machine().lower() in ("arm64", "aarch64")


def preferred_llama_backend() -> str:
    """Return the best local llama.cpp acceleration backend for the host OS."""
    if is_apple_silicon():
        return "metal"
    if is_macos():
        return "cpu"
    return "vulkan"


def copy_to_clipboard(text: str) -> bool:
    """Copy *text* to the system clipboard on Windows, macOS, or Linux."""
    data = str(text or "")
    try:
        if is_macos():
            subprocess.run(["pbcopy"], input=data.encode("utf-8"), check=True, timeout=3)
            return True
        if is_windows():
            subprocess.run(["clip"], input=data.encode("utf-16le"), check=True, timeout=3)
            return True
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, input=data.encode("utf-8"), check=True, timeout=3)
                return True
    except Exception:
        return False
    return False


def paste_from_clipboard() -> Optional[str]:
    """Read text from the system clipboard on Windows, macOS, or Linux."""
    try:
        if is_macos():
            out = subprocess.check_output(["pbpaste"], timeout=3)
            return out.decode("utf-8", errors="replace")
        if is_linux():
            for cmd in (["wl-paste", "-n"], ["xclip", "-o", "-selection", "clipboard"], ["xsel", "--clipboard", "--output"]):
                if shutil.which(cmd[0]):
                    out = subprocess.check_output(cmd, timeout=3)
                    return out.decode("utf-8", errors="replace")
    except Exception:
        return None
    return None


def default_config_dir() -> str:
    """Return OS-appropriate user config directory for CMDAI CODE."""
    if is_macos():
        return os.path.expanduser("~/Library/Application Support/cmdai-code")
    if is_windows():
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "cmdai-code")
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(xdg, "cmdai-code")
