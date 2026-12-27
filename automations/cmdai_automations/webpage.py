"""The Automations page of the web UI.

The web UI itself knows nothing about automations. It asks CMDAI CODE for the
files in ``page/`` and sends what the user does there to ``answer``.
"""

from __future__ import annotations

import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import automations as au
from . import background, cloud, servers
from .choices import INTERVALS, OLD_REPEAT, PROJECT, REPEAT, VALUE_HELP, WEEK, join_schedule, split_schedule

PAGE = Path(__file__).resolve().parent.parent / "page"
FILES = {"automations.js": "application/javascript", "automations.css": "text/css"}

_DIFF_LIMIT = 400_000
_EDITABLE = ("name", "prompt", "workdir", "provider", "model", "access", "apply", "notify")


def version() -> str:
    """Changes with the files, so the browser never uses old ones."""
    return str(max(int((PAGE / name).stat().st_mtime) for name in FILES))


def file(name: str) -> Optional[Tuple[str, bytes]]:
    """The type and content of one of the page's own files."""
    return (FILES[name], (PAGE / name).read_bytes()) if name in FILES else None


def answer(action: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """Do what the page asks for. Raises ValueError with a text for the user."""
    if action not in _ACTIONS:
        raise ValueError("Unknown action. Reload the page.")
    return _ACTIONS[action](data)


# ----------------------------------------------------------------- reading


def _automation(data: Dict[str, Any]) -> au.Automation:
    automation = au.get_automation(_id(data))
    if automation is None:
        raise ValueError("That automation no longer exists.")
    return automation


def _id(data: Dict[str, Any]) -> str:
    """An id becomes part of a path, so nothing else than an id may pass."""
    text = str(data.get("id") or "")
    if not text or len(text) > 80 or not text.replace("-", "").replace("_", "").isalnum():
        raise ValueError("That no longer exists.")
    return text


def _state(automation: au.Automation, run: Optional[au.Run]) -> str:
    if run is not None and run.status == "running":
        return "running"
    if run is not None and run.apply_state == "pending":
        return "review"
    return "on" if automation.enabled else "paused"


def _list(_data: Dict[str, Any]) -> Dict[str, Any]:
    runs = au.list_runs()
    latest: Dict[str, au.Run] = {}
    for run in runs:
        latest.setdefault(run.automation_id, run)
    items = []
    for a in au.list_automations():
        run = latest.get(a.id)
        items.append({
            "id": a.id, "name": a.name, "state": _state(a, run), "when": au.describe_schedule(a.schedule),
            "outlook": "Paused" if not a.enabled else au.outlook(a, background=True).split(",")[0],
            "started_at": run.started_at if run and run.status == "running" else 0,
            "last": f"Last run {au.format_when(run.started_at)}: {au.outcome_text(run)}"
                    if run and run.status != "running" else "" if run else "Not run yet",
        })
    return {"now": time.time(), "items": items}


def _choices(_data: Dict[str, Any]) -> Dict[str, Any]:
    """Everything the form offers, with the same words as in the terminal."""
    places = dict(au.connected_places())
    # These two connect one first.
    places["github"] = "Another GitHub account" if cloud.accounts() else "GitHub"
    places["server"] = "Another server" if servers.servers() else "Your own server"
    return {
        "repeat": REPEAT, "old_repeat": OLD_REPEAT, "week": WEEK, "every": INTERVALS, "project": PROJECT, "in_cloud": cloud.folders_there(), "access": au.ACCESS, "apply": au.APPLY,
        "where": places, "notes": VALUE_HELP, "when": split_schedule("daily 09:00"),
        "new_token": cloud.NEW_TOKEN_URL, "explorer": background.supported(), "home": str(Path.home()),
    }


def _problem(a: au.Automation) -> str:
    text = {"github": lambda: cloud.last_error(cloud.account_of(a)), "server": lambda: servers.last_error(a.account)}.get(a.where, str)()
    return f"{'GitHub' if a.where == 'github' else 'Your server'}: {text}" if text else ""


def _show(data: Dict[str, Any]) -> Dict[str, Any]:
    a = _automation(data)
    runs = au.list_runs(a.id)
    running = next((r for r in runs if r.status == "running"), None)
    waiting, last = au.pending_run(a.id), au.last_result(a.id)
    once_at = 0.0
    if a.schedule.startswith("once "):
        once_at = time.mktime(time.strptime(a.schedule[5:], "%Y-%m-%d %H:%M"))
    note = ""
    if running is None:
        if not a.enabled or not a.next_run_at or a.queued or a.where == "local" and not Path(a.workdir).is_dir():
            note = au.outlook(a, False, True)
        elif a.where == "local" and not background.enabled():
            note = "Starts only if CMDAI CODE is open then."
        elif a.where == "github":
            note = cloud.readiness(a)
        elif a.where == "server":
            note = servers.readiness(a)
    return {
        "now": time.time(), "id": a.id, "enabled": a.enabled, "when": au.describe_schedule(a.schedule), "note": note,
        "next_run_at": a.next_run_at if a.enabled else 0, "once_at": once_at if a.enabled else 0,
        "values": {**{key: getattr(a, key) for key in _EDITABLE}, "where": au.place_of(a), "when": split_schedule(a.schedule)},
        "place": au.place_label(au.place_of(a)), "problem": _problem(a),
        "running": {"id": running.id, "started_at": running.started_at} if running else None,
        "waiting": {"id": waiting.id, "files": len(waiting.changed_files)} if waiting else None,
        "last": {"id": last.id, "outcome": au.outcome_text(last), "report": last.report, "changes": last.changes,
                 "tests": last.check_output, "can_undo": last.apply_state == "applied" and not last.pull,
                 "pull": last.pull if last.pull.startswith("https://") else "", "web": last.remote if last.remote.startswith("https://") else ""} if last else None,
        "runs": [{"id": r.id, "when": au.format_when(r.started_at), "outcome": au.outcome_text(r),
                  "result": "Skipped" if r.status == "skipped" else f"{r.status.capitalize()}, {au.format_duration(r.seconds)}"}
                 for r in runs if r.status != "running"][:5],
    }


def _news(_data: Dict[str, Any]) -> Dict[str, Any]:
    """What finished while nobody looked."""
    return {"runs": [{"id": r.id, "automation": r.automation_id, "name": r.name, "when": au.format_when(r.started_at),
                      "took": au.format_duration(r.seconds), "outcome": au.outcome_text(r), "changes": r.changes,
                      "report": r.report} for r in au.unseen_runs()]}


def _seen(data: Dict[str, Any]) -> Dict[str, Any]:
    au.mark_seen([_id({"id": run_id}) for run_id in data.get("ids") or []])
    return {}


def _chat(data: Dict[str, Any]) -> Dict[str, Any]:
    run = au.get_run(_id(data))
    return {**au.chat(_id(data)), "automation": run.automation_id if run else ""}


def _changes(data: Dict[str, Any]) -> Dict[str, Any]:
    """The files of a run with their differences."""
    from cmdai.core.project_scope import compute_single_file_diff

    run = au.get_run(_id(data))
    if run is None:
        raise ValueError("That run no longer exists.")
    folder = au._run_dir(run.id)
    files: List[Dict[str, Any]] = []
    for item in run.changed_files:
        rel = item["path"]
        old, new = au._read(folder / "base" / rel) or b"", au._read(folder / "new" / rel) or b""
        shown: Dict[str, Any] = {"path": rel, "status": item["status"], "added": 0, "removed": 0, "diff": "", "message": ""}
        if b"\0" in old or b"\0" in new:
            shown["message"] = "This is not a text file, so its lines cannot be shown."
        else:
            diff = compute_single_file_diff(str(folder / "new" / rel), str(folder / "new"), old.decode("utf-8", "replace"))
            text = str(diff.get("diff_text") or "")
            shown.update(added=int(diff.get("added") or 0), removed=int(diff.get("deleted") or 0), diff=text[:_DIFF_LIMIT])
            if not text:
                shown["message"] = "Only an empty file or the line endings changed."
            elif len(text) > _DIFF_LIMIT:
                shown["message"] = "This file is very long, so only its beginning is shown."
        files.append(shown)
    return {"id": run.id, "automation": run.automation_id, "name": run.name, "waiting": run.apply_state == "pending",
            "repo": bool(run.project),
            "conflicts": run.conflicts, "outcome": au.outcome_text(run), "files": files}


# ---------------------------------------------------------------- changing


def _settings(data: Dict[str, Any]) -> Dict[str, Any]:
    """The form as settings of an automation. Other places are set only by ``send``."""
    values = {key: data[key] for key in _EDITABLE if key in data}
    values["notify"] = bool(values.get("notify", True))
    for key in ("name", "prompt", "workdir", "provider", "model"):
        if key in values:
            values[key] = str(values[key] or "").strip()
    values["name"] = " ".join(values.get("name", "").split())[:60] or " ".join(values.get("prompt", "").split())[:40]
    if not values.get("prompt"):
        raise ValueError("Describe what it should do.")
    if values.get("provider") == "orchestrator":
        raise ValueError("Automations use a single model. Choose one under AI model.")
    if not values.get("workdir") or not au.repo_of(values["workdir"])[0] and not Path(values["workdir"]).is_dir():
        raise ValueError("Choose the project.")
    try:
        values["schedule"] = join_schedule({**split_schedule("daily 09:00"), **dict(data.get("when") or {})})
    except (KeyError, TypeError) as exc:
        raise ValueError("Choose when it should run.") from exc
    if str(data.get("where")).startswith("github"):
        cloud.cron_for(values["schedule"])  # Refuses what GitHub cannot run.
    return values


def _in_future(schedule: str) -> None:
    if schedule.startswith("once ") and not au.next_run(schedule):
        raise ValueError("This date and time have passed. Choose a later one.")


def _create(data: Dict[str, Any]) -> Dict[str, Any]:
    values = _settings(data)
    _in_future(values["schedule"])
    return {"id": au.create_automation(**values).id}


def _save(data: Dict[str, Any]) -> Dict[str, Any]:
    a, values = _automation(data), _settings(data)
    if values["schedule"] != a.schedule:
        _in_future(values["schedule"])
    if data.get("where") == "local" or a.where == "server" and au.repo_of(values["workdir"])[0]:
        values["where"] = "local"  # From a server to GitHub it goes over this computer.
    before = asdict(a)
    changes = {key: value for key, value in values.items() if before[key] != value}
    if changes:
        au.update_automation(a.id, **changes)
        _tell_place(a)
    return {"id": a.id}


def _tell_place(automation: au.Automation) -> None:
    """Bring a change to GitHub or the server at once, when the automation is there."""
    if automation.where != "local":
        cloud.sync_in_background()


def _switch(enabled: bool) -> Callable[[Dict[str, Any]], Dict[str, Any]]:
    def change(data: Dict[str, Any]) -> Dict[str, Any]:
        a = _automation(data)
        au.update_automation(a.id, enabled=enabled)
        _tell_place(a)
        return {}
    return change


def _run(data: Dict[str, Any]) -> Dict[str, Any]:
    a = _automation(data)
    if a.where == "github":
        cloud.start(a.id)
    elif a.where == "server":
        servers.start(a.id)
    else:
        au.start_run(a.id)
    return {}


def _stop(data: Dict[str, Any]) -> Dict[str, Any]:
    for run in au.list_runs(_automation(data).id):
        if run.status == "running":
            (servers.stop if run.remote.startswith("ssh://") else cloud.stop if run.remote else au.stop_run)(run.id)
    return {}


def _delete(data: Dict[str, Any]) -> Dict[str, Any]:
    a = _automation(data)
    au.delete_automation(a.id)
    _tell_place(a)
    return {}


def _apply(data: Dict[str, Any]) -> Dict[str, Any]:
    conflict = str(data.get("conflict") or "")
    if conflict not in ("", "mine", "theirs"):
        raise ValueError("Choose whose lines to keep.")
    run = au.apply_run(_id(data), conflict=conflict)
    return {"conflicts": run.conflicts, "pull": run.pull}


def _reject(data: Dict[str, Any]) -> Dict[str, Any]:
    au.reject_run(_id(data))
    return {}


def _undo(data: Dict[str, Any]) -> Dict[str, Any]:
    au.undo_run(_id(data))
    return {}


def _improve(data: Dict[str, Any]) -> Dict[str, Any]:
    if not str(data.get("prompt") or "").strip():
        raise ValueError("First write what it should do, in your own words.")
    if not data.get("model") or data.get("provider") in (None, "", "orchestrator"):
        raise ValueError("Choose a single AI model first.")
    return au.improve_task(str(data.get("name") or ""), str(data["prompt"]), str(data.get("workdir") or ""),
                           str(data["provider"]), str(data["model"]))


def _background(data: Dict[str, Any]) -> Dict[str, Any]:
    if not background.supported():
        raise ValueError("On this computer automations start only while CMDAI CODE is open.")
    background.enable() if data.get("on") else background.disable()
    return {"on": background.enabled(refresh=True)}


# ------------------------------------------------------ GitHub and servers


def _part(_data: Dict[str, Any]) -> Dict[str, Any]:
    """What the settings show: the start in the background, the GitHub accounts and the servers."""
    return {"background": {"supported": background.supported(), "on": background.enabled(refresh=True)},
            "accounts": [{"login": login, "repo": account["repo"], "problem": str(account.get("error") or ""),
                          "automations": [a.name for a in cloud.using(login)]} for login, account in cloud.accounts().items()],
            "servers": [{"address": address, "problem": str(server.get("error") or ""),
                         "automations": [a.name for a in servers.using(address)]} for address, server in servers.servers().items()],
            "new_token": cloud.NEW_TOKEN_URL, "folder": str(au.root_dir()), "explorer": os.name == "nt"}


def _folder(_data: Dict[str, Any]) -> Dict[str, Any]:
    """Show the folder with the automations in the File Explorer."""
    if os.name != "nt":
        raise ValueError("The folder can't be opened on this computer.")
    au.root_dir().mkdir(parents=True, exist_ok=True)
    os.startfile(au.root_dir())
    return {}


def _disconnect(data: Dict[str, Any]) -> Dict[str, Any]:
    cloud.disconnect(str(data.get("login") or ""), move=data.get("move") is True, force=data.get("force") is True)
    return {}


def _connect(data: Dict[str, Any]) -> Dict[str, Any]:
    token = str(data.get("token") or "").strip()
    if not token:
        raise ValueError("Paste the access token of your GitHub account.")
    return {"repo": cloud.connect(token)}


def _server_key(_data: Dict[str, Any]) -> Dict[str, Any]:
    return {"line": servers.key_line()}


def _server_connect(data: Dict[str, Any]) -> Dict[str, Any]:
    return {"address": servers.connect(str(data.get("address") or ""))}


def _server_disconnect(data: Dict[str, Any]) -> Dict[str, Any]:
    servers.disconnect(str(data.get("address") or ""), move=data.get("move") is True, force=data.get("force") is True)
    return {}


def _repos(_data: Dict[str, Any]) -> Dict[str, Any]:
    return {"accounts": len(cloud.accounts()), "repos": cloud.repositories()}


def _branches(data: Dict[str, Any]) -> Dict[str, Any]:
    repo, _branch = au.repo_of(str(data.get("project") or ""))
    if not repo:
        raise ValueError("Choose the project.")
    return {"branches": cloud.branches(repo, str(data.get("account") or ""))}


def _preview(data: Dict[str, Any]) -> Dict[str, Any]:
    place, _, account = str(data.get("place") or "").partition(":")
    plan = (servers if place == "server" else cloud).preview(_automation(data).id, account)
    return {**plan, "files": plan["files"][:1000], "count": len(plan["files"]), "skipped": plan["skipped"][:1000]}


def _send(data: Dict[str, Any]) -> Dict[str, Any]:
    """The user saw the files of this folder and agreed."""
    a = _automation(data)
    if str(data.get("workdir") or "") != a.workdir:
        raise ValueError("The project folder changed meanwhile. Look at the files again.")
    place, _, account = str(data.get("place") or "").partition(":")
    (servers.move_to_server if place == "server" else cloud.move_to_github)(a.id, a.workdir, account)
    return {}


_ACTIONS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "list": _list, "choices": _choices, "show": _show, "news": _news, "seen": _seen, "chat": _chat, "changes": _changes,
    "create": _create, "save": _save, "pause": _switch(False), "resume": _switch(True), "run": _run, "stop": _stop,
    "delete": _delete, "apply": _apply, "reject": _reject, "undo": _undo, "improve": _improve,
    "background": _background, "part": _part, "connect": _connect, "disconnect": _disconnect, "folder": _folder,
    "server-key": _server_key, "server-connect": _server_connect, "server-disconnect": _server_disconnect,
    "repos": _repos, "branches": _branches, "preview": _preview, "send": _send,
}
