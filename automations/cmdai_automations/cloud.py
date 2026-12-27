"""Run automations on GitHub, so they work while this computer is off.

One private repository holds everything and is used for nothing else:

    main                       workflows, settings and the agent's own code
    project/<automation id>    latest copy of that automation's project

The project's own Git is only read. Results come back as workflow artifacts, so
nothing on GitHub ever needs permission to write to the repository.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import tarfile
import tempfile
import time
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import automations as au
from .sealed import seal

API_URL = "https://api.github.com"
GIT_URL = "https://github.com"
# The app registered on GitHub for CMDAI CODE. The id is public by design. With it
# people sign in by typing a short code. With the address of the server from
# ``login-server/`` as well, one click is enough. An access token always works.
_OWN_CLIENT_ID = ""
_OWN_LOGIN_SERVER = ""
CLIENT_ID = os.environ.get("CMDAI_GITHUB_CLIENT_ID", "").strip() or _OWN_CLIENT_ID
LOGIN_SERVER = os.environ.get("CMDAI_GITHUB_LOGIN_SERVER", "").strip() or _OWN_LOGIN_SERVER
SCOPES = "repo workflow"

_REPO_NAME = "cmdai-code-cloud"
# The description tells our repository from one of the user's own.
_REPO_MARK = "Automations of CMDAI CODE. They run here, also when the computer is off."
NEW_TOKEN_URL = "https://github.com/settings/tokens/new?scopes=repo,workflow&description=CMDAI%20CODE%20automations"
_KEYRING = ("CMDAI_CODE", "github_automations")
_LOCAL_PROVIDERS = {"local_gguf", "localllmapi", "ollama", "lmstudio", "vllm", "orchestrator"}
_QUIET_SECONDS = 120.0
_MAX_RESULT_BYTES = 500 * 1024 * 1024
_SECRET_FILES = re.compile(
    r"(^|/)(id_(rsa|dsa|ecdsa|ed25519)[^/]*|[^/]+\.(pem|key|pfx|p12|jks|keystore|kdbx)|\.npmrc|\.pypirc|\.netrc|"
    r"\.git-credentials|credentials(\.json)?|service[-_]account[^/]*\.json|secrets?\.(json|ya?ml|toml))$", re.I)


class CloudError(ValueError):
    """Something the user can act on, in words they can read."""


# ------------------------------------------------------------------- state


def _state_path() -> Path:
    return au.root_dir() / "cloud.json"


def load_state() -> Dict[str, Any]:
    """``accounts`` holds what is known about every GitHub account, by its name."""
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if data.get("repo"):  # From the time when there was only one account.
        login = str(data["repo"]).split("/")[0]
        known = {key: data[key] for key in ("repo", "sent", "keys", "salt", "error") if key in data}
        agreed = {i: {"account": login, "workdir": folder} for i, folder in (data.get("approved") or {}).items()}
        return {"accounts": {login: known}, "approved": agreed}
    return data


def _save_state(state: Dict[str, Any]) -> None:
    au._write_json(_state_path(), state)


def accounts() -> Dict[str, Dict[str, Any]]:
    """The connected GitHub accounts, in the order they were connected."""
    return load_state().get("accounts") or {}


def account_of(automation: au.Automation, known: Optional[Dict[str, Any]] = None) -> str:
    """The account an automation runs on. Older ones do not name it."""
    return automation.account or next(iter(accounts() if known is None else known), "")


def sent_ids(state: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Automations that GitHub has now, with the account each one is on."""
    known = accounts() if state is None else state.get("accounts") or {}
    return {i: login for login, account in known.items() for i in account.get("sent") or {}}


def last_error(login: str) -> str:
    return str(accounts().get(login, {}).get("error") or "")


# ------------------------------------------------------------------- login


def start_browser_login() -> Dict[str, Any]:
    """Ask GitHub for a one-time code to type in the browser."""
    import requests

    if not CLIENT_ID:
        raise CloudError("Browser login is not set up in this version of CMDAI CODE.")
    try:
        data = requests.post(f"{GIT_URL}/login/device/code", headers={"Accept": "application/json"},
                             data={"client_id": CLIENT_ID, "scope": SCOPES}, timeout=20).json()
    except (requests.RequestException, ValueError) as exc:
        raise CloudError(f"GitHub did not answer: {exc}") from exc
    if not data.get("device_code"):
        raise CloudError(str(data.get("error_description") or "GitHub refused the login."))
    return data


def wait_for_browser_login(data: Dict[str, Any], cancelled: Callable[[], bool] = lambda: False) -> Dict[str, Any]:
    import requests

    wait = max(1, int(data.get("interval") or 5))
    deadline = time.monotonic() + int(data.get("expires_in") or 900)
    while time.monotonic() < deadline and not cancelled():
        time.sleep(wait)
        try:
            answer = requests.post(
                f"{GIT_URL}/login/oauth/access_token", headers={"Accept": "application/json"}, timeout=20,
                data={"client_id": CLIENT_ID, "device_code": data["device_code"],
                      "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}).json()
        except (requests.RequestException, ValueError):
            continue
        if answer.get("access_token"):
            return answer
        if answer.get("error") == "slow_down":
            wait += 5
        elif answer.get("error") != "authorization_pending":
            raise CloudError(str(answer.get("error_description") or "GitHub refused the login."))
    raise CloudError("The login was not finished in time.")


_DONE_PAGE = """<!doctype html><meta charset="utf-8"><title>CMDAI CODE</title>
<body style="font:16px system-ui;background:#111114;color:#eee;display:grid;place-items:center;height:100vh;margin:0">
<p>%s You can close this page and go back to CMDAI CODE.</p>"""


class ClickLogin:
    """Sign in with one click: GitHub sends the browser back to this computer.

    ``url`` is the page to open. The answer is only taken with the ``state`` made
    here, and the code in it is worth nothing without ``_verifier``.
    """

    def __init__(self) -> None:
        if not (CLIENT_ID and LOGIN_SERVER):
            raise CloudError("This way to sign in is not set up in this version of CMDAI CODE.")
        self._state, self._verifier, self._answer = secrets.token_urlsafe(32), secrets.token_urlsafe(48), {}
        login = self

        class Page(BaseHTTPRequestHandler):
            timeout = 5

            def do_GET(self) -> None:
                address = urlsplit(self.path)
                asked = dict(parse_qsl(address.query))
                if address.path != "/callback" or not secrets.compare_digest(asked.get("state", "").encode(), login._state.encode()):
                    self.send_error(404)
                    return
                login._answer = asked
                body = (_DONE_PAGE % ("Signed in." if asked.get("code") else "Nothing was connected.")).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_: Any) -> None:
                pass  # The address holds the code.

        self._server = HTTPServer(("127.0.0.1", 0), Page)
        self._server.timeout = 0.5
        self._back = f"http://127.0.0.1:{self._server.server_port}/callback"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self._verifier.encode()).digest()).decode().rstrip("=")
        self.url = f"{GIT_URL}/login/oauth/authorize?" + urlencode({
            "client_id": CLIENT_ID, "redirect_uri": self._back, "scope": SCOPES, "state": self._state,
            "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"})

    def wait(self, cancelled: Callable[[], bool] = lambda: False) -> Dict[str, Any]:
        deadline = time.monotonic() + 600
        try:
            while not self._answer and time.monotonic() < deadline and not cancelled():
                self._server.handle_request()
        finally:
            self._server.server_close()
        if not self._answer:
            raise CloudError("The login was not finished in time.")
        if not self._answer.get("code"):
            raise CloudError("You did not allow it on GitHub, so nothing was connected.")
        return {**_ask_login_server({"code": self._answer["code"], "code_verifier": self._verifier, "redirect_uri": self._back}),
                "by_server": True}


