"""Run automations on GitHub, so they work while this computer is off.

One private repository holds everything and is used for nothing else:

    main                       workflows, settings and the agent's own code
    project/<automation id>    latest copy of that automation's project, in a folder with its name

The project's own Git is only read. Results come back as workflow artifacts, so
nothing on GitHub ever needs permission to write to the repository.

A project can also be another repository on GitHub. Then no copy is kept: every
run gets the newest files with a key that only reads that one repository. The
changes go there as a pull request, from this computer, when the user says so.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from . import automations as au
from .sealed import seal

API_URL = "https://api.github.com"
GIT_URL = "https://github.com"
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
        import keyring
        token = keyring.get_password(*_login_store(login)) or keyring.get_password(*_KEYRING) or ""
    except Exception as exc:
        raise CloudError(f"The system password store is not available: {exc}") from exc
    return GitHub(token), str(account["repo"])


def connect(token: str) -> str:
    """Check the login of the user's own account, find or create the private repository, remember both."""
    github = GitHub(token)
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
        keyring.set_password(*_login_store(login), token)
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
    def left() -> bool:
        return login in sent_ids().values() or bool((accounts().get(login) or {}).get("repo_keys"))

    if left() and not force:
        sync("all")
        if left():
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
@SOURCE@        run: |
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
@PROJECT@          python3 -m venv "$RUNNER_TEMP/venv"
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


_COPY = """          get "project/$AUTOMATION" "$RUNNER_TEMP/project"
"""
# The key is gone again before anything else runs, so the agent never sees it.
_REPOSITORY = r"""          folder="$RUNNER_TEMP/project/${PROJECT#*/}"
          mkdir -p "$folder"
          git init -q "$folder"
          echo '* -text -filter -ident -working-tree-encoding' > "$folder/.git/info/attributes"
          from="https://github.com/$PROJECT"
          if [ -n "$PROJECT_KEY" ]; then
            from="git@github.com:$PROJECT.git"
            (umask 077; printf '%s\n' "$PROJECT_KEY" > "$RUNNER_TEMP/key")
            gh api meta --jq '.ssh_keys[] | "github.com " + .' > "$RUNNER_TEMP/hosts"
          fi
          unset PROJECT_KEY
          got=0
          GIT_SSH_COMMAND="ssh -i $RUNNER_TEMP/key -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$RUNNER_TEMP/hosts" \
            git -C "$folder" fetch -q --depth 1 "$from" "refs/heads/$BRANCH" || got=$?
          rm -f "$RUNNER_TEMP/key"
          [ "$got" = 0 ] || { echo "The branch $BRANCH of $PROJECT could not be read."; exit 1; }
          git -C "$folder" checkout -q FETCH_HEAD
"""


def _repo_secret(automation_id: str) -> str:
    return f"CMDAI_REPO_{automation_id.upper()}"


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
    repo, branch = au.repo_of(automation.workdir)
    source = (f"          PROJECT: {json.dumps(repo)}\n          BRANCH: {json.dumps(branch, ensure_ascii=False)}\n"
              f"          PROJECT_KEY: ${{{{ secrets.{_repo_secret(automation.id)} }}}}\n") if repo else ""
    return (_WORKFLOW.replace("@PROJECT@", _REPOSITORY if repo else _COPY).replace("@SOURCE@", source)
            .replace("@SCHEDULE@", schedule).replace("@GUARD@", guard).replace("@ID@", automation.id)
            .replace("@SECRET@", _secret_name(provider)).replace("@NAME@", name))


# ------------------------------------------------------------------ sending


def _model_of(automation: au.Automation) -> Tuple[str, str, str, str]:
    """Provider, model, key and custom address; refuses what only works at home."""
    from cmdai.core.settings import get_settings

    settings = get_settings()
    provider = automation.provider or str(settings.config.get("default_provider") or "")
    model = automation.model or str(settings.config.get("default_model") or "")
    if provider in _LOCAL_PROVIDERS or not model:
        raise CloudError("This model runs on your computer. Pick an online model.")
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


