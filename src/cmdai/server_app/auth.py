"""Authentication tokens and local server state persistence."""

from __future__ import annotations

import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional


def get_server_home() -> Path:
    """Return the state directory for cmdai-server (separate from ~/.cmdai)."""
    override = os.environ.get("CMDAI_SERVER_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".cmdai-server"


def get_state_path() -> Path:
    """Return path to state.json storing pid, host, port, and token."""
    return get_server_home() / "state.json"


def generate_token() -> str:
    """Generate a random Bearer token."""
    return "cmdai_srv_" + secrets.token_hex(24)


def save_state(pid: int, host: str, port: int, token: str) -> Path:
    """Persist running server metadata to state.json."""
    home = get_server_home()
    home.mkdir(parents=True, exist_ok=True)
    path = get_state_path()
    payload: Dict[str, Any] = {
        "pid": int(pid),
        "host": str(host),
        "port": int(port),
        "token": str(token),
        "started_at": time.time(),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def load_state() -> Optional[Dict[str, Any]]:
    """Load server state from state.json if present and valid."""
    path = get_state_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("token"):
            return data
    except Exception:
        return None
    return None


def clear_state() -> None:
    """Remove state.json if it exists."""
    path = get_state_path()
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def verify_bearer_token(auth_header: Optional[str], expected_token: str) -> bool:
    """Verify an Authorization: Bearer <token> header in constant time."""
    if not auth_header or not expected_token:
        return False
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    provided = parts[1].strip()
    if not provided:
        return False
    return hmac.compare_digest(provided, expected_token)
