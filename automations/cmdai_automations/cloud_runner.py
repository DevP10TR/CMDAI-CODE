"""The part of an automation that runs on GitHub's machine.

``prepare`` has the repository token and collects what the run needs.
``run`` has the model key instead and never sees the token.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any, List

from . import automations as au

# GitHub ends a job after six hours. Stop early enough to finish a long step
# and store the state for the next machine.
_SESSION_SECONDS = 5.25 * 3600


def _temp() -> Path:
    return Path(os.environ["RUNNER_TEMP"])


def _gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout


def _settings() -> Any:
    name = os.environ["AUTOMATION"]
    return json.loads((_temp() / "box" / "automations" / f"{name}.json").read_text(encoding="utf-8"))


def _download(session: str, artifact: str, target: Path) -> bool:
    done = subprocess.run(["gh", "run", "download", session, "-R", os.environ["GITHUB_REPOSITORY"],
                           "-n", artifact, "-D", str(target)], capture_output=True)
    return done.returncode == 0 and (target / "run.tgz").is_file()


def _extract(archive: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter="tar")


def prepare() -> None:
    data = _settings()
    settled = {str(n) for n in data.pop("settled")}
    data.pop("address")
    repository = data.pop("project", None)
    automation = au.Automation(workdir=str(_temp() / "project" / data.pop("folder")), **data)
    Path(automation.workdir).mkdir(exist_ok=True)  # Git keeps no empty folders.
    au._save_automation(automation)

    resume = os.environ.get("RESUME", "")
    if resume:
        previous = os.environ.get("PREVIOUS", "")
        if not (resume.isdigit() and previous.isdigit()):
            raise SystemExit("Unknown run to continue.")
        if not _download(previous, "state", _temp() / "state"):
            raise SystemExit("The saved state could not be loaded.")
        _extract(_temp() / "state" / "run.tgz", au._run_dir(f"gh-{resume}"))
        return

    source = au.repo_url(repository["repo"], repository["branch"]) if repository else ""
    if automation.access != "read":
        _load_waiting(automation, settled, source)
    changed = subprocess.run(["git", "log", "-1", "--format=%ct"], cwd=automation.workdir, check=True,
                             capture_output=True, text=True).stdout
    au._save_run(au.Run(id=f"gh-{os.environ['GITHUB_RUN_ID']}", automation_id=automation.id, name=automation.name,
                        files_at=float(changed), project=source,
                        commit=_commit(automation.workdir) if source else ""))


def _commit(folder: str) -> str:
    """What the changes are based on. The pull request needs it."""
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


def _load_waiting(automation: au.Automation, settled: set, project: str) -> None:
    """Fetch the newest changes nobody has decided about, to build on them."""
    listed = json.loads(_gh("api", f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/"
                                   f"{automation.id}.yml/runs?status=completed&per_page=30"))
    for item in listed["workflow_runs"]:
        number = str(item["display_title"])
        if number in settled:
            return
        target = _temp() / "waiting" / number
        if not number.isdigit() or not _download(str(item["id"]), "result", target):
            continue
        folder = au._run_dir(f"gh-{number}")
        _extract(target / "run.tgz", folder)
        run = au.get_run(f"gh-{number}")
        if run is not None and run.changed_files and run.project == project:
            return
        au._rmtree(folder)


def _pack(folder: Path, names: List[str]) -> None:
    out = _temp() / "out"
    out.mkdir(exist_ok=True)
    with tarfile.open(out / "run.tgz", "w:gz") as tar:
        for name in names:
            if (folder / name).exists():
                tar.add(folder / name, arcname=name)


def use_model(data: Any) -> None:
    """Give the agent the provider, model, address and key it was sent with."""
    from cmdai.core.settings import get_settings

    provider = str(data["provider"])
    settings = get_settings()
    settings.config["api_keys"] = {provider: data["key"]}
    if data.get("address"):
        settings.config["custom_providers"] = {provider: {
            "id": provider, "name": provider, "base_url": data["address"], "default_models": [data["model"]]}}
        settings.config["provider_urls"] = {provider: data["address"]}
        from cmdai.core.providers import load_custom_providers
        load_custom_providers()


def run(pause_after: float = _SESSION_SECONDS) -> None:
    # Out of the environment, or every command the agent starts would inherit the key.
    use_model({**_settings(), "key": os.environ.pop("CMDAI_CLOUD_KEY", "")})
    run_id = f"gh-{os.environ.get('RESUME') or os.environ['GITHUB_RUN_ID']}"
    folder = au._run_dir(run_id)
    result = au.execute_run(run_id, apply=False, pause_after=pause_after)
    paused = result.status == "running"
    if paused:
        _pack(folder, ["run.json", "start.json", "messages.json", "work"])
    else:
        _pack(folder, ["run.json", "chat.json", "base", "new"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write(f"paused={'true' if paused else 'false'}\n")
    print("Paused, continuing in a new session." if paused
          else f"{result.status}: {re.sub(r'[^ -~]', '?', au.outcome_text(result))}")
    print(f"Finished at {time.strftime('%H:%M:%S')} UTC")


if __name__ == "__main__":
    {"prepare": prepare, "run": run}[sys.argv[1]]()