def preview(automation_id: str, login: str = "", workdir: str = "") -> Dict[str, Any]:
    """What would go to GitHub, for the user to agree to. Sends nothing."""
    automation = au.get_automation(automation_id)
    if automation is None:
        raise CloudError("That automation no longer exists.")
    login = login or account_of(automation)
    if login not in accounts():
        raise CloudError("GitHub is not connected.")
    cron_for(automation.schedule)
    box, workdir = accounts()[login]["repo"], workdir or automation.workdir
    if au.repo_of(workdir)[0]:
        private = _repository(_client(login)[0], workdir, str(box))["private"]
        return {"files": [], "skipped": [], "bytes": 0, "provider": _model_of(automation)[0], "workdir": workdir,
                "folder": folder_name(workdir), "project": au.project_label(workdir), "private": private,
                "repo": box, "account": login}
    return {**plan_for(automation_id, workdir), "repo": box, "account": login}


def plan_for(automation_id: str, workdir: str = "") -> Dict[str, Any]:
    """The files and the key that would leave this computer."""
    automation = au.get_automation(automation_id)
    if automation is None:
        raise CloudError("That automation no longer exists.")
    provider = _model_of(automation)[0]
    workdir = workdir or automation.workdir
    folder = Path(workdir)
    send, skipped = files_to_send(automation, folder)
    return {"files": send, "skipped": skipped, "provider": provider,
            "workdir": workdir, "folder": folder_name(workdir), "bytes": sum((folder / rel).stat().st_size for rel in send)}


def move_to_github(automation_id: str, workdir: str, login: str = "") -> None:
    """The user agreed to send this folder to this account. Any other needs a new yes."""
    login = login or next(iter(accounts()), "")
    with au._lock(".cloud", wait=600.0, stale=2400.0):
        state = load_state()
        if login not in state.get("accounts", {}):
            raise CloudError("GitHub is not connected.")
        state.setdefault("approved", {})[automation_id] = {"account": login, "workdir": workdir}
        _save_state(state)
    au.update_automation(automation_id, where="github", account=login, workdir=workdir)
    from . import servers
    if automation_id in servers.sent_ids():
        servers.sync()
    sync(automation_id)


def folder_name(workdir: str) -> str:
    """The folder on GitHub that holds the project: named like the one on this computer."""
    if au.repo_of(workdir)[0]:
        return au.repo_of(workdir)[0].split("/")[1]
    name = re.sub(r'[\x00-\x1f\\/:]', "", Path(workdir).name).strip()
    return "project" if name.lower() in ("", ".", "..", ".git") else name


def _signature(automation: au.Automation) -> str:
    """Changes whenever the files to send change, without reading them."""
    if au.repo_of(automation.workdir)[0]:
        return automation.workdir  # Every run gets the newest files by itself.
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


def _runnable(project: Path) -> set:
    """Windows has no executable bit, but scripts need theirs on Linux."""
    listed = au._git(["ls-files", "-s", "-z"], project, check=False).decode("utf-8", "surrogateescape")
    return {row.partition("\t")[2] for row in listed.split("\0") if row.startswith("100755")}


def _snapshot(store: _Store, automation: au.Automation) -> str:
    """Tree id of the project as it goes to GitHub."""
    project = Path(automation.workdir)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        source = project
        if automation.files == "commit":
            source = Path(tmp)
            au._extract_commit(project, source)
        names = files_to_send(automation, source)[0]
        runnable = _runnable(project)
        shas = store.blobs(source, names)
        if len(shas) != len(names):
            raise CloudError("The project changed while it was being sent. It will be sent again.")
        folder = folder_name(automation.workdir)
        return store.tree({f"{folder}/{n}": ("100755" if n in runnable else "100644", s) for n, s in zip(names, shas)})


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
    repo, branch = au.repo_of(automation.workdir)
    return {
        **({"project": {"repo": repo, "branch": branch}} if repo else {}),
        "id": automation.id, "name": automation.name, "prompt": automation.prompt, "access": automation.access,
        "apply": "ask" if repo else automation.apply, "check": automation.check,
        "max_minutes": automation.max_minutes, "provider": provider, "model": model, "address": address,
        "settled": settled, "schedule": automation.schedule, "enabled": automation.enabled,
        "folder": folder_name(automation.workdir),
    }, key


