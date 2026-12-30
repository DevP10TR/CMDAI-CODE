"""OAuth account manager for CMDAI CODE (`/oauth` / `/qauth`).

Supports logging into subscription / OAuth-backed AI providers without manually
copy-pasting API keys, and exposes connected accounts as first-class providers
in `/models`.

Supported flows:
- GitHub Copilot (OAuth Device Flow), only with your own GitHub OAuth app:
  set CMDAI_GITHUB_COPILOT_CLIENT_ID
- OpenRouter (OAuth PKCE)
- Google / Gemini (OAuth PKCE)
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .lazy_import import lazy_module

requests = lazy_module("requests")

from . import secret_store
from .platform_compat import default_config_dir


@dataclass
class OAuthAccount:
    id: str
    provider: str  # "github_copilot", "openrouter_oauth", "google_oauth"
    label: str
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0
    base_url: str = ""
    models: List[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    def is_expired(self) -> bool:
        return bool(self.expires_at and time.time() >= (self.expires_at - 60))

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "provider": self.provider,
            "label": self.label,
            "base_url": self.base_url,
            "models": list(self.models),
            "expired": self.is_expired(),
            "created_at": self.created_at,
        }


OAUTH_PROVIDER_SPECS: Dict[str, Dict[str, Any]] = {
    "github_copilot": {
        "name": "GitHub Copilot (OAuth)",
        "flow": "device",
        "client_id": os.environ.get("CMDAI_GITHUB_COPILOT_CLIENT_ID", "").strip(),
        "device_code_url": "https://github.com/login/device/code",
        "token_url": "https://github.com/login/oauth/access_token",
        "scope": "read:user",
        "base_url": "https://api.githubcopilot.com",
        "default_models": [
            "claude-sonnet-4",
            "gpt-4.1",
            "gemini-2.5-pro",
            "o3-mini",
        ],
    },
    "openrouter_oauth": {
        "name": "OpenRouter (OAuth)",
        "flow": "pkce",
        "auth_url": "https://openrouter.ai/auth",
        "exchange_url": "https://openrouter.ai/api/v1/auth/keys",
        "base_url": "https://openrouter.ai/api/v1",
        "default_models": [
            "deepseek/deepseek-chat-v3-0324",
            "anthropic/claude-sonnet-4",
            "google/gemini-2.5-pro",
            "openai/gpt-4.1",
        ],
    },
    "opencode_oauth": {
        "name": "OpenCode Zen (OAuth)",
        "flow": "pkce",
        "auth_url": "https://opencode.ai/auth",
        "base_url": "https://opencode.ai/zen/v1",
        "default_models": [
            "deepseek-v4.1-flash",
            "claude-sonnet-4",
            "gpt-4.1",
            "gemini-2.5-pro",
        ],
    },
    "google_oauth": {
        "name": "Google Gemini (OAuth)",
        "flow": "pkce",
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "scope": "https://www.googleapis.com/auth/generative-language",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_models": [
            "gemini-2.5-pro",
            "gemini-2.5-flash",
        ],
    },
}


def oauth_providers() -> Dict[str, Dict[str, Any]]:
    """Providers a user can sign in to. One without its client ID is left out."""
    return {pid: spec for pid, spec in OAUTH_PROVIDER_SPECS.items() if spec.get("client_id") != ""}


class OAuthManager:
    """Persists and manages OAuth-connected provider accounts."""

    def __init__(self, store_path: Optional[str] = None) -> None:
        if store_path:
            self.store_path = store_path
        else:
            self.store_path = os.path.join(default_config_dir(), "oauth_accounts.json")
        self._accounts: Dict[str, OAuthAccount] = {}
        self._load()

    def _load(self) -> None:
        if not os.path.isfile(self.store_path):
            self._accounts = {}
            return
        try:
            with open(self.store_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            accounts: Dict[str, OAuthAccount] = {}
            plain = False
            for item in raw.get("accounts", []):
                acc = OAuthAccount(**{"access_token": "", **item})
                plain = plain or bool(acc.access_token or acc.refresh_token)
                acc.access_token = acc.access_token or secret_store.load(f"oauth:{acc.id}:access")
                acc.refresh_token = acc.refresh_token or secret_store.load(f"oauth:{acc.id}:refresh")
                accounts[acc.id] = acc
            self._accounts = accounts
            if plain and secret_store.available() and os.environ.get("CMDAI_KEY_MIGRATION") != "off":
                self._save()
        except Exception:
            self._accounts = {}

    def _save(self) -> None:
        """Tokens go to the password store; a token it did not take stays in the file."""
        items = []
        for acc in self._accounts.values():
            item = asdict(acc)
            for part in ("access", "refresh"):
                token = item[f"{part}_token"]
                name = f"oauth:{acc.id}:{part}"
                if token and (secret_store.load(name) == token or secret_store.store(name, token)):
                    item[f"{part}_token"] = ""
            items.append(item)
        secret_store.write_json(self.store_path, {"accounts": items}, private=True)

    def list_accounts(self) -> List[OAuthAccount]:
        return list(self._accounts.values())

    def get_account(self, account_id: str) -> Optional[OAuthAccount]:
        return self._accounts.get(account_id)

    def add_account(
        self,
        provider: str,
        access_token: str,
        label: str = "",
        refresh_token: str = "",
        expires_at: float = 0.0,
    ) -> OAuthAccount:
        spec = OAUTH_PROVIDER_SPECS.get(provider, {})
        acc_id = f"{provider}_{secrets.token_hex(4)}"
        acc = OAuthAccount(
            id=acc_id,
            provider=provider,
            label=label or spec.get("name", provider),
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            base_url=str(spec.get("base_url", "")),
            models=list(spec.get("default_models", [])),
        )
        self._accounts[acc_id] = acc
        self._save()
        return acc

    def remove_account(self, account_id: str) -> bool:
        if account_id in self._accounts:
            del self._accounts[account_id]
            for part in ("access", "refresh"):
                secret_store.delete(f"oauth:{account_id}:{part}")
            self._save()
            return True
        return False

    def get_token_for_provider(self, provider_or_account_id: str) -> Optional[str]:
        if provider_or_account_id in self._accounts:
            return self._accounts[provider_or_account_id].access_token
        for acc in self._accounts.values():
            if acc.provider == provider_or_account_id:
                return acc.access_token
        return None

    def as_model_providers(self) -> Dict[str, Dict[str, Any]]:
        """Return connected OAuth accounts formatted as `/models` providers."""
        out: Dict[str, Dict[str, Any]] = {}
        for acc in self._accounts.values():
            out[acc.id] = {
                "id": acc.id,
                "name": f"{acc.label} [OAuth]",
                "base_url": acc.base_url,
                "provider_type": "openai_compat",
                "default_models": list(acc.models),
                "oauth_account_id": acc.id,
            }
        return out

    # --- Interactive OAuth Flows ---

    def start_github_copilot_device_flow(self) -> Tuple[Optional[Dict[str, Any]], str]:
        """Initiate GitHub Device Flow; returns (device_data, error_msg)."""
        if requests is None:
            return None, "requests package is required for OAuth login."
        spec = OAUTH_PROVIDER_SPECS["github_copilot"]
        if not spec["client_id"]:
            return None, "GitHub Copilot sign-in needs your own GitHub OAuth app. Set CMDAI_GITHUB_COPILOT_CLIENT_ID."
        try:
            resp = requests.post(
                spec["device_code_url"],
                headers={"Accept": "application/json"},
                data={"client_id": spec["client_id"], "scope": spec["scope"]},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("verification_uri"):
                try:
                    webbrowser.open(data["verification_uri"])
                except Exception:
                    pass
            return data, ""
        except Exception as exc:
            return None, f"GitHub Device Flow failed: {exc}"

    def start_openrouter_pkce_flow(self, timeout_s: int = 120) -> Tuple[Optional[OAuthAccount], str]:
        """Run OpenRouter PKCE OAuth flow via a temporary localhost callback server."""
        if requests is None:
            return None, "requests package is required for OAuth login."

        verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")

        result: Dict[str, Optional[str]] = {"code": None, "error": None}
        done = threading.Event()

        from .window_style import render_notice

        class _CallbackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if "code" in qs:
                    result["code"] = qs["code"][0]
                    page = render_notice("Signed in", "You are signed in to OpenRouter. You can close this tab and go back to CMDAI CODE.")
                else:
                    result["error"] = qs.get("error", ["missing_code"])[0]
                    page = render_notice("Not signed in", "The sign-in was cancelled or failed. Go back to CMDAI CODE and try again.", good=False)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(page.encode("utf-8"))
                done.set()

            def log_message(self, format, *args):  # noqa: A002
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
        port = server.server_address[1]
        callback_url = f"http://127.0.0.1:{port}/callback"

        t = threading.Thread(target=server.handle_request, daemon=True)
        t.start()

        spec = OAUTH_PROVIDER_SPECS["openrouter_oauth"]
        auth_url = (
            f"{spec['auth_url']}?callback_url={urllib.parse.quote(callback_url, safe='')}"
            f"&code_challenge={challenge}&code_challenge_method=S256"
        )
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass

        done.wait(timeout=timeout_s)
        server.server_close()

        if not result["code"]:
            return None, f"OpenRouter OAuth did not complete: {result['error'] or 'timeout'}"

        try:
            resp = requests.post(
                spec["exchange_url"],
                json={
                    "code": result["code"],
                    "code_verifier": verifier,
                    "code_challenge_method": "S256",
                },
                timeout=15,
            )
            resp.raise_for_status()
            key = resp.json().get("key", "")
            if not key:
                return None, "OpenRouter returned an empty API key."
            acc = self.add_account("openrouter_oauth", access_token=key, label="OpenRouter")
            return acc, ""
        except Exception as exc:
            return None, f"OpenRouter token exchange failed: {exc}"


_DEFAULT_MANAGER: Optional[OAuthManager] = None


def get_oauth_manager() -> OAuthManager:
    global _DEFAULT_MANAGER
    if _DEFAULT_MANAGER is None:
        _DEFAULT_MANAGER = OAuthManager()
    return _DEFAULT_MANAGER
