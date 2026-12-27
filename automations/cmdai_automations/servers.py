"""Run automations on the user's own server or other computer, over SSH.

Works with Linux and macOS that have Python 3.10, Git and cron. Everything there is in
one folder, ``~/.cmdai-automations``, and one line in the user's crontab. No password is
asked for or stored: the user lets in a key that was made only for this.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import automations as au
from . import cloud

FOLDER = ".cmdai-automations"
_ADDRESS = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*")
_RUN_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")
_ID = re.compile(r"[0-9a-f]{8}")

# The runner is unpacked beside the old one, because a run may still be using that.
_INSTALL = r"""
set -e
umask 077
fail() { echo "CMDAI: $1" >&2; exit 3; }
command -v python3 >/dev/null || fail "Python 3 is missing on the server."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || fail "The server needs Python 3.10 or newer."
command -v git >/dev/null || fail "Git is missing on the server."
command -v crontab >/dev/null || fail "Cron is missing on the server."
[ -e "/usr/share/zoneinfo/@ZONE@" ] || fail "Time zones are missing on the server. Install tzdata there."
D="$HOME/@FOLDER@"
mkdir -p "$D/store"
cd "$D"
rm -rf new
mkdir new
tar -xzf - -C new
if ! venv/bin/python -c 'import psutil, rich, requests' 2>/dev/null; then
  rm -rf venv
  python3 -m venv venv >/dev/null 2>&1 || { rm -rf venv; fail "Python cannot make its own folder there. On Ubuntu and Debian install python3-venv."; }
  venv/bin/pip install -q psutil rich requests >/dev/null 2>&1 || { rm -rf venv; fail "The server could not download the Python packages."; }