def _put_key(github: GitHub, repo: str, state: Dict[str, Any], provider: str, key: str) -> None:
    name = _secret_name(provider)
    # Only a salted fingerprint is kept, to notice when the key was replaced.
    salt = state.setdefault("salt", os.urandom(16).hex())
    mark = hashlib.pbkdf2_hmac("sha256", key.encode(), salt.encode(), 100_000).hex()
    if state.setdefault("keys", {}).get(name) == mark:
        return
    _put_secret(github, repo, name, key)
    state["keys"][name] = mark


def _put_secret(github: GitHub, repo: str, name: str, value: str) -> None:
    target = github.call("GET", f"/repos/{repo}/actions/secrets/public-key").json()
    public_key = base64.b64decode(target["key"])
    try:
        from nacl.public import PublicKey, SealedBox
        box = SealedBox(PublicKey(public_key)).encrypt(value.encode())
    except ImportError:
        box = seal(public_key, value.encode())
    github.call("PUT", f"/repos/{repo}/actions/secrets/{name}", json={
        "encrypted_value": base64.b64encode(box).decode(), "key_id": target["key_id"]})


def folders_there() -> List[str]:
    """Folders of this computer that have a copy in CMDAI CODE Cloud."""
    copies = {i for account in accounts().values() for i, entry in (account.get("sent") or {}).items() if entry.get("tree")}
    found = [a.workdir for a in au.list_automations() if a.id in copies and os.path.isdir(a.workdir)]
    return list({os.path.normcase(folder): folder for folder in found}.values())


# -------------------------------------------- projects that are on GitHub


def repositories() -> List[Dict[str, Any]]:
    """Repositories an automation can work on: those of the connected accounts where a branch can be added."""
    found: Dict[str, Dict[str, Any]] = {}
    problem = ""
    for login in accounts():
        for page in range(1, 11):
            try:
                github, box = _client(login)
                items = github.call("GET", f"/user/repos?per_page=100&sort=pushed&page={page}").json()
            except CloudError as exc:
                problem = str(exc)  # The other accounts still work.
                break
            for item in items:
                rights, name = item.get("permissions") or {}, str(item["full_name"])
                if rights.get("push") and not item.get("archived") and name != box \
                        and (rights.get("admin") or not item.get("private")):
                    found.setdefault(name, {"name": name, "private": bool(item.get("private")), "account": login,
                                            "branch": str(item.get("default_branch") or "main")})
            if len(items) < 100:
                break
    if problem and not found:
        raise CloudError(problem)
    return list(found.values())


def branches(repo: str, login: str = "") -> List[str]:
    github = _client(login or next(iter(accounts()), ""))[0]
    names: List[str] = []
    for page in range(1, 6):
        items = github.call("GET", f"/repos/{repo}/branches?per_page=100&page={page}").json()
        names += [str(item["name"]) for item in items]
        if len(items) < 100:
            break
    return names


def _repository(github: GitHub, workdir: str, box: str) -> Dict[str, Any]:
    """The repository of a project, or why an automation cannot work on it."""
    repo, branch = au.repo_of(workdir)
    reply = github.call("GET", f"/repos/{repo}", ok=(404,))
    if reply.status_code == 404:
        raise CloudError(f"This account cannot see {repo}. Choose the project again.")
    data = reply.json()
    rights = data.get("permissions") or {}
    if repo.lower() == box.lower():
        raise CloudError("This repository holds the automations themselves. Choose another one.")
    if data.get("archived") or not rights.get("push"):
        raise CloudError(f"This account cannot add a branch to {repo}, so there could be no pull request.")
    if data.get("private") and not rights.get("admin"):
        raise CloudError(f"Only an administrator of {repo} can let an automation read it.")
    if github.call("GET", f"/repos/{repo}/branches/{quote(branch, safe='')}", ok=(404,)).status_code == 404:
        raise CloudError(f"{repo} has no branch {branch} any more. Choose the project again.")
    return data