def _ask_login_server(data: Dict[str, str]) -> Dict[str, Any]:
    import requests

    try:
        answer = requests.post(LOGIN_SERVER, json=data, timeout=30).json()
    except (requests.RequestException, ValueError) as exc:
        raise CloudError("The login server of CMDAI CODE did not answer. Sign in with a code instead.") from exc
    if not isinstance(answer, dict) or not answer.get("access_token"):
        detail = answer.get("error_description") if isinstance(answer, dict) else ""
        raise CloudError(str(detail or "GitHub refused the login."))
    return answer


def _login_text(answer: Dict[str, Any]) -> str:
    """A login as it is stored: only the token, or with what renews it when it expires."""
    if not answer.get("refresh_token"):
        return str(answer["access_token"])
    return json.dumps({"token": answer["access_token"], "refresh": answer["refresh_token"],
                       "until": int(time.time() + int(answer.get("expires_in") or 28800)), "by_server": bool(answer.get("by_server"))})


def _renewed(login: str) -> str:
    """The token of this account. One that is about to expire is replaced first."""
    import keyring

    def stored() -> Dict[str, Any]:
        text = keyring.get_password(*_login_store(login)) or keyring.get_password(*_KEYRING) or ""
        return json.loads(text) if text.startswith("{") else {"token": text}

    known = stored()
    if known.get("until", time.time() + 9999) - time.time() > 600:
        return str(known["token"])
    with au._lock(".login", wait=60.0, stale=120.0):
        known = stored()  # Another window may have renewed it: the old one works only once.
        if known["until"] - time.time() > 600:
            return str(known["token"])
        if known["by_server"]:
            answer = _ask_login_server({"refresh_token": known["refresh"]})
        else:
            import requests
            try:
                answer = requests.post(f"{GIT_URL}/login/oauth/access_token", headers={"Accept": "application/json"}, timeout=20, data={
                    "client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": known["refresh"]}).json()
            except (requests.RequestException, ValueError) as exc:
                raise CloudError(f"No connection to GitHub: {type(exc).__name__}") from exc
        if not answer.get("access_token"):
            raise CloudError("GitHub login has expired. Connect GitHub again in /automations.")
        keyring.set_password(*_login_store(login), _login_text({**answer, "by_server": known["by_server"]}))
        return str(answer["access_token"])


class GitHub:
    """The few GitHub calls this needs."""

    def __init__(self, token: str) -> None:
        if not token:
            raise CloudError("GitHub login has expired. Connect GitHub again in /automations.")
        self.token = token

    def call(self, method: str, path: str, ok: Tuple[int, ...] = (), **kwargs: Any) -> Any:
        import requests

        try:
            reply = requests.request(
                method, path if path.startswith("http") else API_URL + path, timeout=60,
                headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "cmdai-code"}, **kwargs)
        except requests.RequestException as exc:
            raise CloudError(f"No connection to GitHub: {type(exc).__name__}") from exc
        if reply.status_code < 300 or reply.status_code in ok:
            return reply
        if reply.status_code == 401:
            raise CloudError("GitHub login has expired. Connect GitHub again in /automations.")
        try:
            detail = str(reply.json().get("message") or "")
        except ValueError:
            detail = ""
        raise CloudError(f"GitHub answered {reply.status_code}: {detail or path}"[:300])


def _login_store(login: str) -> Tuple[str, str]:
    return _KEYRING[0], f"{_KEYRING[1]}:{login}"


def _client(login: str) -> Tuple[GitHub, str]:
    """GitHub with the login of this account, and the account's repository."""
    account = accounts().get(login)
    if not account:
        raise CloudError("GitHub is not connected.")
    try:
        token = _renewed(login)
    except CloudError:
        raise
    except Exception as exc:
        raise CloudError(f"The system password store is not available: {exc}") from exc
    return GitHub(token), str(account["repo"])


def connect(answer: Union[str, Dict[str, Any]]) -> str:
    """Check the login of the user's own account, find or create the private repository, remember both."""
    answer = {"access_token": answer} if isinstance(answer, str) else answer
    github = GitHub(str(answer["access_token"]))
    who = github.call("GET", "/user")
    scopes = who.headers.get("X-OAuth-Scopes")
    if scopes:
        missing = {"repo", "workflow"} - {s.strip() for s in scopes.split(",")}
        if missing:
            raise CloudError(f"This login lacks the permission: {', '.join(sorted(missing))}.")
    login = str(who.json()["login"])

    repo = ""
    for number in range(1, 6):
        name = _REPO_NAME if number == 1 else f"{_REPO_NAME}-{number}"
        found = github.call("GET", f"/repos/{login}/{name}", ok=(404,))
        if found.status_code == 404:
            github.call("POST", "/user/repos", json={
                "name": name, "private": True, "auto_init": True, "has_issues": False, "has_wiki": False,
                "description": _REPO_MARK})
            repo = f"{login}/{name}"
            break
        data = found.json()
        if data.get("private") and data.get("description") == _REPO_MARK:
            repo = str(data["full_name"])
            break
    if not repo:
        raise CloudError(f"Repositories named {_REPO_NAME} already exist and are used for something else.")

    try:
        import keyring
        keyring.set_password(*_login_store(login), _login_text(answer))
    except Exception as exc:
        raise CloudError(f"The login could not be stored safely: {exc}") from exc
    with au._lock(".cloud", wait=30.0, stale=2400.0):
        state = load_state()
        known = state.setdefault("accounts", {})
        if known.get(login, {}).get("repo") != repo:
            known[login] = {"sent": {}, "keys": {}}
        known[login].update(repo=repo, error="")
        _save_state(state)
    return repo