fi
rm -rf "runner-@MARK@"
mv new "runner-@MARK@"
cat > run.sh.new <<END
export TZ='@ZONE@' PYTHONPATH="$D/runner-@MARK@" PYTHONIOENCODING=utf-8 CMDAI_AUTOMATIONS_DIR="$D/store"
export PATH="\$PATH:\$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd "$D"
exec "$D/venv/bin/python" -m cmdai_automations.server_runner "\$@"
END
mv run.sh.new run.sh
ls -dt runner-* | tail -n +3 | xargs rm -rf
sh run.sh status >/dev/null
{ crontab -l 2>/dev/null | grep -v '@FOLDER@' || true; echo "* * * * * sh \"\$HOME/@FOLDER@/run.sh\" tick >/dev/null 2>&1"; } | crontab -
sh run.sh tick
"""
_UNINSTALL = r"""
{ crontab -l 2>/dev/null | grep -v '@FOLDER@' || true; } | crontab -
rm -rf "$HOME/@FOLDER@"
"""


def _state_path() -> Path:
    return au.root_dir() / "servers.json"


def load_state() -> Dict[str, Any]:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(state: Dict[str, Any]) -> None:
    au._write_json(_state_path(), state)


def servers() -> Dict[str, Dict[str, Any]]:
    """The connected servers by their address, for example ``me@example.com``."""
    return load_state().get("servers") or {}


def sent_ids() -> Dict[str, str]:
    """Automations that a server has now, with the address of each one."""
    return {i: address for address, server in servers().items() for i in server.get("sent") or {}}


def last_error(address: str) -> str:
    return str(servers().get(address, {}).get("error") or "")


# -------------------------------------------------------------- connection


def _key_path() -> Path:
    return au.root_dir() / "ssh" / "key"


def make_key(path: Path) -> None:
    """A new pair of SSH keys: ``path`` and ``path.pub``."""
    try:
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "cmdai-code-automations", "-f", str(path)],
                       check=True, capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise cloud.CloudError("SSH is missing on this computer. In Windows add the optional feature OpenSSH Client.") from exc


def key_line() -> str:
    """The command that lets this computer in. The user pastes it on the server."""
    path = _key_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        make_key(path)
    public = path.with_suffix(".pub").read_text(encoding="utf-8").strip()
    return f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo '{public}' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"


def _ssh_command(address: str, port: int) -> List[str]:
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=20",
            "-o", "StrictHostKeyChecking=accept-new", "-i", str(_key_path()), "-p", str(port), address]


def _ssh(address: str, command: str, data: bytes = b"", port: int = 0, timeout: float = 120.0) -> bytes:
    port = port or int(servers().get(address, {}).get("port") or 22)
    try:
        done = subprocess.run([*_ssh_command(address, port), command], input=data, capture_output=True, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise cloud.CloudError("The server did not answer in time.") from None
    except OSError as exc:
        raise cloud.CloudError("SSH is missing on this computer.") from exc
    if done.returncode == 0:
        return done.stdout
    text = done.stderr.decode("utf-8", "replace").strip()
    known = re.findall(r"^CMDAI: (.+)$", text, re.M)
    if known:
        raise cloud.CloudError(known[-1])
    if "REMOTE HOST IDENTIFICATION HAS CHANGED" in text:
        raise cloud.CloudError("This is not the same server as before, so nothing was sent. If you reinstalled it, "
                               f"run ssh-keygen -R {address.split('@')[1]} and connect it again.")
    if "Permission denied" in text:
        raise cloud.CloudError("The server did not let this computer in. Paste the line there first, for the same user.")
    raise cloud.CloudError(f"The server could not do it: {(text.splitlines() or ['no answer'])[-1][:300]}" if done.returncode != 255
                           else f"No connection to the server: {(text.splitlines() or ['no answer'])[-1][:300]}")


def _runner(address: str, *args: str, data: bytes = b"", timeout: float = 120.0) -> bytes:
    return _ssh(address, " ".join([f'sh "$HOME/{FOLDER}/run.sh"', *args]), data, timeout=timeout)


def _add(tar: tarfile.TarFile, name: str, content: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = len(content), mode, int(time.time())
    tar.addfile(info, io.BytesIO(content))


def _install_mark() -> str:
    return hashlib.sha256((cloud._runner_signature() + _INSTALL + cloud.local_timezone()).encode()).hexdigest()[:16]


def _install(address: str, port: int = 0) -> None:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tar:
        for source, names in cloud._runner_files():
            for name in names:
                _add(tar, name, (source / name).read_bytes())
    script = _INSTALL.replace("@ZONE@", re.sub(r"[^A-Za-z0-9_+/-]", "", cloud.local_timezone())) \
        .replace("@FOLDER@", FOLDER).replace("@MARK@", _install_mark())
    _ssh(address, script, packed.getvalue(), port=port, timeout=600)


def connect(where: str) -> str:
    """Prepare a server, given as user@address or user@address:port. No project is sent yet."""
    address, _, port = str(where or "").strip().removeprefix("ssh ").strip().partition(":")
    if not _ADDRESS.fullmatch(address):
        raise cloud.CloudError("Check the user name and the address of the server, for example ubuntu and 192.168.1.20.")
    try:
        number = int(port or 22)
    except ValueError:
        number = 0
    if not 0 < number < 65536:
        raise cloud.CloudError("The port is a number, usually 22.")
    with au._lock(".servers", wait=60.0, stale=2400.0):
        _install(address, number)
        state = load_state()
        server = state.setdefault("servers", {}).setdefault(address, {"sent": {}})
        server.update(port=number, runner=_install_mark(), error="")
        _save_state(state)
    return address


def using(address: str) -> List[au.Automation]:
    sent = sent_ids()
    return [a for a in au.list_automations() if a.where == "server" and a.account == address or sent.get(a.id) == address]


def disconnect(address: str, move: bool = False, force: bool = False) -> None:
    """Take everything away from a server. ``move`` first brings its automations back here.

    ``force`` also forgets a server that cannot be reached any more.
    """
    if using(address) and not move:
        raise cloud.CloudError("Some automations still run on this server. Move or delete them first.")
    for automation in using(address):
        if automation.where == "server":
            au.update_automation(automation.id, where="local")
    with au._lock(".servers", wait=60.0, stale=2400.0):
        if not force:
            _ssh(address, _UNINSTALL.replace("@FOLDER@", FOLDER))
        state = load_state()
        state.get("servers", {}).pop(address, None)
        state["approved"] = {i: a for i, a in (state.get("approved") or {}).items() if a["account"] != address}
        _save_state(state)
    _end_runs(address)


def _end_runs(address: str, automation_id: str = "") -> None:
    for run in au.list_runs(automation_id):
        if run.remote.startswith(f"ssh://{address}/") and run.status == "running":
            au._update_run(run.id, status="stopped", finished_at=time.time(), reason="The automation left the server.")


# ----------------------------------------------------------------- sending


def preview(automation_id: str, address: str) -> Dict[str, Any]:
    """What would go to the server, for the user to agree to. Sends nothing."""
    if address not in servers():
        raise cloud.CloudError("This server is not connected.")
    return {**cloud.plan_for(automation_id), "repo": address, "account": address}


def move_to_server(automation_id: str, workdir: str, address: str) -> None:
    """The user agreed to send this folder to this server. Any other needs a new yes."""
    with au._lock(".servers", wait=600.0, stale=2400.0):
        state = load_state()
        if address not in state.get("servers", {}):
            raise cloud.CloudError("This server is not connected.")
        state.setdefault("approved", {})[automation_id] = {"account": address, "workdir": workdir}
        _save_state(state)
    au.update_automation(automation_id, where="server", account=address)
    if automation_id in cloud.sent_ids():
        cloud.sync()
    sync(automation_id)


def _settled(automation_id: str) -> List[str]:
    return [r.id for r in au.list_runs(automation_id) if r.remote.startswith("ssh://")
            and r.apply_state in ("applied", "rejected", "undone", "superseded")][:30]


def _send(address: str, automation: au.Automation, files: bool, settings: Dict[str, Any], key: str) -> None:
    kept = {k: v for k, v in asdict(automation).items() if k not in ("workdir", "next_run_at", "queued", "account", "where")}
    kept.update(provider=settings["provider"], model=settings["model"], files="latest", folder=settings["folder"])
    data = {"settings": kept, "files": files, "settled": settings["settled"],
            "model": {"provider": settings["provider"], "model": settings["model"], "address": settings["address"], "key": key}}
    packed = io.BytesIO()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, tarfile.open(fileobj=packed, mode="w:gz") as tar:
        _add(tar, "automation.json", json.dumps(data).encode(), 0o600)
        if files:
            project = source = Path(automation.workdir)
            if automation.files == "commit":
                source = Path(tmp)
                au._extract_commit(project, source)
            runnable = cloud._runnable(project)
            for name in cloud.files_to_send(automation, source)[0]:
                _add(tar, f"project/{settings['folder']}/{name}", (source / name).read_bytes(), 0o755 if name in runnable else 0o644)
    _runner(address, "put", data=packed.getvalue(), timeout=1800)


def sync(now: str = "") -> bool:
    """Make every server match this computer. ``now`` skips the quiet time: an id or "all"."""
    if not servers():
        return False
    with au._lock(".servers", wait=600.0 if now else 0.0, stale=2400.0):
        state = load_state()
        before = json.dumps(state)
        changed, problems = False, {}
        for address, server in state["servers"].items():
            problems[address] = []
            changed = _sync_server(state, address, server, now, problems[address]) or changed
            server["error"] = "\n".join(problems[address])
        if json.dumps(state) != before:
            _save_state(state)
        wanted = au.get_automation(now) if now and now != "all" else None
        first = problems.get(wanted.account if wanted else "", []) if wanted else [t for texts in problems.values() for t in texts]
        if first and now:
            raise cloud.CloudError(first[0])
        return changed


def _sync_server(state: Dict[str, Any], address: str, server: Dict[str, Any], now: str, problems: List[str]) -> bool:
    sent = server.setdefault("sent", {})
    mine = {a.id: a for a in au.list_automations() if a.where == "server" and a.account == address}
    elsewhere = {**cloud.sent_ids(), **{i: other for other, s in state["servers"].items() if other != address for i in s.get("sent") or {}}}
    changed = False
    # A server that was off is asked again only now and then, not with every look.
    if server.get("error") and not now and time.time() - float(server.get("failed_at") or 0) < 120:
        problems.append(server["error"])
        return False
    try:
        for automation_id in [i for i in sent if i not in mine]:
            _runner(address, "remove", automation_id)
            sent.pop(automation_id)
            if (state.get("approved") or {}).get(automation_id, {}).get("account") == address:
                state["approved"].pop(automation_id)
            _end_runs(address, automation_id)
            changed = True
        if (mine or sent) and server.get("runner") != _install_mark():
            _install(address)
            server["runner"] = _install_mark()
        for automation in mine.values():
            before = dict(sent.get(automation.id) or {})
            try:
                if automation.id in elsewhere:
                    raise ValueError("it could not leave its previous place yet. It is tried again.")
                if (state.get("approved") or {}).get(automation.id) != {"account": address, "workdir": automation.workdir}:
                    raise ValueError("the folder changed. Choose the server under Where it runs again to agree to its files.")
                files = cloud._files_due(automation, before, now in ("all", automation.id))
                settings, key = cloud._settings_for(automation, _settled(automation.id))
                mark = _mark(automation, settings, key, server)
                if not files and mark == before.get("mark"):
                    continue
            except (ValueError, OSError, RuntimeError) as exc:
                problems.append(f"{automation.name}: {exc}")
                continue
            _send(address, automation, bool(files), settings, key)
            sent[automation.id] = {**before, "mark": mark, **(
                {"files": files, "folder": settings["folder"], "sent_at": time.time()} if files else {})}
            changed = True
    except (cloud.CloudError, OSError, RuntimeError) as exc:
        problems.append(str(exc))
        server["failed_at"] = time.time()
    return changed


def _mark(automation: au.Automation, settings: Dict[str, Any], key: str, server: Dict[str, Any]) -> str:
    salt = server.setdefault("salt", os.urandom(16).hex())
    key_mark = hashlib.pbkdf2_hmac("sha256", key.encode(), salt.encode(), 100_000).hex()
    return hashlib.sha256(json.dumps([settings, key_mark, automation.files]).encode()).hexdigest()


_looked: Dict[str, Any] = {}


def readiness(automation: au.Automation) -> str:
    """Whether this computer may be turned off."""
    server = servers().get(automation.account)
    if server is None:
        return "Its server is not connected. Choose another place in Edit."
    if server.get("error"):
        return ""  # The problem itself is shown.
    entry = (server.get("sent") or {}).get(automation.id)
    if not entry:
        return "Sending it to the server. Keep the computer on."
    if float(server.get("checked") or 0) > 180:
        return "The server does not start automations. Check that cron works there."
    at, text = _looked.get(automation.id, (0.0, ""))
    if text and time.monotonic() - at < 10:
        return text
    try:
        settings, key = cloud._settings_for(automation, _settled(automation.id))
        if _mark(automation, settings, key, server) != entry.get("mark"):
            text = "The server does not have your last change yet. Keep the computer on."
        elif cloud._signature(automation) != entry.get("files"):
            text = "The project has newer files. They are sent when you stop changing them for 2 minutes." \
                if automation.sync == "auto" else "The project has newer files. They are sent when you press Run now."
        else:
            text = "Ready. You can turn off this computer, but not the server."
    except (ValueError, OSError, RuntimeError) as exc:
        text = str(exc)
    _looked[automation.id] = (time.monotonic(), text)
    return text


def moving() -> bool:
    """Whether an automation still has to arrive on a server or leave it."""
    return bool(servers()) and {a.id: a.account for a in au.list_automations() if a.where == "server"} != sent_ids()


# ---------------------------------------------------- start, stop, results


def start(automation_id: str) -> None:
    """Send the newest files and start a run on the server."""
    sync(automation_id)
    _runner(au.get_automation(automation_id).account, "start", automation_id)
    fetch_results()


def _on_server(run: au.Run) -> Optional[str]:
    address, _, number = run.remote.removeprefix("ssh://").rpartition("/")
    return address if run.remote.startswith("ssh://") and _RUN_ID.fullmatch(number) else None


def stop(run_id: str) -> None:
    run = au.get_run(run_id)
    address = _on_server(run) if run else None
    if address:
        _runner(address, "stop", run_id)


def fetch_results() -> List[str]:
    """Bring runs from the servers into the local history. Returns finished run ids."""
    finished: List[str] = []
    for address in dict.fromkeys(sent_ids().values()):
        error, checked = "", 0.0
        with au._lock(".server-results", wait=0.0, stale=1800.0):
            try:
                reply = json.loads(_runner(address, "status"))
                checked = float(reply["checked"])
                for item in sorted(reply["runs"], key=lambda r: float(r["started_at"])):
                    if _import(address, item):
                        finished.append(item["id"])
            except cloud.CloudError as exc:
                error = str(exc)
            except (ValueError, KeyError, TypeError) as exc:
                error = f"The server gave an answer that makes no sense: {exc}"[:300]
        old = servers().get(address, {})
        if error or (float(old.get("checked") or 0) > 180) != (checked > 180):
            with au._lock(".servers", wait=30.0, stale=2400.0):
                state = load_state()
                if address in state.get("servers", {}):
                    state["servers"][address].update({"error": error, "failed_at": time.time()} if error else {"checked": checked})
                    _save_state(state)
    return finished


def _import(address: str, item: Dict[str, Any]) -> bool:
    run_id, automation = str(item["id"]), None
    if _RUN_ID.fullmatch(run_id) and _ID.fullmatch(str(item["automation"])):
        automation = au.get_automation(str(item["automation"]))
    if automation is None or automation.id not in (servers().get(address, {}).get("sent") or {}):
        return False
    known = au.get_run(run_id)
    if known is not None and (known.status != "running" or not known.remote):
        return False
    history = au.list_runs(automation.id)
    started = float(item["started_at"])
    if known is None and len(history) >= au._KEEP_RUNS and started < history[-1].started_at:
        return False  # Removed from the history before; it must not come back as new.
    run = known or au.Run(id=run_id, automation_id=automation.id, name=automation.name, started_at=started)
    run.remote = f"ssh://{address}/{run_id}"
    done = item["status"] != "running"
    if done:
        cloud._unpack_result(_runner(address, "get", run_id, timeout=900), run)
        run.finished_at = float(item.get("finished_at") or time.time())
    if known is None or done:
        with au._lock():
            au._save_run(run)
    if done:
        au.settle_run(run_id, run.status)
        au.tell_done(au.get_run(run_id) or run)
        au._prune_runs(automation.id)
    return done


_fetched_at = 0.0


def update() -> None:
    """Everything the open app does for the servers, in one background step."""
    global _fetched_at
    if not servers():
        return
    try:
        sync()
        if not _fetched_at or time.monotonic() - _fetched_at >= 60:
            _fetched_at = time.monotonic()
            fetch_results()
    except TimeoutError:
        pass  # Another window is doing it.