def _let_in(github: GitHub, box: str, account: Dict[str, Any], automation: au.Automation) -> None:
    """Give the runs a key that can only read this one repository. A public one needs none."""
    repo = au.repo_of(automation.workdir)[0]
    known = account.setdefault("repo_keys", {})
    before = known.get(automation.id) or {}
    if not _repository(github, automation.workdir, box).get("private"):
        _shut_out(github, box, account, automation.id)
        return
    if before.get("repo") == repo and github.call("GET", f"/repos/{repo}/keys/{int(before['key'])}", ok=(404,)).status_code != 404:
        return
    _shut_out(github, box, account, automation.id)
    from .servers import make_key
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        path = Path(tmp) / "key"
        make_key(path)
        added = github.call("POST", f"/repos/{repo}/keys", json={
            "title": f"CMDAI CODE automation: {automation.name}"[:100], "read_only": True,
            "key": path.with_suffix(".pub").read_text(encoding="utf-8").strip()}).json()
        # Remembered first: whatever happens next, it can be taken away again.
        known[automation.id] = {"repo": repo, "key": int(added["id"])}
        try:
            _put_secret(github, box, _repo_secret(automation.id), path.read_text(encoding="utf-8"))
        except CloudError:
            _shut_out(github, box, account, automation.id)
            raise


def _shut_out(github: GitHub, box: str, account: Dict[str, Any], automation_id: str) -> None:
    """Take the reading key away from the repository and from ours."""
    entry = (account.get("repo_keys") or {}).get(automation_id)
    if entry:
        github.call("DELETE", f"/repos/{entry['repo']}/keys/{int(entry['key'])}", ok=(403, 404))
        github.call("DELETE", f"/repos/{box}/actions/secrets/{_repo_secret(automation_id)}", ok=(404,))
        account["repo_keys"].pop(automation_id)


def open_pull_request(run_id: str) -> au.Run:
    """Put the changes of a run on a new branch of the project and ask to merge them. Nothing is merged here."""
    with au._lock(".pull", wait=60.0, stale=300.0):
        run = au.get_run(run_id)
        automation = au.get_automation(run.automation_id) if run else None
        if run is None or automation is None:
            raise CloudError("That run no longer exists.")
        if run.apply_state != "pending":
            raise CloudError("This run has no changes waiting.")
        repo, branch = au.repo_of(automation.workdir)
        if not repo or run.project != automation.workdir or not run.commit:
            raise CloudError("These changes were made for another project. Reject them and run it again.")
        github, _box = _client(account_of(automation))
        me = github.call("GET", "/user").json()
        address = _pull(github, repo, branch, f"cmdai/{automation.id}-{run_id.split('-', 1)[-1]}", run, me)
        return au._update_run(run_id, apply_state="applied", pull=address, conflicts=[]) or run