def using(login: str) -> List[au.Automation]:
    """Automations that run on this account."""
    sent = sent_ids()
    return [a for a in au.list_automations() if a.where == "github" and account_of(a) == login or sent.get(a.id) == login]


def disconnect(login: str, move: bool = False, force: bool = False) -> None:
    """Sign out of an account. ``move`` first brings its automations back to this computer.

    ``force`` also signs out when GitHub cannot be told, for example because the
    login was withdrawn there. The automations then keep running on GitHub.
    """
    if using(login) and not move:
        raise CloudError("Some automations still run on this account. Move or delete them first.")
    for automation in using(login):
        if automation.where == "github":
            au.update_automation(automation.id, where="local")
    if login in sent_ids().values() and not force:
        sync("all")
        if login in sent_ids().values():
            raise CloudError(last_error(login) or "GitHub still has some automations. Check the internet connection and try again.")
    with au._lock(".cloud", wait=30.0, stale=2400.0):
        state = load_state()
        state.get("accounts", {}).pop(login, None)
        state["approved"] = {i: a for i, a in (state.get("approved") or {}).items() if a["account"] != login}
        _save_state(state) if state.get("accounts") else _state_path().unlink(missing_ok=True)
    for name in (_login_store(login), *(() if accounts() else (_KEYRING,))):
        try:
            import keyring
            keyring.delete_password(*name)
        except Exception:
            pass  # It is not there.


# ---------------------------------------------------------------- schedule


