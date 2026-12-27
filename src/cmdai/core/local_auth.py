"""Token, Host and Origin checks shared by the local HTTP servers.

Listening on 127.0.0.1 is not protection on its own: every web page open in the
user's browser can send requests there. So each request needs a secret token,
and requests that a foreign page started are refused before that.
"""

from __future__ import annotations

import secrets
from typing import Mapping, Optional
from urllib.parse import urlsplit

TOKEN_HEADER = "X-CMDAI-Token"
# Tokens travel to child processes in the environment: arguments are visible to
# every program that can list processes.
BRIDGE_TOKEN_ENV = "CMDAI_BRIDGE_TOKEN"
WEB_TOKEN_ENV = "CMDAI_WEB_TOKEN"
SERVER_TOKEN_ENV = "CMDAI_SERVER_TOKEN"

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def new_token() -> str:
    return secrets.token_urlsafe(32)


def tokens_match(given: str, expected: str) -> bool:
    if not expected:
        return False
    return secrets.compare_digest(str(given or "").encode("utf-8"), expected.encode("utf-8"))


def _host_name(netloc: str) -> str:
    try:
        return (urlsplit(f"//{netloc}").hostname or "").lower()
    except ValueError:
        return ""


def is_loopback(host: str) -> bool:
    return _host_name(host if host != "::1" else "[::1]") in _LOOPBACK


def token_from_headers(headers: Mapping[str, str]) -> str:
    token = headers.get(TOKEN_HEADER) or ""
    if token:
        return token.strip()
    auth = headers.get("Authorization") or ""
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


def foreign_request_reason(headers: Mapping[str, str], local_only: bool = True) -> Optional[str]:
    """Why a request must be refused no matter what token it has, or None.

    A `Host` that is not this computer means DNS rebinding: a foreign site whose
    name was pointed at 127.0.0.1. `Origin` names the page that sent the request.
    """
    host = headers.get("Host") or ""
    if local_only and not is_loopback(host):
        return "Host not allowed"
    origin = headers.get("Origin") or ""
    if origin:
        try:
            same = urlsplit(origin).netloc.lower() == host.lower()
        except ValueError:
            same = False
        if not same:
            return "Origin not allowed"
    return None