def _pull(github: GitHub, repo: str, branch: str, name: str, run: au.Run, me: Dict[str, Any]) -> str:
    base, folder = f"/repos/{repo}", au._run_dir(run.id)
    root = str(github.call("GET", f"{base}/git/commits/{run.commit}").json()["tree"]["sha"])
    listed: Dict[str, Dict[str, Dict[str, Any]]] = {}

    def inside(path: str) -> Dict[str, Dict[str, Any]]:
        """What the project has in this folder, by name."""
        if path not in listed:
            above, _, last = path.rpartition("/")
            sha = root if not path else str((inside(above).get(last) or {}).get("sha") or "")
            rows = github.call("GET", f"{base}/git/trees/{sha}").json()["tree"] if sha else []
            listed[path] = {str(row["path"]): row for row in rows}
        return listed[path]

    entries = []
    for item in run.changed_files:
        rel = item["path"]
        above, _, last = rel.rpartition("/")
        mode = str((inside(above).get(last) or {}).get("mode") or "100644")
        sha = None
        if item["status"] != "D":
            data = au._read(folder / "new" / rel)
            if data is None:
                raise CloudError(f"The file {rel} of this run is missing. Run the automation again.")
            sha = github.call("POST", f"{base}/git/blobs", json={
                "content": base64.b64encode(data).decode(), "encoding": "base64"}).json()["sha"]
        entries.append({"path": rel, "mode": mode if mode in ("100644", "100755") else "100644", "type": "blob", "sha": sha})
    tree = github.call("POST", f"{base}/git/trees", json={"base_tree": root, "tree": entries}).json()["sha"]
    # The address GitHub gives everyone, so the private one never shows.
    author = {"name": str(me["login"]), "email": f"{me['id']}+{me['login']}@users.noreply.github.com"}
    commit = github.call("POST", f"{base}/git/commits", json={
        "message": run.name, "tree": tree, "parents": [run.commit], "author": author}).json()["sha"]
    if github.call("POST", f"{base}/git/refs", ok=(422,), json={"ref": f"refs/heads/{name}", "sha": commit}).status_code == 422:
        github.call("PATCH", f"{base}/git/refs/heads/{name}", json={"sha": commit, "force": True})  # Left from a try that failed.
    changes = "\n".join(f"- {line}" for line in run.changes)
    text = "\n\n".join(part for part in (run.report, f"**What changed**\n{changes}" if changes else "",
                                         "Made by an automation of CMDAI CODE.") if part)
    text = text.replace("@", "@\u200b")[:60_000]  # Nobody named in a report gets a message.
    reply = github.call("POST", f"{base}/pulls", ok=(422,), json={"title": run.name, "head": name, "base": branch, "body": text})
    if reply.status_code == 422:
        owner = repo.split("/")[0]
        found = github.call("GET", f"{base}/pulls?state=open&head={quote(f'{owner}:{name}')}").json()
        if not found:
            raise CloudError(f"GitHub refused the pull request: {reply.json().get('message') or 'unknown reason'}"[:300])
        return str(found[0]["html_url"])
    return str(reply.json()["html_url"])


# When each project was last seen changing, so half-finished edits are not sent.
_moving: Dict[str, Tuple[str, float]] = {}


def _files_due(automation: au.Automation, sent: Dict[str, Any], now: bool) -> str:
    """The signature to send, or "" when nothing new should go yet."""
    signature = _signature(automation)
    # Copies sent before the project had its own folder there are sent again.
    old = sent.get("folder") != folder_name(automation.workdir)
    if signature == sent.get("files") and not old:
        return ""
    if now or old:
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
    from . import servers
    elsewhere = {i for i, on in sent_ids(state).items() if on != login} | set(servers.sent_ids())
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
                raise CloudError("it could not leave its previous place yet. It is tried again.")
            if (state.get("approved") or {}).get(automation.id) != {"account": login, "workdir": automation.workdir}:
                raise CloudError(f"the {'project' if au.repo_of(automation.workdir)[0] else 'folder'} changed. Choose GitHub under Where it runs again to agree to its files.")
            files = _files_due(automation, before, now in ("all", automation.id))
            # A decision only counts together with the files it changed.
            settled = _settled(automation.id) if files or not before else list(before.get("settled") or [])
            if not files and (automation.sync == "auto" or au.repo_of(automation.workdir)[0]) and _signature(automation) == before.get("files"):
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
            if files and au.repo_of(automation.workdir)[0]:
                _let_in(hub, repo, account, automation)
                if before.get("tree"):  # It was a folder of this computer until now.
                    hub.call("DELETE", f"/repos/{repo}/git/refs/heads/project/{automation.id}", ok=(404, 422))
                entry.update(tree="", files=files, folder=folder_name(automation.workdir), sent_at=time.time())
            elif files:
                tree = _snapshot(git, automation)
                if tree != before.get("tree"):
                    commit = git.commit(tree, "Project files")
                    git.git("push", "-q", "--force", git.url, f"{commit}:refs/heads/project/{automation.id}")
                    git.git("update-ref", f"refs/sent/{automation.id}", commit)
                entry.update(tree=tree, files=files, folder=folder_name(automation.workdir), sent_at=time.time())
            changed[automation.id] = {"entry": entry, "settings": settings, "workflow": workflow}
        except (CloudError, RuntimeError, OSError, ValueError) as exc:
            problems.append(f"{automation.name}: {exc}")
    gone = [i for i in sent if home.get(i) != login]
    projects = {a.id: au.repo_of(a.workdir)[0] for a in au.list_automations() if home.get(a.id) == login}
    for automation_id, key in list((account.get("repo_keys") or {}).items()):
        if projects.get(automation_id) != key["repo"]:
            try:
                _shut_out(github or _client(login)[0], repo, account, automation_id)
            except CloudError as exc:
                problems.append(str(exc))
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