def cron_for(schedule: str) -> str:
    """The schedule as GitHub cron, or an explanation why it cannot be one."""
    _, cron, seconds = au._schedule_parts(schedule)
    if seconds:
        minutes, rest = divmod(int(seconds), 60)
        if rest == 0 and minutes < 60 and 60 % minutes == 0:
            cron = f"*/{minutes} * * * *"
        elif rest == 0 and minutes % 60 == 0 and 24 % (minutes // 60) == 0:
            cron = f"0 */{minutes // 60} * * *" if minutes < 1440 else "0 0 * * *"
        else:
            raise CloudError("GitHub cannot repeat at this interval. Use e.g. every 15m, 30m, 1h, 2h, 6h or 12h.")
    if cron:
        from cmdai.core.scheduler import _parse_cron_field
        marks = sorted(_parse_cron_field(cron.split()[0], 0, 59))
        gaps = [b - a for a, b in zip(marks, marks[1:] + [marks[0] + 60])]
        if min(gaps) < 5:
            raise CloudError("GitHub starts automations at most every 5 minutes.")
    return cron


def local_timezone() -> str:
    """This computer's IANA time zone, e.g. Europe/Warsaw."""
    name = ""
    if os.name == "nt":
        try:
            import ctypes
            buffer, status = ctypes.create_unicode_buffer(128), ctypes.c_int(0)
            ctypes.CDLL("icu.dll").ucal_getDefaultTimeZone(buffer, 128, ctypes.byref(status))
            name = buffer.value if status.value <= 0 else ""
        except (OSError, AttributeError):
            name = ""
    else:
        name = os.environ.get("TZ", "").lstrip(":") or os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
    if re.fullmatch(r"[A-Za-z_]+(/[A-Za-z0-9_+\-]+)+|UTC", name):
        return name
    # Right until the clocks change, and the next sync corrects it then.
    offset = datetime.now().astimezone().utcoffset()
    hours = round(offset.total_seconds() / 3600) if offset else 0
    return f"Etc/GMT{'-' if hours > 0 else '+'}{abs(hours)}" if hours else "UTC"


# ---------------------------------------------------------------- workflow

_WORKFLOW = r'''# Written by CMDAI CODE. Changes made here are overwritten.
name: @NAME@
run-name: ${{ inputs.resume || github.run_id }}

on:
  workflow_dispatch:
    inputs:
      resume:
        description: Run to continue
        default: ""
      previous:
        description: Session it was paused in
        default: ""
@SCHEDULE@
permissions: {}

concurrency:
  group: ${{ github.workflow_ref }}
  cancel-in-progress: false

jobs:
  run:
    runs-on: ubuntu-latest
    timeout-minutes: 355
    permissions:
      contents: read
      actions: read
    outputs:
      paused: ${{ steps.agent.outputs.paused }}
    env:
      AUTOMATION: @ID@
      RESUME: ${{ inputs.resume }}
      PREVIOUS: ${{ inputs.previous }}
    steps:
      - name: Get the project
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          @GUARD@login=$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)
          get() {
            git init -q "$2"
            echo '* -text -filter -ident -working-tree-encoding' > "$2/.git/info/attributes"
            git -C "$2" -c "http.extraheader=AUTHORIZATION: basic $login" \
              fetch -q --depth 1 "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY" "$1"
            git -C "$2" checkout -q FETCH_HEAD
          }
          get main "$RUNNER_TEMP/box"
          get "project/$AUTOMATION" "$RUNNER_TEMP/project"
          python3 -m venv "$RUNNER_TEMP/venv"
          "$RUNNER_TEMP/venv/bin/pip" install -q psutil rich requests
          PYTHONPATH="$RUNNER_TEMP/box/runner" "$RUNNER_TEMP/venv/bin/python" -m cmdai_automations.cloud_runner prepare
      - name: Run the agent
        id: agent
        env:
          CMDAI_CLOUD_KEY: ${{ secrets.@SECRET@ }}
        run: PYTHONPATH="$RUNNER_TEMP/box/runner" "$RUNNER_TEMP/venv/bin/python" -m cmdai_automations.cloud_runner run
      - name: Keep the result
        uses: actions/upload-artifact@v7
        with:
          name: ${{ steps.agent.outputs.paused == 'true' && 'state' || 'result' }}
          path: ${{ runner.temp }}/out/run.tgz
          if-no-files-found: error

  continue:
    needs: run
    if: needs.run.outputs.paused == 'true'
    runs-on: ubuntu-latest
    timeout-minutes: 5
    permissions:
      actions: write
    steps:
      - env:
          GH_TOKEN: ${{ github.token }}
          RESUME: ${{ inputs.resume || github.run_id }}
        run: >
          gh workflow run @ID@.yml -R "$GITHUB_REPOSITORY"
          -f resume="$RESUME" -f previous="$GITHUB_RUN_ID"
'''


def _secret_name(provider: str) -> str:
    return "CMDAI_KEY_" + re.sub(r"[^A-Z0-9]", "_", provider.upper())


def workflow_text(automation: au.Automation, provider: str) -> str:
    cron = cron_for(automation.schedule) if automation.enabled else ""
    guard = ""
    if automation.schedule.startswith("once "):
        # GitHub may start hours late, so the date stays in for one more day.
        start = au.next_run(automation.schedule, time.time() - 86400)
        cron = cron if start else ""
        # Cron has no year: without this it would start again a year later.
        guard = (f'[ "$GITHUB_EVENT_NAME" != schedule ] || [ "$(date +%s)" -lt {int(start) + 30 * 86400} ] '
                 "|| { echo 'This automation runs only once.'; exit 1; }\n          ")
    schedule = f'  schedule:\n    - cron: "{cron}"\n      timezone: "{local_timezone()}"\n' if cron else ""
    # GitHub would evaluate an expression written into the name.
    name = json.dumps(automation.name.replace("${{", "$ {{"), ensure_ascii=False)
    return (_WORKFLOW.replace("@SCHEDULE@", schedule).replace("@GUARD@", guard).replace("@ID@", automation.id)
            .replace("@SECRET@", _secret_name(provider)).replace("@NAME@", name))


# ------------------------------------------------------------------ sending


def _model_of(automation: au.Automation) -> Tuple[str, str, str, str]:
    """Provider, model, key and custom address; refuses what only works at home."""
    from cmdai.core.settings import get_settings

    settings = get_settings()
    provider = automation.provider or str(settings.config.get("default_provider") or "")
    model = automation.model or str(settings.config.get("default_model") or "")
    if provider in _LOCAL_PROVIDERS or not model:
        raise CloudError("This model runs on your computer. Pick an online model for GitHub.")
    key = settings.get_api_key(provider)
    if not key:
        raise CloudError(f"There is no API key for {provider}. Add it in /models first.")
    custom = settings.get_custom_providers().get(provider) or {}
    address = settings.get_provider_base_url(provider, str(custom.get("base_url") or ""))
    if re.match(r"https?://(localhost|127\.|0\.0\.0\.0|\[?::1|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", address):
        raise CloudError("This model's address is only reachable from your network. Pick an online model.")
    return provider, model, key, address


def files_to_send(automation: au.Automation, project: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """Files that go to GitHub, and files left out because of what they may hold."""
    folder = project or Path(automation.workdir)
    if not folder.is_dir():
        raise CloudError(f"Folder not found: {folder}")
    send, skipped = [], []
    for rel in au._project_files(folder):
        path = folder / rel
        if path.is_symlink() or not path.is_file():
            continue
        # GitHub refuses files of 100 MB and more.
        blocked = _SECRET_FILES.search(rel) or "\n" in rel or path.stat().st_size >= au._MAX_FILE_BYTES
        (skipped if blocked else send).append(rel)
    return send, skipped


def preview(automation_id: str, login: str = "") -> Dict[str, Any]:
    """What would go to GitHub, for the user to agree to. Sends nothing."""
    automation = au.get_automation(automation_id)
    if automation is None:
        raise CloudError("That automation no longer exists.")
    login = login or account_of(automation)
    if login not in accounts():
        raise CloudError("GitHub is not connected.")
    cron_for(automation.schedule)
    provider = _model_of(automation)[0]
    send, skipped = files_to_send(automation)
    folder = Path(automation.workdir)
    return {"files": send, "skipped": skipped, "provider": provider, "repo": accounts()[login]["repo"], "account": login,
            "workdir": automation.workdir, "bytes": sum((folder / rel).stat().st_size for rel in send)}


def move_to_github(automation_id: str, workdir: str, login: str = "") -> None:
    """The user agreed to send this folder to this account. Any other needs a new yes."""
    login = login or next(iter(accounts()), "")
    with au._lock(".cloud", wait=600.0, stale=2400.0):
        state = load_state()
        if login not in state.get("accounts", {}):
            raise CloudError("GitHub is not connected.")
        state.setdefault("approved", {})[automation_id] = {"account": login, "workdir": workdir}
        _save_state(state)
    au.update_automation(automation_id, where="github", account=login)
    sync(automation_id)


def _signature(automation: au.Automation) -> str:
    """Changes whenever the files to send change, without reading them."""
    project = Path(automation.workdir)
    if automation.files == "commit":
        return au._git(["rev-parse", "HEAD"], project).decode().strip()
    digest = hashlib.sha256()
    for rel in files_to_send(automation)[0]:
        try:
            info = (project / rel).stat()
        except OSError:
            continue
        digest.update(f"{rel}\0{info.st_size}\0{info.st_mtime_ns}\n".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


class _Store:
    """A bare repository used to build commits without touching any project."""

    def __init__(self, repo: str, token: str) -> None:
        self.path = au.root_dir() / "cloud.git"
        self.url = f"{GIT_URL}/{repo}"
        login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        # Passed in the environment: a command line is visible to other programs.
        self.env = {**os.environ, "GIT_CONFIG_COUNT": "3",
                    "GIT_CONFIG_KEY_0": f"http.{GIT_URL}/.extraheader",
                    "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {login}",
                    "GIT_CONFIG_KEY_1": "credential.helper", "GIT_CONFIG_VALUE_1": "",
                    "GIT_CONFIG_KEY_2": "core.hooksPath", "GIT_CONFIG_VALUE_2": os.devnull,
                    "GIT_TERMINAL_PROMPT": "0", "GIT_DIR": str(self.path),
                    "GIT_AUTHOR_NAME": "CMDAI CODE", "GIT_AUTHOR_EMAIL": "cmdai@local",
                    "GIT_COMMITTER_NAME": "CMDAI CODE", "GIT_COMMITTER_EMAIL": "cmdai@local"}
        if not (self.path / "HEAD").exists():
            self.path.mkdir(parents=True, exist_ok=True)
            self.git("init", "-q", "--bare")

    def git(self, *args: str, data: bytes = b"", cwd: Optional[Path] = None, index: str = "") -> bytes:
        env = {**self.env, "GIT_INDEX_FILE": index} if index else self.env
        try:
            proc = subprocess.run(["git", *args], input=data, cwd=str(cwd or self.path), env=env, capture_output=True,
                                  timeout=1800, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise CloudError("Sending the files to GitHub took too long.") from None
        if proc.returncode != 0:
            raise CloudError(f"Git: {proc.stderr.decode('utf-8', 'replace').strip()[-300:] or args[0]}")
        return proc.stdout

    def blobs(self, folder: Path, names: List[str]) -> List[str]:
        """Store files byte for byte and return their ids."""
        listed = "\n".join(names).encode("utf-8", "surrogateescape")
        out = self.git("hash-object", "-w", "--no-filters", "--stdin-paths", data=listed + b"\n", cwd=folder) \
            if names else b""
        return out.decode().split()

    def text(self, content: str) -> str:
        return self.git("hash-object", "-w", "--stdin", data=content.encode("utf-8")).decode().strip()

    def tree(self, entries: Dict[str, Tuple[str, str]]) -> str:
        listing = "".join(f"{mode} {sha}\t{name}\0" for name, (mode, sha) in entries.items())
        with tempfile.TemporaryDirectory() as tmp:
            index = str(Path(tmp) / "index")
            self.git("update-index", "-z", "--index-info", data=listing.encode("utf-8", "surrogateescape"), index=index)
            return self.git("write-tree", index=index).decode().strip()

    def commit(self, tree: str, message: str, parent: str = "") -> str:
        return self.git("commit-tree", tree, "-m", message, *(["-p", parent] if parent else [])).decode().strip()


def _snapshot(store: _Store, automation: au.Automation) -> str:
    """Tree id of the project as it goes to GitHub."""
    project = Path(automation.workdir)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        source = project
        if automation.files == "commit":
            source = Path(tmp)
            au._extract_commit(project, source)
        names = files_to_send(automation, source)[0]
        # Windows has no executable bit, but scripts need theirs on Linux.
        listed = au._git(["ls-files", "-s", "-z"], project, check=False).decode("utf-8", "surrogateescape")
        runnable = {row.partition("\t")[2] for row in listed.split("\0") if row.startswith("100755")}
        shas = store.blobs(source, names)
        if len(shas) != len(names):
            raise CloudError("The project changed while it was being sent. It will be sent again.")
        return store.tree({n: ("100755" if n in runnable else "100644", s) for n, s in zip(names, shas)})


def _runner_files() -> List[Tuple[Path, List[str]]]:
    """The agent's own code and this part, without their windows: folders and the files in them."""
    import cmdai

    skip = {"tui", "editor", "desktop_bridge", "acp", "__pycache__", "window.py", "style.py", "review.py", "background.py",
            "webpage.py", "choices.py"}
    found = []
    for package in (Path(cmdai.__file__).resolve().parent, Path(__file__).resolve().parent):
        names = [p.relative_to(package.parent) for p in sorted(package.rglob("*.py"))]
        found.append((package.parent, [n.as_posix() for n in names if not skip.intersection(n.parts)]))
    return found


_runner_mark = ""


def _runner_signature() -> str:
    global _runner_mark
    if not _runner_mark:
        digest = hashlib.sha256()
        for source, names in _runner_files():
            for name in names:
                digest.update(name.encode() + (source / name).read_bytes().replace(b"\r\n", b"\n"))
        _runner_mark = digest.hexdigest()
    return _runner_mark


def _settled(automation_id: str) -> List[str]:
    """GitHub runs the user has decided about; later runs must not build on them."""
    return [r.id[3:] for r in au.list_runs(automation_id)
            if r.id.startswith("gh-") and r.apply_state in ("applied", "rejected", "undone", "superseded")][:30]


def _settings_for(automation: au.Automation, settled: List[str]) -> Tuple[Dict[str, Any], str]:
    provider, model, key, address = _model_of(automation)
    return {
        "id": automation.id, "name": automation.name, "prompt": automation.prompt, "access": automation.access,
        "apply": automation.apply, "check": automation.check,
        "max_minutes": automation.max_minutes, "provider": provider, "model": model, "address": address,
        "settled": settled, "schedule": automation.schedule, "enabled": automation.enabled,
    }, key


def _put_key(github: GitHub, repo: str, state: Dict[str, Any], provider: str, key: str) -> None:
    name = _secret_name(provider)
    # Only a salted fingerprint is kept, to notice when the key was replaced.
    salt = state.setdefault("salt", os.urandom(16).hex())
    mark = hashlib.pbkdf2_hmac("sha256", key.encode(), salt.encode(), 100_000).hex()
    if state.setdefault("keys", {}).get(name) == mark:
        return
    target = github.call("GET", f"/repos/{repo}/actions/secrets/public-key").json()
    public_key = base64.b64decode(target["key"])
    try:
        from nacl.public import PublicKey, SealedBox
        box = SealedBox(PublicKey(public_key)).encrypt(key.encode())
    except ImportError:
        box = seal(public_key, key.encode())
    github.call("PUT", f"/repos/{repo}/actions/secrets/{name}", json={
        "encrypted_value": base64.b64encode(box).decode(), "key_id": target["key_id"]})
    state["keys"][name] = mark


# When each project was last seen changing, so half-finished edits are not sent.
_moving: Dict[str, Tuple[str, float]] = {}


def _files_due(automation: au.Automation, sent: Dict[str, Any], now: bool) -> str:
    """The signature to send, or "" when nothing new should go yet."""
    signature = _signature(automation)
    if signature == sent.get("files"):
        return ""
    if now or not sent:
        return signature
    if automation.sync == "manual":
        return ""
    last, since = _moving.get(automation.id, ("", 0.0))
    if last != signature:
        _moving[automation.id] = (signature, time.monotonic())
        return ""
    return signature if time.monotonic() - since >= _QUIET_SECONDS else ""


def _described(automation: au.Automation, settled: List[str]) -> Tuple[Dict[str, Any], str, str, str]:
    """Settings, workflow, key, and a mark that changes with anything GitHub has to know."""
    settings, key = _settings_for(automation, settled)
    workflow = workflow_text(automation, settings["provider"])
    mark = hashlib.sha256(json.dumps([settings, workflow, _runner_signature()]).encode()).hexdigest()
    return settings, workflow, key, mark


def sync(now: str = "") -> bool:
    """Make GitHub match this computer. ``now`` skips the quiet time: an id or "all".

    Returns whether anything was sent. Problems with one automation are
    remembered for its settings screen and do not hold up the others.
    """
    if not accounts():
        return False
    with au._lock(".cloud", wait=600.0 if now else 0.0, stale=2400.0):
        state = load_state()
        before = json.dumps(state)
        known = state.get("accounts") or {}
        home = {a.id: account_of(a, known) for a in au.list_automations() if a.where == "github"}
        # Accounts that lose an automation come first, so it is never on two of them.
        order = sorted(known, key=lambda login: all(home.get(i) == login for i in known[login].get("sent") or {}))
        problems: Dict[str, List[str]] = {}
        sent = [_sync_account(state, login, home, now, problems.setdefault(login, [])) for login in order]
        for login, texts in problems.items():
            known[login]["error"] = "\n".join(texts)
        if json.dumps(state) != before:
            _save_state(state)
        first = [text for login in ([home[now]] if now in home else order) for text in problems.get(login, [])]
        if first and now:
            raise CloudError(first[0])
        return any(sent)


def _sync_account(state: Dict[str, Any], login: str, home: Dict[str, str], now: str, problems: List[str]) -> bool:
    account = state["accounts"][login]
    repo, sent = str(account["repo"]), account.setdefault("sent", {})
    elsewhere = {i for i, on in sent_ids(state).items() if on != login}
    changed: Dict[str, Dict[str, Any]] = {}
    github: Optional[GitHub] = None
    store: Optional[_Store] = None

    def online() -> Tuple[GitHub, _Store]:
        nonlocal github, store
        if github is None or store is None:
            github = _client(login)[0]
            if not github.call("GET", f"/repos/{repo}").json().get("private"):
                raise CloudError(f"{repo} is no longer private, so nothing is sent there.")
            store = _Store(repo, github.token)
        return github, store

    for automation in au.list_automations():
        if home.get(automation.id) != login:
            continue
        before = dict(sent.get(automation.id) or {})
        try:
            if automation.id in elsewhere:
                raise CloudError("it could not leave the other GitHub account yet. It is tried again.")
            if (state.get("approved") or {}).get(automation.id) != {"account": login, "workdir": automation.workdir}:
                raise CloudError("the folder changed. Choose GitHub under Where it runs again to agree to its files.")
            files = _files_due(automation, before, now in ("all", automation.id))
            # A decision only counts together with the files it changed.
            settled = _settled(automation.id) if files or not before else list(before.get("settled") or [])
            if not files and automation.sync == "auto" and _signature(automation) == before.get("files"):
                settled = _settled(automation.id)
            settings, workflow, key, mark = _described(automation, settled)
            salt = str(account.get("salt") or "")
            key_mark = hashlib.pbkdf2_hmac("sha256", key.encode(), salt.encode(), 100_000).hex()
            key_known = (account.get("keys") or {}).get(_secret_name(settings["provider"])) == key_mark
            if not files and mark == before.get("mark") and key_known:
                continue
            hub, git = online()
            _put_key(hub, repo, account, settings["provider"], key)
            entry = {**before, "mark": mark, "settled": settled}
            if files:
                tree = _snapshot(git, automation)
                if tree != before.get("tree"):
                    commit = git.commit(tree, "Project files")
                    git.git("push", "-q", "--force", git.url, f"{commit}:refs/heads/project/{automation.id}")
                    git.git("update-ref", f"refs/sent/{automation.id}", commit)
                entry.update(tree=tree, files=files, sent_at=time.time())
            changed[automation.id] = {"entry": entry, "settings": settings, "workflow": workflow}
        except (CloudError, RuntimeError, OSError, ValueError) as exc:
            problems.append(f"{automation.name}: {exc}")
    gone = [i for i in sent if home.get(i) != login]
    try:
        if changed or gone:
            hub, git = online()
            _publish(git, changed, gone)
            for automation_id in gone:
                _end_runs(hub, repo, automation_id)
                if (state.get("approved") or {}).get(automation_id, {}).get("account") == login:
                    state["approved"].pop(automation_id)
                hub.call("DELETE", f"/repos/{repo}/git/refs/heads/project/{automation_id}", ok=(404, 422))
                sent.pop(automation_id)
            sent.update({i: c["entry"] for i, c in changed.items()})
    except (CloudError, RuntimeError, OSError) as exc:
        problems.append(str(exc))
    return bool(changed or gone)


_looked: Dict[str, Tuple[float, str]] = {}


def readiness(automation: au.Automation) -> str:
    """Whether the computer may be turned off, for an automation on GitHub."""
    login = account_of(automation)
    if login not in accounts():
        return "Its GitHub account is signed out. Choose another place in Edit."
    if last_error(login):
        return ""  # The problem itself is shown.
    entry = (accounts()[login].get("sent") or {}).get(automation.id)
    if not entry:
        return "Sending it to GitHub. Keep the computer on."
    at, text = _looked.get(automation.id, (0.0, ""))
    if text and time.monotonic() - at < 10:
        return text
    try:
        if _described(automation, list(entry.get("settled") or []))[3] != entry.get("mark"):
            text = "GitHub does not have your last change yet. Keep the computer on."
        elif _signature(automation) != entry.get("files"):
            text = "The project has newer files. They are sent when you stop changing them for 2 minutes." \
                if automation.sync == "auto" else "The project has newer files. They are sent when you press Run now."
        else:
            text = "Ready. You can turn off this computer."
    except (CloudError, RuntimeError, OSError, ValueError) as exc:
        text = str(exc)
    _looked[automation.id] = (time.monotonic(), text)
    return text


def _end_runs(github: GitHub, repo: str, automation_id: str) -> None:
    """Runs still going on GitHub when their automation leaves it."""
    for run in au.list_runs(automation_id):
        if f"/{repo}/actions/" in run.remote and run.status == "running":
            github.call("POST", f"/repos/{repo}/actions/runs/{int(run.remote.rsplit('/', 1)[-1])}/cancel", ok=(404, 409))
            au._update_run(run.id, status="stopped", finished_at=time.time(), reason="The automation left GitHub.")


def _cell(text: Any, limit: int = 90) -> str:
    """Text as one table cell, with nothing in it that Markdown would act on."""
    line = " ".join(str(text or "").split())
    line = line if len(line) <= limit else line[:limit - 1].rstrip() + "…"
    return re.sub(r"([\\`*_\[\]<>|#~!&@])", r"\\\1", line)


def _readme(settings: List[Dict[str, Any]]) -> str:
    """The front page of the repository."""
    rows = []
    for item in sorted(settings, key=lambda i: str(i.get("name")).lower()):
        when = au.describe_schedule(str(item.get("schedule") or "manual")) if item.get("enabled", True) else "Paused"
        rows.append(f"| **{_cell(item.get('name'))}** | {_cell(when)} | {_cell(item.get('prompt'))} "
                    f"| {_cell(str(item.get('model')).rsplit('/', 1)[-1])} "
                    f"| [Open](../../actions/workflows/{item['id']}.yml) |")
    table = "\n".join(["| Name | When it runs | What it does | AI model | Runs |", "| --- | --- | --- | --- | --- |", *rows]) \
        if rows else "No automations here yet. Create one in CMDAI CODE with `/automations`."
    return f"""# CMDAI Code Cloud

Your automations from [CMDAI CODE](https://github.com/DevP10TR/CMDAI-CODE) run here, also when your computer is off.
Only you can see this repository.

## Automations

{table}

## How it works

1. At the set time GitHub starts the automation on its own machine.
2. The agent works on a copy of your project and saves the result under **Runs**.
3. CMDAI CODE downloads the result the next time it is open and shows you the changes.

To change, pause or delete an automation, open `/automations` in CMDAI CODE.
Changes made here by hand are overwritten.

## What is in this repository

| Place | What it holds |
| --- | --- |
| `automations/` | The settings of every automation |
| `.github/workflows/` | When each automation starts |
| `runner/` | The part of CMDAI CODE that does the work |
| `project/…` branches | Copies of the projects the agent works on |

Times are those of the computer the automation was made on. Your API key is not in the files. It is an encrypted secret.
"""


def _publish(store: _Store, changed: Dict[str, Dict[str, Any]], gone: List[str]) -> None:
    """Update only our files on main, so several computers can share the repository."""
    runner: Dict[str, Tuple[str, str]] = {}
    for source, names in _runner_files() if changed else []:
        runner.update({f"runner/{n}": ("100644", s) for n, s in zip(names, store.blobs(source, names))})
    names_changed = ", ".join(str(item["settings"]["name"]) for item in changed.values())
    message = f"Update {names_changed}"[:70] if changed else "Remove a deleted automation"
    for attempt in range(4):
        store.git("fetch", "-q", store.url, "+refs/heads/main:refs/remotes/main")
        parent = store.git("rev-parse", "refs/remotes/main").decode().strip()
        entries: Dict[str, Tuple[str, str]] = {}
        for row in store.git("ls-tree", "-r", "-z", parent).decode("utf-8", "surrogateescape").split("\0"):
            if row:
                info, _, name = row.partition("\t")
                mode, _kind, sha = info.split()
                entries[name] = (mode, sha)
        if runner:
            entries = {n: e for n, e in entries.items() if not n.startswith("runner/")}
            entries.update(runner)
        for automation_id in gone:
            entries.pop(f".github/workflows/{automation_id}.yml", None)
            entries.pop(f"automations/{automation_id}.json", None)
        for automation_id, item in changed.items():
            text = json.dumps(item["settings"], indent=2, ensure_ascii=False) + "\n"
            entries[f"automations/{automation_id}.json"] = ("100644", store.text(text))
            entries[f".github/workflows/{automation_id}.yml"] = ("100644", store.text(item["workflow"]))
        listed = []
        for name, (_mode, sha) in entries.items():
            if re.fullmatch(r"automations/[^/]+\.json", name):
                try:
                    listed.append(json.loads(store.git("cat-file", "blob", sha)))
                except ValueError:
                    continue
        entries["README.md"] = ("100644", store.text(_readme(listed)))
        tree = store.tree(entries)
        if tree == store.git("rev-parse", f"{parent}^{{tree}}").decode().strip():
            return
        commit = store.commit(tree, message, parent)
        try:
            store.git("push", "-q", store.url, f"{commit}:refs/heads/main")
            return
        except CloudError:
            if attempt == 3:
                raise
            time.sleep(1 + attempt)  # Another computer was faster.


def moving() -> bool:
    """Whether an automation still has to arrive on GitHub or leave it."""
    if not accounts():
        return False
    return {a.id: account_of(a) for a in au.list_automations() if a.where == "github"} != sent_ids()


def sync_in_background() -> None:
    au.detached("from cmdai_automations.cloud import sync_everything; sync_everything()", au.root_dir() / "cloud.log")


def sync_on_exit() -> None:
    """Send the last changes after CMDAI CODE closes, without making it wait."""
    if accounts() and (moving() or any(a.where == "github" and a.sync == "auto" for a in au.list_automations())):
        sync_in_background()


def sync_everything() -> None:
    try:
        sync()  # Also takes away what left GitHub.
    except (CloudError, TimeoutError):
        pass  # Kept in the state and shown in /automations.
    for automation in au.list_automations():
        if automation.where == "github" and automation.sync == "auto":
            try:
                sync(automation.id)
            except (CloudError, TimeoutError):
                pass


def delete_everything() -> None:
    """Delete every automation here and on GitHub, and sign out of GitHub."""
    automations = au.list_automations()
    if any(r.status == "running" and not r.remote for r in au.list_runs()):
        raise CloudError("An automation is working right now. Stop it first.")
    if sent_ids():
        for automation in automations:
            if automation.where == "github":
                au.update_automation(automation.id, where="local")
        sync("all")
        if sent_ids():
            raise CloudError("GitHub still has some automations. Check the internet connection and try again.")
    for automation in automations:
        for run in au.list_runs(automation.id):
            if run.status == "running":
                au._update_run(run.id, status="stopped", finished_at=time.time())
        au.delete_automation(automation.id)
    for login in accounts():
        disconnect(login)
    au._rmtree(au.root_dir())


# ------------------------------------------------------------ start and stop


def start(automation_id: str) -> None:
    """Send the newest files and start a run on GitHub."""
    sync(automation_id)
    github, repo = _client(account_of(au.get_automation(automation_id)))
    for attempt in range(8):
        reply = github.call("POST", f"/repos/{repo}/actions/workflows/{automation_id}.yml/dispatches",
                            ok=(404, 422), json={"ref": "main"})
        if reply.status_code < 300:
            return
        time.sleep(2 + attempt)  # GitHub needs a moment to notice a new workflow.
    raise CloudError("GitHub does not see the automation yet. Try again in a minute.")


def stop(run_id: str) -> None:
    run = au.get_run(run_id)
    if run is not None and run.remote:
        number = run.remote.rstrip("/").rsplit("/", 1)[-1]
        login = next((name for name, a in accounts().items() if f"/{a['repo']}/actions/" in run.remote), "")
        github, repo = _client(login)
        github.call("POST", f"/repos/{repo}/actions/runs/{int(number)}/cancel", ok=(409,))


# ----------------------------------------------------------------- results


def _timestamp(text: Any) -> float:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


def fetch_results() -> List[str]:
    """Bring runs from GitHub into the local history. Returns finished run ids."""
    sent, clients, failed = sent_ids(), {}, {}
    wanted = [a for a in au.list_automations() if a.id in sent]
    if not wanted:
        return []
    finished: List[str] = []
    with au._lock(".results", wait=0.0, stale=1800.0):
        for automation in wanted:
            login = sent[automation.id]
            if login in failed:
                continue
            try:
                clients[login] = clients.get(login) or _client(login)
                github, repo = clients[login]
                finished += _fetch(github, repo, automation)
            except CloudError as exc:
                failed[login] = str(exc)  # The other accounts still work.
    if failed:
        with au._lock(".cloud", wait=30.0, stale=2400.0):
            state = load_state()
            for login, text in failed.items():
                if login in state.get("accounts", {}):
                    state["accounts"][login]["error"] = text
            _save_state(state)
    return finished


def _fetch(github: GitHub, repo: str, automation: au.Automation) -> List[str]:
    reply = github.call("GET", f"/repos/{repo}/actions/workflows/{automation.id}.yml/runs?per_page=30", ok=(404,))
    if reply.status_code == 404:
        return []
    finished = []
    # Runs that were removed from the history must not come back as new.
    history = au.list_runs(automation.id)
    kept = [int(r.id[3:]) for r in history if r.id.startswith("gh-")]
    oldest = min(kept, default=0) if len(history) >= au._KEEP_RUNS else 0
    sessions: Dict[str, List[Dict[str, Any]]] = {}
    for item in reply.json().get("workflow_runs") or []:
        title = str(item.get("display_title") or "")
        # A continued run carries the number of the run it continues.
        sessions.setdefault(title if title.isdigit() else str(item["id"]), []).append(item)
    for number, parts in sorted(sessions.items(), key=lambda s: int(s[0])):
        if int(number) >= oldest and _import(github, repo, automation, number, sorted(parts, key=lambda p: int(p["id"]))):
            finished.append(f"gh-{number}")
    return finished


def _import(github: GitHub, repo: str, automation: au.Automation, number: str, parts: List[Dict[str, Any]]) -> bool:
    run_id, last = f"gh-{number}", parts[-1]
    known = au.get_run(run_id)
    if known is not None and known.status != "running":
        return False
    run = known or au.Run(id=run_id, automation_id=automation.id, name=automation.name,
                          started_at=_timestamp(parts[0].get("run_started_at") or parts[0].get("created_at")))
    run.remote = f"{GIT_URL}/{repo}/actions/runs/{int(last['id'])}"
    done = last.get("status") == "completed"
    if done:
        run.finished_at = _timestamp(last.get("updated_at"))
        found = github.call("GET", f"/repos/{repo}/actions/runs/{int(last['id'])}/artifacts").json()
        links = {a["name"]: a for a in found.get("artifacts") or [] if not a.get("expired")}
        if "result" in links:
            archive = github.call("GET", f"/repos/{repo}/actions/artifacts/{int(links['result']['id'])}/zip").content
            _unpack(archive, run)
        elif "state" in links and time.time() - run.finished_at < 900:
            done = False  # Paused; the next session has not shown up yet.
        elif last.get("conclusion") == "cancelled":
            run.status, run.reason = "stopped", "Stopped by the user."
        else:
            run.status, run.reason = "failed", f"GitHub could not finish the run. Details: {run.remote}"
    if not done:
        run.status, run.finished_at = "running", 0.0
    with au._lock():
        au._save_run(run)
    if done:
        au.settle_run(run_id, run.status)
        au.tell_done(au.get_run(run_id) or run)
        au._prune_runs(automation.id)
    return done


def _safe_name(rel: str) -> bool:
    path = PurePosixPath(rel)
    return bool(rel) and not path.is_absolute() and ".." not in path.parts and not au._is_private(rel) \
        and not re.search(r'[\\:*?"<>|\x00-\x1f]', rel) and not any(p.endswith((" ", ".")) for p in path.parts)


def _keep_chat(data: Optional[bytes], folder: Path) -> None:
    """The conversation, only as texts and tool names in the shape the chat window reads."""
    try:
        rows = json.loads(data or b"{}")["messages"]
        kept = []
        for row in rows[:5000]:
            message = {key: str(row[key]) for key in ("role", "content", "name", "tool_call_id") if row.get(key)}
            calls = [{"id": str(c.get("id") or ""), "function": {key: str(c["function"].get(key) or "") for key in ("name", "arguments")}}
                     for c in row.get("tool_calls") or []]
            if message.get("role") in ("user", "assistant", "tool"):
                kept.append({**message, **({"tool_calls": calls} if calls else {})})
    except (ValueError, KeyError, TypeError, AttributeError):
        return  # The names of the steps are shown instead.
    if kept:
        au._write_json(folder / "chat.json", {"messages": kept})


def _unpack(archive: bytes, run: au.Run) -> None:
    """Read a result. It was written next to a working agent, so nothing in it is trusted."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as outer:
            info = outer.getinfo("run.tgz")
            if info.file_size > _MAX_RESULT_BYTES:
                raise CloudError("The result is too large to download.")
            packed = outer.read(info)
        with tarfile.open(fileobj=io.BytesIO(packed), mode="r:gz") as tar:
            members = {m.name: m for m in tar.getmembers() if m.isfile()}
            if sum(m.size for m in members.values()) > _MAX_RESULT_BYTES:
                raise CloudError("The result is too large to download.")

            def read(name: str) -> Optional[bytes]:
                handle = tar.extractfile(members[name]) if name in members else None
                return handle.read() if handle else None

            data = json.loads(read("run.json") or b"{}")
            files = []
            folder = au._run_dir(run.id)
            _keep_chat(read("chat.json"), folder)
            for item in data.get("changed_files") or []:
                rel, status = str(item.get("path") or ""), str(item.get("status") or "")[:1]
                if status not in ("A", "M", "D") or not _safe_name(rel):
                    continue
                old, new = read(f"base/{rel}"), read(f"new/{rel}")
                if (status != "A" and old is None) or (status != "D" and new is None):
                    continue
                if status != "A":
                    au._write_bytes(folder / "base" / rel, old or b"")
                if status != "D":
                    au._write_bytes(folder / "new" / rel, new or b"")
                files.append({"path": rel, "status": status})
    except (KeyError, ValueError, AttributeError, TypeError, OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
        run.status, run.reason = "failed", f"The result from GitHub could not be read: {exc}"[:500]
        return
    run.status = data.get("status") if data.get("status") in ("done", "failed", "stopped") else "failed"
    for key in ("reason", "report", "check_output"):
        setattr(run, key, str(data.get(key) or ""))
    for key in ("changes", "steps"):
        setattr(run, key, [str(line) for line in data.get(key) or []][:200])
    run.cost_usd = float(data.get("cost_usd") or 0.0)
    run.files_at = float(data.get("files_at") or 0.0)
    run.checks_ok = data.get("checks_ok") is True
    run.changed_files = files
    run.apply_state = "pending" if files else "none"


_fetched_at = 0.0


def update() -> None:
    """Everything the open app does for GitHub, in one background step."""
    global _fetched_at
    if not accounts():
        return
    try:
        sync()
        if not _fetched_at or time.monotonic() - _fetched_at >= 60:
            _fetched_at = time.monotonic()
            fetch_results()
    except TimeoutError:
        pass  # Another window is doing it.
