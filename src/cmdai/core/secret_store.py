"""Where API keys and login tokens live.

First choice is the password store of the system (Windows Credential Manager,
macOS Keychain, Secret Service). Without one, secrets stay in a file that only
the owner can read. A value counts as stored only after it was read back, so
callers may delete a plain-text copy when `store` returns True.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, Tuple

SERVICE = "CMDAI_CODE"
_OLD_SERVICE = "CMDAI"
# The settings screens ask for every provider on each repaint.
_CACHE_SECONDS = 10.0

_lock = threading.Lock()
_cache: Dict[Tuple[int, str], Tuple[float, str]] = {}


def _backend():
    import keyring

    return keyring, id(keyring.get_keyring())


def available() -> bool:
    """Whether there is a real password store behind `keyring`."""
    try:
        import keyring

        backend = keyring.get_keyring()
        return float(backend.priority) > 0 and "null" not in type(backend).__module__
    except Exception:
        return False


def load(name: str) -> str:
    """The stored secret, or "" when there is none or no store."""
    name = str(name or "").strip().lower()
    if not name:
        return ""
    try:
        keyring, ident = _backend()
        with _lock:
            hit = _cache.get((ident, name))
        if hit and time.monotonic() - hit[0] < _CACHE_SECONDS:
            return hit[1]
        value = ""
        for service in (SERVICE, _OLD_SERVICE):
            value = str(keyring.get_password(service, name) or "").strip()
            if value:
                break
        with _lock:
            _cache[(ident, name)] = (time.monotonic(), value)
        return value
    except Exception:
        return ""


def store(name: str, value: str) -> bool:
    """Save a secret and read it back. False means: keep your own copy."""
    name, value = str(name or "").strip().lower(), str(value or "").strip()
    if not name or not value or not available():
        return False
    try:
        keyring, ident = _backend()
        with _lock:
            _cache.pop((ident, name), None)
        keyring.set_password(SERVICE, name, value)
        return keyring.get_password(SERVICE, name) == value
    except Exception:
        return False


def delete(name: str) -> None:
    name = str(name or "").strip().lower()
    try:
        keyring, ident = _backend()
        with _lock:
            _cache.pop((ident, name), None)
        for service in (SERVICE, _OLD_SERVICE):
            try:
                keyring.delete_password(service, name)
            except Exception:
                pass
    except Exception:
        pass


def restrict_to_owner(path: str) -> bool:
    """Let only the current user read the file."""
    try:
        if os.name != "nt":
            os.chmod(path, 0o600)
            return True
        user = os.environ.get("USERNAME", "")
        domain = os.environ.get("USERDOMAIN", "")
        if not user:
            return False
        done = subprocess.run(
            ["icacls", path, "/inheritance:r", "/grant:r", f"{domain}\\{user}:F" if domain else f"{user}:F"],
            capture_output=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return done.returncode == 0
    except Exception:
        return False


def write_json(path: str, data: Any, private: bool = False) -> None:
    """Replace a JSON file in one step, so a crash cannot leave half of it.

    `private` closes the file to other users before anything is written to it.
    """
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cmdai-", suffix=".tmp", dir=os.path.dirname(path))
    try:
        if private:
            restrict_to_owner(tmp)
        elif os.name != "nt":
            os.chmod(tmp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump(data, f, indent=2, ensure_ascii=False)
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                # Windows refuses while another process reads the file.
                if attempt == 9:
                    raise
                time.sleep(0.03)
    except BaseException:
        if fd != -1:
            os.close(fd)
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