def _logo(line: str, blue: str) -> str:
    """The logo of CMDAI CODE inside a cloud."""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 36" width="176" height="132" fill="none" stroke-linecap="round" stroke-linejoin="round" role="img" aria-label="CMDAI CODE Cloud">
  <path stroke="{line}" stroke-width="2.4" d="M12.5 33.5a9.7 9.7 0 0 1-1.6-19.2A13.6 13.6 0 0 1 36.6 12.7a10.5 10.5 0 0 1-1.1 20.8Z"/>
  <g transform="translate(14.7 11.3) scale(.78)" stroke-width="2.8">
    <path stroke="{line}" d="M20.6 7L12 2L3.4 7V17L12 22L20.6 17"/>
    <path stroke="{blue}" d="M16 10L12 7.7L8.2 9.9V14.1L12 16.3L16 14"/>
  </g>
</svg>
"""


def _readme(settings: List[Dict[str, Any]]) -> str:
    """The front page of the repository."""
    rows = []
    for item in sorted(settings, key=lambda i: str(i.get("name")).lower()):
        when = au.describe_schedule(str(item.get("schedule") or "manual")) if item.get("enabled", True) else "Paused"
        folder = str(item.get("folder") or "")
        project = f"[📁 {_cell(folder)}](../../tree/project/{item['id']}/{quote(folder)})" if folder else ""
        if item.get("project"):
            source = item["project"]
            project = f"[{_cell(source['repo'])}](https://github.com/{source['repo']}/tree/{quote(source['branch'])})"
        rows.append(f"| **{_cell(item.get('name'))}**<br>{_cell(item.get('prompt'))} | {_cell(when)} | {project} "
                    f"| {_cell(au.ACCESS.get(str(item.get('access')), ''))} | {_cell(str(item.get('model')).rsplit('/', 1)[-1])} "
                    f"| [Open](../../actions/workflows/{item['id']}.yml) |")
    table = "\n".join(["| Automation | When it runs | Project | What it may do | AI model | Runs |",
                       "| --- | --- | --- | --- | --- | --- |", *rows]) \
        if rows else "No automations here yet. Create one in CMDAI CODE with `/automations`."
    return f"""<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
  <img src="assets/logo-light.svg" alt="CMDAI CODE Cloud logo" width="176">
</picture>

<h1>CMDAI CODE Cloud</h1>

<p><strong>Your automations run here, also when your computer is off.</strong><br>
Only you can see this repository. It is made by <a href="https://github.com/DevP10TR/CMDAI-CODE">CMDAI CODE</a>.</p>

</div>

## Automations

{table}

Open a project to see the files that the agent works on.

## How it works

