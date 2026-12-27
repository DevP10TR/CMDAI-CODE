"""The part of an automation that runs on the user's own server.

The server keeps its own small store and looks once a minute, through cron, whether
something is due. It is called over SSH by ``servers.py`` and answers on standard output.
Projects there are only copies: changes wait until the user's computer fetches them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
import time
from dataclasses import fields
from pathlib import Path
from typing import Any, Dict

from . import automations as au
from .cloud_runner import use_model


def _home() -> Path:
    return au.root_dir().parent


def _agent_file(automation_id: str) -> Path:
    return _home() / "agents" / f"{automation_id}.json"


def _spawn(run_id: str) -> None:
    au._spawn(run_id, "import sys; from cmdai_automations.server_runner import work; work(sys.argv[1])")


def tick() -> None:
    for run_id in au.tick(spawn=False):
        _spawn(run_id)
    au._write_json(_home() / "tick.json", {"at": time.time()})


def work(run_id: str) -> None:
    run = au.get_run(run_id)
    if run is None:
        return
    use_model(json.loads(_agent_file(run.automation_id).read_text(encoding="utf-8")))
    sent = _home() / "projects" / run.automation_id
    au._update_run(run_id, files_at=run.files_at or sent.stat().st_mtime)
    au.execute_run(run_id, apply=False)


def _wait_for_copy(automation_id: str) -> None:
    """A run that just started may still be copying the project."""
    for _ in range(60):
        busy = [r for r in au.list_runs(automation_id) if r.status == "running"]
        if all((au._run_dir(r.id) / "start.json").exists() for r in busy):
            return
        time.sleep(1)


def put() -> None:
    """Take over an automation: its settings, and its project when that changed."""
    incoming = _home() / f"incoming-{os.getpid()}"
    au._rmtree(incoming)
    incoming.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as tar:
            tar.extractall(incoming, filter="tar")
        data: Dict[str, Any] = json.loads((incoming / "automation.json").read_text(encoding="utf-8"))
        known = {f.name for f in fields(au.Automation)}
        settings = {k: v for k, v in data["settings"].items() if k in known}
        automation_id, folder = settings["id"], data["settings"]["folder"]
        place = _home() / "projects" / automation_id
        if data["files"]:
            fresh = incoming / "project"
            project = fresh / folder
            project.mkdir(parents=True, exist_ok=True)
            # As a repository, files are found the same way as on the user's computer.
            subprocess.run(["git", "init", "-q", str(project)], check=True)
            (project / ".git/info/attributes").write_text("* -text -filter -ident -working-tree-encoding\n")
            subprocess.run(["git", "-C", str(project), "add", "-A", "-f"], check=True)
            _wait_for_copy(automation_id)
            place.parent.mkdir(exist_ok=True)
            au._rmtree(place)
            os.replace(fresh, place)
            os.utime(place)
        _agent_file(automation_id).parent.mkdir(exist_ok=True)
        au._write_json(_agent_file(automation_id), data["model"])
        # Changes are saved, tested and offered on the user's computer.
        automation = au.Automation(**{**settings, "workdir": str(place / folder), "where": "local"})
        with au._lock():
            old = au.get_automation(automation_id)
            if old and (old.schedule, old.enabled) == (automation.schedule, automation.enabled):
                automation.next_run_at, automation.queued = old.next_run_at, old.queued
            else:
                automation.next_run_at = au.next_run(automation.schedule)
            au._save_automation(automation)
        for run_id in data["settled"]:
            if (au._run_dir(run_id) / "run.json").exists():
                au._update_run(run_id, apply_state="superseded")
    finally:
        au._rmtree(incoming)


def status() -> None:
    try:
        seen = json.loads((_home() / "tick.json").read_text(encoding="utf-8"))["at"]
    except (OSError, ValueError, KeyError):
        seen = 0
    print(json.dumps({"checked": time.time() - seen, "runs": [
        {"id": r.id, "automation": r.automation_id, "status": r.status, "started_at": r.started_at, "finished_at": r.finished_at}
        for r in au.list_runs()]}))


def get(run_id: str) -> None:
    folder = au._run_dir(run_id)
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz") as tar:
        for name in ("run.json", "chat.json", "base", "new"):
            if (folder / name).exists():
                tar.add(folder / name, arcname=name)


def start(automation_id: str) -> None:
    _spawn(au.start_run(automation_id, spawn=False).id)


def stop(run_id: str) -> None:
    au.stop_run(run_id)


def remove(automation_id: str) -> None:
    """Forget an automation. A run that is still working ends first."""
    (au.root_dir() / "items" / f"{automation_id}.json").unlink(missing_ok=True)
    for run in au.list_runs(automation_id):
        if run.status == "running":
            au.stop_run(run.id)
    for _ in range(20):
        if not any(r.status == "running" and au.is_alive(r) for r in au.list_runs(automation_id)):
            break
        time.sleep(1)
    for run in au.list_runs(automation_id):
        au._rmtree(au._run_dir(run.id))
    au._rmtree(_home() / "projects" / automation_id)
    _agent_file(automation_id).unlink(missing_ok=True)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        {"tick": tick, "put": put, "status": status, "get": get, "start": start, "stop": stop,
         "remove": remove}[sys.argv[1]](*sys.argv[2:])
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"CMDAI: {exc}")