1. **Start.** At the set time GitHub starts the automation on its own machine. It can be some minutes late.
2. **Work.** The agent works on a copy of the project. Your files do not change.
3. **Result.** The next time CMDAI CODE is open, it downloads the result and shows you the changes. For a project that is a repository on GitHub you can open a pull request with them.

> [!NOTE]
> To change, pause or delete an automation, open `/automations` in CMDAI CODE. Changes made here by hand are overwritten.

## What is where

| Place | What it holds |
| --- | --- |
| 📁 Projects in the table above | The project folders, each on its own `project/…` branch |
| `automations/` | The settings of every automation |
| `.github/workflows/` | When each automation starts |
| `runner/` | The part of CMDAI CODE that does the work |

Files with keys and passwords stay on your computer. Your API key is stored as an encrypted secret, not in the files.
Times are those of the computer the automation was made on.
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
        for name, line, blue in (("dark", "#fff", "#3b82f6"), ("light", "#18181b", "#2563eb")):
            entries[f"assets/logo-{name}.svg"] = ("100644", store.text(_logo(line, blue)))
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
    """Whether an automation still has to arrive at another place or leave it."""
    from . import servers
    if servers.moving():
        return True
    return bool(accounts()) and {a.id: account_of(a) for a in au.list_automations() if a.where == "github"} != sent_ids()


def sync_in_background() -> None:
    au.detached("from cmdai_automations.cloud import sync_everything; sync_everything()", au.root_dir() / "cloud.log")


def sync_on_exit() -> None:
    """Send the last changes after CMDAI CODE closes, without making it wait."""
    from . import servers
    if (accounts() or servers.servers()) and (moving() or any(a.where != "local" and a.sync == "auto" for a in au.list_automations())):
        sync_in_background()


def sync_everything() -> None:
    from . import servers
    for place in (sync, servers.sync):
        try:
            place()  # Also takes away what left.
        except (CloudError, TimeoutError):
            pass  # Kept in the state and shown in /automations.
    for automation in au.list_automations():
        if automation.where != "local" and automation.sync == "auto":
            try:
                (sync if automation.where == "github" else servers.sync)(automation.id)
            except (CloudError, TimeoutError):
                pass


def delete_everything() -> None:
    """Delete every automation here, on GitHub and on servers, and sign out everywhere."""
    from . import servers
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
    for address in servers.servers():
        servers.disconnect(address, move=True)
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
    except (KeyError, ValueError, OSError, zipfile.BadZipFile) as exc:
        run.status, run.reason = "failed", f"The result from GitHub could not be read: {exc}"[:500]
        return
    _unpack_result(packed, run)


def _unpack_result(packed: bytes, run: au.Run) -> None:
    try:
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
    except (KeyError, ValueError, AttributeError, TypeError, OSError, EOFError, tarfile.TarError) as exc:
        run.status, run.reason = "failed", f"The result could not be read: {exc}"[:500]
        return
    run.status = data.get("status") if data.get("status") in ("done", "failed", "stopped") else "failed"
    for key in ("reason", "report", "check_output"):
        setattr(run, key, str(data.get(key) or ""))
    for key in ("changes", "steps"):
        setattr(run, key, [str(line) for line in data.get(key) or []][:200])
    run.cost_usd = float(data.get("cost_usd") or 0.0)
    run.files_at = float(data.get("files_at") or 0.0)
    run.checks_ok = data.get("checks_ok") is True
    commit = str(data.get("commit") or "")
    run.commit = commit if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) else ""
    project = str(data.get("project") or "")
    run.project = project if au.repo_of(project)[0] else ""
    run.changed_files = files
    run.apply_state = "pending" if files else "none"


_fetched_at = 0.0


def update() -> None:
    """Everything the open app does for GitHub and the servers, in one background step."""
    global _fetched_at
    from . import servers
    servers.update()
    if not accounts():
        return
    try:
        sync()
        if not _fetched_at or time.monotonic() - _fetched_at >= 60:
            _fetched_at = time.monotonic()
            fetch_results()
    except TimeoutError:
        pass  # Another window is doing it.
