"""Scheduled agent runs (`/automations`).

An automation is a prompt, a schedule and its own settings. A run never works
in the project folder: it gets a private copy, and what the agent changed there
comes back as a set of files that is applied, reviewed or rejected.

Everything lives in one folder per user, so that several open CMDAI CODE
windows see the same automations:

    <root>/items/<id>.json          one automation
    <root>/runs/<run id>/run.json   one run
    <root>/runs/<run id>/base|new   changed files, before and after
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from cmdai.core.scheduler import compute_next_cron_run, is_valid_cron, parse_interval_seconds

# ---------------------------------------------------------------- settings

ACCESS = {
    "read": "Only look and report",
    "edit": "Change files",
    "full": "Change files and run commands",
}
APPLY = {
    "ask": "Ask me first",
    "tests": "Save if tests pass",
    "auto": "Save right away",
}
CONFLICT = {
    "ask": "Ask me",
    "mine": "Keep my version",
    "theirs": "Use the agent's version",
}
FILES = {
    "latest": "My current files",
    "commit": "Last Git commit",
}
SYNC = {
    "auto": "Automatically",
    "manual": "Only when I send them",
}
MISSED = {
    "once": "Run when I open the app",
    "skip": "Skip that run",
}

_READ_TOOLS = ["read", "ls", "glob", "search", "code_search", "git_status", "git_diff", "bugs", "web", "todo"]
_EDIT_TOOLS = _READ_TOOLS + ["write", "edit", "multi_edit"]
# Nobody is there to answer, and nested schedules or agents would outlive the run.
_NEVER_TOOLS = ["schedule", "subagent", "memory", "enter_plan_mode", "exit_plan_mode"]

_PRIVATE_DIRS = {".cmdaicode", ".cmdai", ".cmdai_code_project"}
_MAX_FILE_BYTES = 100 * 1024 * 1024
_MISSED_AFTER = 600.0
_KEEP_RUNS = 50
_CHANGES_MARKER = "WHAT CHANGED:"


def connected_places() -> List[Tuple[str, str]]:
    """Places a run can happen, in the order the picker shows them."""
    places = [("local", "This computer")]
    from .cloud import connected_repo
    repo = connected_repo()
    if repo:
        places.append(("github", f"GitHub ({repo})"))
    return places


def place_label(where: str) -> str:
    return dict(connected_places()).get(where, "GitHub (not connected)" if where == "github" else where)


@dataclass
class Automation:
    id: str
    name: str
    prompt: str
    workdir: str
    schedule: str = "manual"
    enabled: bool = True
    where: str = "local"
    provider: str = ""
    model: str = ""
    access: str = "full"
    apply: str = "ask"
    conflict: str = "ask"
    files: str = "latest"
    missed: str = "once"
    sync: str = "auto"
    check: str = ""
    max_minutes: int = 0
    notify: bool = True
    next_run_at: float = 0.0
    queued: bool = False  # its time came while the previous run was still working
    created_at: float = field(default_factory=time.time)

    @property
    def chat_id(self) -> str:
        return f"automation_{self.id}"


@dataclass
class Run:
    id: str
    automation_id: str
    name: str = ""
    status: str = "running"  # running | done | failed | stopped | skipped
    reason: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    pid: int = 0
    pid_started: float = 0.0
    attempts: int = 0
    report: str = ""
    changes: List[str] = field(default_factory=list)
    steps: List[str] = field(default_factory=list)
    changed_files: List[Dict[str, str]] = field(default_factory=list)
    # none | pending | applied | rejected | superseded | undone
    apply_state: str = "none"
    conflicts: List[str] = field(default_factory=list)
    check_output: str = ""
    seen: bool = False
    in_chat: bool = False
    remote: str = ""  # web address of a run on GitHub
    checks_ok: bool = False
    files_at: float = 0.0  # when the project copy on GitHub last changed

    @property
    def seconds(self) -> float:
        return max(0.0, (self.finished_at or time.time()) - self.started_at)


# ---------------------------------------------------------------- schedule

_DAYS = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
_DAYS.update({"sunday": 0, "monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4, "friday": 5, "saturday": 6})
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
SCHEDULE_HELP = "manual · hourly · every 30m · daily 08:00 · weekdays 08:00 · mon,thu 08:00 · monthly 1 08:00 · "\
                "once 2027-01-31 08:00 · cron"


def _schedule_parts(text: str) -> Tuple[str, str, float]:
    """Return ``(normalized text, cron, interval seconds)`` or raise ValueError."""
    raw = " ".join(str(text or "").strip().lower().split())
    if raw in ("", "manual"):
        return "manual", "", 0.0
    if raw == "hourly":
        return raw, "0 * * * *", 0.0
    if raw.startswith("every "):
        seconds = parse_interval_seconds(raw[6:])
        if seconds is None or seconds < 60:
            raise ValueError("Use at least one minute, e.g. every 30m")
        return raw, "", seconds
    if is_valid_cron(raw):
        return raw, raw, 0.0
    words = raw.split()
    match = _TIME_RE.match(words[-1])
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        clock = f"{hour:02d}:{minute:02d}"
        head = words[:-1]
        if head == ["daily"]:
            return f"daily {clock}", f"{minute} {hour} * * *", 0.0
        if head == ["weekdays"]:
            return f"weekdays {clock}", f"{minute} {hour} * * 1-5", 0.0
        if len(head) == 2 and head[0] == "monthly" and head[1].isdigit() and 1 <= int(head[1]) <= 31:
            return f"monthly {int(head[1])} {clock}", f"{minute} {hour} {int(head[1])} * *", 0.0
        if len(head) == 2 and head[0] == "once":
            try:
                day = datetime.strptime(head[1], "%Y-%m-%d")
            except ValueError:
                raise ValueError(f"Not a date: {head[1]}. Use e.g. once 2027-01-31 08:00") from None
            # Cron has no year; next_run and the GitHub workflow look at it.
            return f"once {day:%Y-%m-%d} {clock}", f"{minute} {hour} {day.day} {day.month} *", 0.0
        days = [d.strip() for d in " ".join(head).split(",")]
        if head and all(d in _DAYS for d in days):
            nums = ",".join(str(n) for n in sorted({_DAYS[d] for d in days}))
            return f"{','.join(d[:3] for d in days)} {clock}", f"{minute} {hour} * * {nums}", 0.0
    raise ValueError(f"Not a schedule: {text}. Try: {SCHEDULE_HELP}")


def normalize_schedule(text: str) -> str:
    return _schedule_parts(text)[0]


def next_run(schedule: str, now: Optional[float] = None) -> float:
    """Next start as a timestamp; 0 when it only starts by hand or its date has passed."""
    current = time.time() if now is None else now
    text, cron, interval = _schedule_parts(schedule)
    if text.startswith("once "):
        start = datetime.strptime(text, "once %Y-%m-%d %H:%M").timestamp()
        return start if start > current else 0.0
    if cron:
        return compute_next_cron_run(cron, current)
    return current + interval if interval else 0.0


_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December")


def long_date(iso: str) -> str:
    day = datetime.strptime(iso, "%Y-%m-%d")
    return f"{_DAY_NAMES[day.weekday()]}, {day.day} {_MONTH_NAMES[day.month - 1]} {day.year}"


def describe_schedule(schedule: str) -> str:
    """The schedule as a plain sentence."""
    text, cron, _ = _schedule_parts(schedule)
    words = text.split()
    if text == "manual":
        return "Only when you start it"
    if text == cron:
        return f"On the cron schedule {cron}"
    if words[0] == "hourly":
        return "Every hour"
    if words[0] == "every":
        return " ".join(["Every", *words[1:]])
    if words[0] == "once":
        return f"Once, on {long_date(words[1])} at {words[2]}"
    if words[0] == "monthly":
        return f"On day {words[1]} of every month at {words[2]}"
    names = {"daily": "Every day", "weekdays": "Monday to Friday"}
    days = ", ".join(name for name in _DAY_NAMES if name[:3].lower() in words[0].split(","))
    return f"{names.get(words[0]) or f'Every {days}'} at {words[1]}"


# ------------------------------------------------------------------- store


def root_dir() -> Path:
    override = os.environ.get("CMDAI_AUTOMATIONS_DIR", "").strip()
    return Path(override) if override else Path.home() / ".cmdai" / "automations"


def _run_dir(run_id: str) -> Path:
    return root_dir() / "runs" / run_id


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".cmdai-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if path.exists():
            shutil.copymode(str(path), tmp)
        else:
            # mkstemp files are private to the user; project files should not be.
            os.chmod(tmp, 0o644)
        for attempt in range(10):
            try:
                os.replace(tmp, str(path))
                return
            except PermissionError:
                # Windows refuses while another process has the file open.
                if attempt == 9:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    _write_bytes(path, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def _load(path: Path, cls: Any) -> Any:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _owner_gone(path: Path) -> bool:
    """Whether the process that took the lock was closed in the middle."""
    import psutil

    owner = path.read_text().strip()
    return owner.isdigit() and not psutil.pid_exists(int(owner))


@contextmanager
def _lock(name: str = ".lock", wait: float = 10.0, stale: float = 30.0) -> Iterator[None]:
    """One writer at a time across every CMDAI CODE process."""
    path = root_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        try:
            handle = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(handle, str(os.getpid()).encode())
            os.close(handle)
            break
        except (FileExistsError, PermissionError):
            try:
                if time.time() - path.stat().st_mtime > stale or _owner_gone(path):
                    path.unlink()
                    continue
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise TimeoutError("Automations are locked by another process.")
            time.sleep(0.02)
    try:
        yield
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def list_automations() -> List[Automation]:
    items = [_load(p, Automation) for p in (root_dir() / "items").glob("*.json")]
    return sorted((a for a in items if a), key=lambda a: a.created_at)


def get_automation(automation_id: str) -> Optional[Automation]:
    return _load(root_dir() / "items" / f"{automation_id}.json", Automation)


def _save_automation(automation: Automation) -> None:
    _write_json(root_dir() / "items" / f"{automation.id}.json", asdict(automation))


def create_automation(name: str, prompt: str, workdir: str, schedule: str = "manual", **options: Any) -> Automation:
    if not str(prompt or "").strip():
        raise ValueError("Describe what the automation should do.")
    if not os.path.isdir(workdir):
        raise ValueError(f"Folder not found: {workdir}")
    text = normalize_schedule(schedule)
    automation = Automation(
        id=uuid.uuid4().hex[:8],
        name=" ".join(str(name or "").split())[:60] or " ".join(prompt.split())[:40],
        prompt=prompt.strip(),
        workdir=os.path.abspath(workdir),
        schedule=text,
        next_run_at=next_run(text),
    )
    _check_options(options)
    for key, value in options.items():
        setattr(automation, key, value)
    with _lock():
        _save_automation(automation)
    return automation


def _check_options(options: Dict[str, Any]) -> None:
    allowed = {f.name for f in fields(Automation)} - {"id", "created_at", "next_run_at", "queued"}
    choices = {"access": ACCESS, "apply": APPLY, "conflict": CONFLICT, "files": FILES,
               "missed": MISSED, "sync": SYNC, "where": dict(connected_places())}
    for key, value in options.items():
        if key not in allowed:
            raise ValueError(f"Unknown setting: {key}")
        if key in choices and value not in choices[key]:
            raise ValueError(f"Unknown value for {key}: {value}")


def update_automation(automation_id: str, **changes: Any) -> Automation:
    _check_options(changes)
    with _lock():
        automation = get_automation(automation_id)
        if automation is None:
            raise ValueError("That automation no longer exists.")
        if "schedule" in changes:
            changes["schedule"] = normalize_schedule(changes["schedule"])
        before = automation.where
        for key, value in changes.items():
            setattr(automation, key, value)
        if automation.where == "github":
            from .cloud import cron_for
            cron_for(automation.schedule)  # Refuses what GitHub cannot run.
        moved = changes.get("where", before) != before
        if moved:
            automation.queued = False
        if "schedule" in changes or changes.get("enabled") or moved:
            automation.next_run_at = next_run(automation.schedule)
        if not automation.enabled:
            automation.queued = False
        _save_automation(automation)
    return automation


def delete_automation(automation_id: str) -> None:
    for run in list_runs(automation_id):
        if run.status == "running":
            raise ValueError("Stop the current run first.")
    with _lock():
        for run in list_runs(automation_id):
            _rmtree(_run_dir(run.id))
        (root_dir() / "items" / f"{automation_id}.json").unlink(missing_ok=True)


def list_runs(automation_id: str = "") -> List[Run]:
    """Runs, newest first."""
    runs = [_load(p, Run) for p in (root_dir() / "runs").glob("*/run.json")]
    return sorted(
        (r for r in runs if r and (not automation_id or r.automation_id == automation_id)),
        key=lambda r: r.started_at, reverse=True,
    )


def get_run(run_id: str) -> Optional[Run]:
    return _load(_run_dir(run_id) / "run.json", Run)


def _save_run(run: Run) -> None:
    _write_json(_run_dir(run.id) / "run.json", asdict(run))


def _update_run(run_id: str, **changes: Any) -> Optional[Run]:
    with _lock():
        run = get_run(run_id)
        if run is None:
            return None
        for key, value in changes.items():
            setattr(run, key, value)
        _save_run(run)
        return run


def unseen_runs() -> List[Run]:
    """Finished runs the user has not been told about, newest first."""
    wanted = {a.id for a in list_automations() if a.notify}
    return [r for r in list_runs() if r.status != "running" and not r.seen and r.automation_id in wanted]


def mark_seen(run_ids: List[str]) -> None:
    for run_id in run_ids:
        _update_run(run_id, seen=True)


def pending_run(automation_id: str) -> Optional[Run]:
    return next((r for r in list_runs(automation_id) if r.apply_state == "pending"), None)


def _rmtree(path: Path) -> None:
    def _writable(func: Callable[..., Any], target: str, _exc: Any) -> None:
        # Git marks its object files read-only, which stops Windows deleting them.
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass

    if path.exists():
        shutil.rmtree(str(path), onerror=_writable)


# ---------------------------------------------------------------- the copy


def _git(args: List[str], cwd: Path, check: bool = True) -> bytes:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["git", "-c", "safe.directory=*", *args], cwd=str(cwd),
            stdin=subprocess.DEVNULL, capture_output=True, timeout=300, creationflags=flags,
        )
    except FileNotFoundError:
        raise RuntimeError("Automations need Git. Install it from https://git-scm.com") from None
    if check and proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip()[:500] or f"git {args[0]} failed")
    return proc.stdout if proc.returncode == 0 else b""


def _is_private(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1].lower()
    if any(p.lower() in _PRIVATE_DIRS or p.lower() == ".git" for p in parts):
        return True
    return name == ".env" or (name.startswith(".env.") and not name.endswith((".example", ".sample", ".template")))


def _project_files(project: Path) -> List[str]:
    if _git(["rev-parse", "--is-inside-work-tree"], project, check=False).strip() == b"true":
        listed = _git(["ls-files", "-co", "--exclude-standard", "-z"], project)
        names = [n for n in listed.decode("utf-8", "surrogateescape").split("\0") if n]
    else:
        from cmdai.core.checkpoints import _IGNORED_DIRS
        names = []
        for base, dirs, files in os.walk(project):
            dirs[:] = [d for d in dirs if d.lower() not in _IGNORED_DIRS]
            names += [os.path.relpath(os.path.join(base, f), project).replace("\\", "/") for f in files]
    return [n for n in dict.fromkeys(names) if not _is_private(n)]


def _extract_commit(project: Path, work: Path) -> None:
    archive = _git(["archive", "--format=tar", "HEAD"], project)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        members = [m for m in tar.getmembers() if m.isfile() and not _is_private(m.name)]
        tar.extractall(str(work), members=members, filter="data")


def _copy_project(project: Path, work: Path, files: str) -> str:
    """Fill ``work`` with the project and return the commit marking its start."""
    work.mkdir(parents=True, exist_ok=True)
    if files == "commit":
        _extract_commit(project, work)
    else:
        for rel in _project_files(project):
            source = project / rel
            if source.is_symlink() or not source.is_file() or source.stat().st_size > _MAX_FILE_BYTES:
                continue
            target = work / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(source), str(target))

    _git(["init", "-q"], work)
    # Bytes must survive unchanged, whatever the user's Git does to line endings.
    for key, value in (("core.autocrlf", "false"), ("core.hooksPath", os.devnull), ("core.longpaths", "true"),
                       ("commit.gpgsign", "false"), ("user.name", "CMDAI CODE"), ("user.email", "cmdai@local")):
        _git(["config", key, value], work)
    info = work / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("* -text -filter\n", encoding="utf-8")
    (info / "exclude").write_text("".join(f"{d}/\n" for d in sorted(_PRIVATE_DIRS)), encoding="utf-8")
    _git(["add", "-A", "-f"], work)
    _git(["commit", "-q", "--allow-empty", "-m", "Project before the automation"], work)
    return _git(["rev-parse", "HEAD"], work).decode().strip()


def _collect_changes(work: Path, base: str, run_id: str) -> List[Dict[str, str]]:
    """Store every changed file, before and after, next to the run."""
    _git(["add", "-A"], work)
    raw = _git(["diff", "--cached", "--no-renames", "--name-status", "-z", base], work)
    items = raw.decode("utf-8", "surrogateescape").split("\0")
    out: List[Dict[str, str]] = []
    folder = _run_dir(run_id)
    for name in ("base", "new"):
        _rmtree(folder / name)
    for status, rel in zip(items[0::2], items[1::2]):
        if _is_private(rel) or (work / rel).is_symlink():
            continue
        if status != "A":
            _write_bytes(folder / "base" / rel, _git(["cat-file", "blob", f"{base}:{rel}"], work))
        if status != "D":
            _write_bytes(folder / "new" / rel, (work / rel).read_bytes())
        out.append({"path": rel, "status": status[:1]})
    return out


# ------------------------------------------------------------------- apply


def _read(path: Path) -> Optional[bytes]:
    return path.read_bytes() if path.is_file() else None


def _merge(mine: bytes, base: bytes, theirs: bytes) -> Optional[bytes]:
    """Three-way merge; None when both sides changed the same lines."""
    if b"\0" in mine or b"\0" in base or b"\0" in theirs:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        names = []
        for name, data in (("mine", mine), ("base", base), ("theirs", theirs)):
            (Path(tmp) / name).write_bytes(data)
            names.append(name)
        proc = subprocess.run(
            ["git", "merge-file", "-p", *names], cwd=tmp, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    return proc.stdout if proc.returncode == 0 else None


def _plan_apply(run: Run, target: Path, conflict: str) -> Tuple[List[Tuple[str, Optional[bytes]]], List[str]]:
    """What to write into ``target``, and the files that need a decision."""
    folder = _run_dir(run.id)
    root = target.resolve()
    writes: List[Tuple[str, Optional[bytes]]] = []
    conflicts: List[str] = []
    for item in run.changed_files:
        rel = item["path"]
        path = target / rel
        if path.is_symlink() or root not in path.resolve().parents:
            conflicts.append(rel)
            continue
        base, new, current = _read(folder / "base" / rel), _read(folder / "new" / rel), _read(path)
        if current == new:
            continue
        if current == base:
            writes.append((rel, new))
            continue
        merged = None
        if current is not None and base is not None and new is not None:
            merged = _merge(current, base, new)
        if merged is not None:
            writes.append((rel, merged))
        elif conflict == "theirs":
            writes.append((rel, new))
        elif conflict != "mine":
            conflicts.append(rel)
    return writes, conflicts


def _put(path: Path, data: Optional[bytes]) -> None:
    if data is None:
        path.unlink(missing_ok=True)
    else:
        _write_bytes(path, data)


def apply_run(run_id: str, conflict: str = "") -> Run:
    """Bring a run's changes into the project.

    Nothing is written while a conflict is undecided. Every replaced file is
    kept first, so `undo_run` can put it back.
    """
    run = get_run(run_id)
    automation = get_automation(run.automation_id) if run else None
    if run is None or automation is None:
        raise ValueError("That run no longer exists.")
    if run.apply_state != "pending":
        raise ValueError("This run has no changes waiting.")
    project = Path(automation.workdir)
    if not project.is_dir():
        raise ValueError(f"Folder not found: {project}")
    writes, conflicts = _plan_apply(run, project, conflict or automation.conflict)
    if conflicts:
        return _update_run(run_id, conflicts=conflicts) or run

    backup = _run_dir(run_id) / "backup"
    _rmtree(backup)
    before = [(rel, _read(project / rel), data) for rel, data in writes]
    for rel, old, _new in before:
        if old is not None:
            _write_bytes(backup / "old" / rel, old)
    for rel, _old, new in before:
        if new is not None:
            _write_bytes(backup / "written" / rel, new)
    _write_json(backup / "files.json", {"files": [rel for rel, _o, _n in before]})
    done: List[Tuple[str, Optional[bytes]]] = []
    try:
        for rel, old, new in before:
            done.append((rel, old))
            _put(project / rel, new)
    except OSError as exc:
        for rel, old in reversed(done):
            try:
                _put(project / rel, old)
            except OSError:
                pass
        raise ValueError(f"Could not write the changes, nothing was applied: {exc}") from exc
    return _update_run(run_id, apply_state="applied", conflicts=[]) or run


def undo_run(run_id: str) -> Run:
    """Put back the files an applied run replaced, unless they were edited since."""
    run = get_run(run_id)
    automation = get_automation(run.automation_id) if run else None
    if run is None or automation is None or run.apply_state != "applied":
        raise ValueError("There is nothing to undo.")
    project, backup = Path(automation.workdir), _run_dir(run_id) / "backup"
    names = json.loads((backup / "files.json").read_text(encoding="utf-8"))["files"]
    edited = [rel for rel in names if _read(project / rel) != _read(backup / "written" / rel)]
    if edited:
        raise ValueError(f"Changed since then: {', '.join(edited[:3])}. Nothing was undone.")
    for rel in names:
        _put(project / rel, _read(backup / "old" / rel))
    return _update_run(run_id, apply_state="undone") or run


def reject_run(run_id: str) -> Run:
    run = get_run(run_id)
    if run is None or run.apply_state != "pending":
        raise ValueError("This run has no changes waiting.")
    return _update_run(run_id, apply_state="rejected", conflicts=[]) or run


def run_diff(run: Run) -> Dict[str, str]:
    """Unified diff per changed file."""
    import difflib

    folder = _run_dir(run.id)
    out: Dict[str, str] = {}
    for item in run.changed_files:
        rel = item["path"]
        old, new = _read(folder / "base" / rel) or b"", _read(folder / "new" / rel) or b""
        if b"\0" in old or b"\0" in new:
            out[rel] = "(binary file)"
            continue
        out[rel] = "\n".join(difflib.unified_diff(
            old.decode("utf-8", "replace").splitlines(), new.decode("utf-8", "replace").splitlines(),
            f"a/{rel}", f"b/{rel}", lineterm="",
        ))
    return out


# --------------------------------------------------------------------- run


def _task_prompt(automation: Automation) -> str:
    rights = {
        "read": "You may only read. Do not try to change anything; the report is the result.",
        "edit": "You may read and edit files, but not run commands.",
        "full": "You may read and edit files and run commands.",
    }[automation.access]
    return (
        f"{automation.prompt}\n\n"
        "---\n"
        "This is a scheduled automation. Nobody is watching, so do not ask questions: "
        "make a sensible choice and mention it in the report.\n"
        f"You work in a private copy of the project. {rights} Stay inside the current folder. "
        "Do not commit; your file changes are collected automatically.\n"
        "Finish with a short report in the language of the task above. End it with the line "
        f"{_CHANGES_MARKER} followed by one to six short bullet points in plain language saying what "
        "changed for the user (or what you found, if nothing changed)."
    )


def split_report(text: str) -> Tuple[str, List[str]]:
    """Separate the report from its closing list of changes."""
    body = str(text or "").strip()
    found = list(re.finditer(r"(?im)^[#*\s]*what changed:?[*\s]*", body))
    if not found:
        return body, []
    tail = body[found[-1].end():]
    lines = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip() for line in tail.splitlines()]
    return body[:found[-1].start()].rstrip(), [line for line in lines if line][:6]


def _set_running(run_id: str) -> None:
    import psutil

    me = psutil.Process()
    _update_run(run_id, pid=me.pid, pid_started=me.create_time())


class _Paused(Exception):
    """The machine's time is up; the saved state continues elsewhere."""


def execute_run(run_id: str, completion_fn: Optional[Callable[..., Tuple[str, str]]] = None,
                apply: bool = True, pause_after: float = 0.0) -> Run:
    """Do one run from copy to result. Called in its own process.

    On GitHub ``apply`` is off, because the project there is only a copy, and
    ``pause_after`` ends the session in time to hand it to the next machine:
    the run then stays "running" and keeps everything it needs to continue.
    """
    run = get_run(run_id)
    automation = get_automation(run.automation_id) if run else None
    if run is None or automation is None:
        raise ValueError("That run no longer exists.")
    _set_running(run_id)
    folder = _run_dir(run_id)
    work = folder / "work"
    try:
        result = _execute(run, automation, folder, work, completion_fn, pause_after)
    except _Paused:
        return get_run(run_id) or run
    except Exception as exc:
        result = {"status": "failed", "reason": str(exc)[:500] or type(exc).__name__}
    # Still "running" until the changes are tested and applied, so nobody is
    # told about a result that is about to change.
    status = result.pop("status")
    finished = _update_run(run_id, **result) or run

    if finished.apply_state == "pending" and status == "done" and automation.apply == "tests":
        try:
            finished = _update_run(run_id, checks_ok=_checks_pass(run_id, automation, work)) or finished
        except Exception as exc:
            finished = _update_run(run_id, reason=str(exc)[:500]) or finished
    if apply:
        settle_run(run_id, status)
    _update_run(run_id, status=status, finished_at=time.time(), pid=0)
    for leftover in ("work", "messages.json", "start.json", "stop"):
        path = folder / leftover
        if path.is_dir():
            _rmtree(path)
        else:
            path.unlink(missing_ok=True)
    _prune_runs(automation.id)
    return get_run(run_id) or finished


def settle_run(run_id: str, status: str) -> None:
    """Replace older waiting changes, and apply these if the settings say so."""
    run = get_run(run_id)
    automation = get_automation(run.automation_id) if run else None
    if run is None or automation is None or not run.changed_files:
        return
    for older in list_runs(automation.id):
        if run.remote and not older.remote:
            continue  # GitHub never saw changes that wait on this computer.
        if older.id != run_id and older.apply_state == "pending" and older.started_at <= run.started_at:
            _update_run(older.id, apply_state="superseded")
    if status == "done" and (automation.apply == "auto" or (automation.apply == "tests" and run.checks_ok)):
        try:
            apply_run(run_id)
        except Exception as exc:
            _update_run(run_id, reason=str(exc)[:500])


def _checks_pass(run_id: str, automation: Automation, work: Path) -> bool:
    from cmdai.agent.verifier import detect_verify_commands, run_verify_command

    command = automation.check.strip()
    if not command:
        found = [c["command"] for c in detect_verify_commands(str(work)) if c["command"] != "__syntax_scan__"]
        if not found:
            _update_run(run_id, check_output="No tests were found, so the changes are waiting for you.")
            return False
        command = found[0]
    outcome = run_verify_command(str(work), command, timeout=900)
    verdict = "passed" if outcome.get("ok") else "failed"
    _update_run(run_id, check_output=f"{command}: {verdict}\n{str(outcome.get('output') or '')[-2000:]}")
    return bool(outcome.get("ok"))


def _execute(run: Run, automation: Automation, folder: Path, work: Path,
             completion_fn: Optional[Callable[..., Tuple[str, str]]], pause_after: float = 0.0) -> Dict[str, Any]:
    from cmdai.core.headless import run_headless
    from cmdai.core.sandbox import is_out_of_workspace_tool

    project = Path(automation.workdir)
    if not project.is_dir():
        raise RuntimeError(f"Folder not found: {project}")

    saved: Dict[str, Any] = {}
    try:
        start = json.loads((folder / "start.json").read_text(encoding="utf-8"))
        saved = json.loads((folder / "messages.json").read_text(encoding="utf-8"))
        base = start["base"]
    except (OSError, ValueError, KeyError):
        saved = {}
        _rmtree(work)
        base = _copy_project(project, work, automation.files)
        # Weekly updates nobody reviewed yet build on each other instead of
        # producing several sets of changes that contradict one another.
        waiting = pending_run(automation.id)
        if waiting is not None and automation.access != "read":
            for rel, data in _plan_apply(waiting, work, "mine")[0]:
                _put(work / rel, data)
        _write_json(folder / "start.json", {"base": base})

    steps: List[str] = list(saved.get("steps") or [])
    used = float(saved.get("seconds") or 0.0)
    began = time.monotonic()
    stop_file = folder / "stop"

    def pausing() -> bool:
        return bool(pause_after) and time.monotonic() - began >= pause_after

    live = _Live(folder, len(steps))

    def on_event(event: Dict[str, Any]) -> None:
        if event.get("type") == "tool_start":
            steps.append(_step_label(str(event.get("tool") or ""), event.get("args")))
            live.step(steps[-1])
        elif event.get("type") == "tool_end":
            live.done(str(event.get("tool") or ""), bool(event.get("ok")))
        elif event.get("type") == "text":
            live.say(str(event.get("delta") or ""))

    def on_checkpoint(messages: List[Dict[str, Any]], _cost: float) -> None:
        _write_json(folder / "messages.json", {"messages": messages, "steps": steps,
                                               "seconds": used + time.monotonic() - began})

    def guard(tool: str, args: Dict[str, Any]) -> str:
        outside, why = is_out_of_workspace_tool(tool, args, str(work))
        return f"Automations stay inside the project copy: {why}" if outside else ""

    allowed = {"read": _READ_TOOLS, "edit": _EDIT_TOOLS}.get(automation.access)
    result = run_headless(
        prompt="Continue where you left off; the previous session was interrupted."
        if saved else _task_prompt(automation),
        workdir=str(work),
        provider=automation.provider,
        model=automation.model,
        allowed_tools=allowed,
        disallowed_tools=_NEVER_TOOLS,
        max_seconds=max(1.0, automation.max_minutes * 60 - used) if automation.max_minutes else 0,
        on_event=on_event,
        completion_fn=completion_fn,
        is_aborted=lambda: stop_file.exists() or pausing(),
        tool_guard=guard,
        resume_messages=saved.get("messages"),
        on_checkpoint=on_checkpoint,
        save_session=False,
    )
    live.flush()
    if result.get("stop_reason") == "stopped" and not stop_file.exists():
        raise _Paused
    report, changes = split_report(result.get("response") or "")
    files = _collect_changes(work, base, run.id) if automation.access != "read" else []
    if not changes and files:
        verbs = {"A": "Added", "D": "Removed"}
        changes = [f"{verbs.get(f['status'], 'Updated')} {f['path']}" for f in files[:6]]
    stopped = result.get("stop_reason") == "stopped"
    return {
        "status": "done" if result.get("ok") else ("stopped" if stopped else "failed"),
        "reason": str(result.get("error") or "")[:500],
        "report": report,
        "changes": changes,
        "steps": steps[-200:],
        "changed_files": files,
        "apply_state": "pending" if files else "none",
    }


class _Live:
    """What the agent says and does, written down while it happens.

    One JSON object per line. It stays after the run, as its history.
    """

    def __init__(self, folder: Path, steps: int) -> None:
        self.path, self.steps = folder / "live.jsonl", steps
        self._words, self._written, self._guard = "", time.monotonic(), threading.RLock()
        self._put({"kind": "start"})

    def _put(self, event: Dict[str, Any]) -> None:
        with self._guard, open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({**event, "steps": self.steps, "at": time.time()}, ensure_ascii=False) + "\n")

    def flush(self) -> None:
        with self._guard:
            words, self._words, self._written = self._words, "", time.monotonic()
            if words:
                self._put({"kind": "text", "text": words})

    def say(self, words: str) -> None:
        with self._guard:
            self._words += words
            if time.monotonic() - self._written >= 1:
                self.flush()

    def step(self, label: str) -> None:
        with self._guard:
            self.flush()
            self.steps += 1
            self._put({"kind": "step", "text": label})

    def done(self, tool: str, ok: bool) -> None:
        self._put({"kind": "end", "text": tool, "ok": ok})


def _live_lines(run_id: str, size: int) -> List[Dict[str, Any]]:
    """The newest recorded events, from at most the last ``size`` bytes."""
    try:
        with open(_run_dir(run_id) / "live.jsonl", "rb") as fh:
            start = max(0, fh.seek(0, os.SEEK_END) - size)
            fh.seek(start)
            lines = fh.read().split(b"\n")
    except OSError:
        return []
    events = []
    for line in lines[1 if start else 0:]:
        try:
            events.append(json.loads(line))
        except ValueError:
            continue  # Being written right now.
    return events


def _steps_without_live(run_id: str) -> List[str]:
    """Runs from GitHub or an older version have only the list of steps."""
    run = get_run(run_id)
    if run is None or run.steps:
        return run.steps if run else []
    try:
        return list(json.loads((_run_dir(run_id) / "messages.json").read_text(encoding="utf-8")).get("steps") or [])
    except (OSError, ValueError):
        return []


def live_events(run_id: str) -> List[Dict[str, Any]]:
    """The run as pieces of text and steps, oldest first."""
    result: List[Dict[str, Any]] = []
    recorded = _live_lines(run_id, 400_000)
    for event in recorded:
        kind = event.get("kind")
        if kind == "text" and result and result[-1]["kind"] == "text":
            result[-1]["text"] += event["text"]
        elif kind in ("text", "step"):
            result.append({"kind": kind, "text": event["text"]})
        elif kind == "end":
            for step in reversed(result):
                if step["kind"] == "step" and "ok" not in step and step["text"].split(" ")[0] == event["text"]:
                    step["ok"] = event["ok"]
                    break
    return result if recorded else [{"kind": "step", "text": s} for s in _steps_without_live(run_id)]


def progress(run_id: str) -> Dict[str, Any]:
    """How far a run is: number of steps, the last one, whether it still goes on, and since when."""
    recorded = _live_lines(run_id, 60_000)
    if not recorded:
        steps = _steps_without_live(run_id)
        return {"steps": len(steps), "step": steps[-1] if steps else "", "busy": bool(steps), "at": 0.0}
    step = next((e["text"] for e in reversed(recorded) if e.get("kind") == "step"), "")
    return {"steps": recorded[-1].get("steps", 0), "step": step, "busy": recorded[-1].get("kind") == "step",
            "at": recorded[-1].get("at", 0.0)}


def _step_label(tool: str, args: Any) -> str:
    import ast

    if isinstance(args, str):
        try:
            args = ast.literal_eval(args)
        except (ValueError, SyntaxError):
            args = {}
    target = ""
    if isinstance(args, dict):
        for key in ("path", "file_path", "cmd", "command", "query", "pattern", "url"):
            if args.get(key):
                target = " ".join(str(args[key]).split())[:90]
                break
    return f"{tool} {target}".strip()


def _prune_runs(automation_id: str) -> None:
    old = [r for r in list_runs(automation_id)[_KEEP_RUNS:] if r.apply_state != "pending" and r.status != "running"]
    for run in old:
        _rmtree(_run_dir(run.id))


# ---------------------------------------------------------------- starting


def detached(code: str, log_path: Path, *args: str) -> int:
    """Run Python in its own process, which outlives CMDAI CODE."""
    import cmdai

    source = os.pathsep.join([str(Path(cmdai.__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1])])
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (source, env.get("PYTHONPATH", "")) if p)
    env["PYTHONIOENCODING"] = "utf-8"
    options: Dict[str, Any] = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    with open(log_path, "ab") as log:
        def start(**more: Any) -> int:
            return subprocess.Popen([sys.executable, "-c", code, *args], cwd=str(log_path.parent), env=env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, **{**options, **more}).pid
        if os.name == "nt":
            try:
                # Windows can end everything a terminal or a scheduled task started together with it.
                return start(creationflags=options["creationflags"] | subprocess.CREATE_BREAKAWAY_FROM_JOB)
            except PermissionError:
                pass
        return start()


def _spawn(run_id: str) -> None:
    pid = detached("import sys; from cmdai_automations.automations import execute_run; execute_run(sys.argv[1])",
                   _run_dir(run_id) / "log.txt", run_id)
    with _lock():
        run = get_run(run_id)
        if run is not None and run.status == "running" and not run.pid:
            run.pid = pid
            _save_run(run)


def _new_run(automation: Automation) -> Run:
    run = Run(id=f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}",
              automation_id=automation.id, name=automation.name, attempts=1)
    _save_run(run)
    return run


def start_run(automation_id: str, spawn: bool = True) -> Run:
    """Run now on this computer, whatever the schedule says."""
    with _lock():
        automation = get_automation(automation_id)
        if automation is None:
            raise ValueError("That automation no longer exists.")
        if any(r.status == "running" for r in list_runs(automation_id)):
            raise ValueError("It is already running.")
        run = _new_run(automation)
    if spawn:
        _launch(run.id)
    return run


def _launch(run_id: str) -> None:
    try:
        _spawn(run_id)
    except OSError as exc:
        _update_run(run_id, status="failed", reason=f"Could not start: {exc}", finished_at=time.time())


def stop_run(run_id: str) -> None:
    """Ask the run to end; it finishes its current step first."""
    (_run_dir(run_id) / "stop").touch()


def is_alive(run: Run) -> bool:
    import psutil

    if not run.pid:
        # Not reported yet: give the process a moment to start.
        return time.time() - run.started_at < 60
    try:
        started = psutil.Process(run.pid).create_time()
    except psutil.Error:
        return False
    return not run.pid_started or abs(started - run.pid_started) < 2


def tick(now: Optional[float] = None, spawn: bool = True) -> List[str]:
    """Start what is due and pick up runs that were cut off. Returns run ids."""
    if not (root_dir() / "items").is_dir():
        return []
    current = time.time() if now is None else now
    launch: List[str] = []
    with _lock():
        runs = list_runs()
        for run in runs:
            if run.status != "running" or run.remote or is_alive(run):
                continue
            stopping = (_run_dir(run.id) / "stop").exists()
            if run.attempts < 3 and not stopping:
                run.attempts += 1
                run.pid, run.pid_started = 0, 0.0
                launch.append(run.id)
            else:
                run.status, run.finished_at = "stopped" if stopping else "failed", time.time()
                run.reason = "Stopped by the user." if stopping else "The run was interrupted."
            _save_run(run)
        busy = {r.automation_id for r in runs if r.status == "running"}
        from .cloud import load_state
        on_github = set(load_state().get("sent") or {})
        for automation in list_automations():
            due = automation.next_run_at
            is_due = automation.enabled and 0 < due <= current
            if is_due:
                automation.next_run_at = next_run(automation.schedule, current)
            elif not automation.queued:
                continue
            start = automation.queued or is_due
            if automation.where != "local" or automation.id in on_github:
                # GitHub starts it, also until it hears that the automation moved back here.
                start = automation.queued = False
            elif automation.id in busy:
                start, automation.queued = False, True  # Starts as soon as the previous run ends.
            elif is_due and not automation.queued and current - due > _MISSED_AFTER and automation.missed == "skip":
                start = False
                _save_run(Run(id=f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}", automation_id=automation.id,
                              name=automation.name, status="skipped", started_at=due, finished_at=due, seen=True,
                              reason="Skipped, because the computer or CMDAI CODE was off"))
            if start:
                automation.queued = False
            _save_automation(automation)
            if start:
                launch.append(_new_run(automation).id)
    if spawn:
        for run_id in launch:
            _launch(run_id)
    return launch


# -------------------------------------------------------------------- text


def format_duration(seconds: float) -> str:
    total = int(seconds)
    if total < 60:
        return f"{total} s"
    if total < 3600:
        return f"{total // 60} min"
    return f"{total // 3600} h {total % 3600 // 60} min"


def format_when(timestamp: float, now: Optional[float] = None) -> str:
    then, today = time.localtime(timestamp), time.localtime(now if now is not None else time.time())
    clock = time.strftime("%H:%M", then)
    if then[:3] == today[:3]:
        return f"today {clock}"
    days = abs(timestamp - (now if now is not None else time.time())) / 86400
    return f"{['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][then.tm_wday]} {clock}" if days < 6 \
        else time.strftime("%d.%m %H:%M", then)


def outlook(automation: Automation, running: bool = False, background: bool = False, now: Optional[float] = None) -> str:
    """Whether and when it starts next, or what will keep it from starting."""
    current = time.time() if now is None else now
    if not automation.enabled:
        return "Paused, so it will not start until you press Resume"
    if not os.path.isdir(automation.workdir) and automation.where == "local":
        return "It cannot start, because the project folder is gone"
    if automation.queued:
        return "Starts again right after the current run"
    if not automation.next_run_at and running:
        return "Working now"
    if not automation.next_run_at:
        return "Will not start by itself, because its date has passed" if automation.schedule.startswith("once ") \
            else "Starts only when you press Run now"
    left = automation.next_run_at - current
    if left <= 0:
        when = "Starts in a moment"
    elif left < 3600:
        when = f"Starts in {math.ceil(left / 60)} min"
    else:
        when = f"Starts {format_when(automation.next_run_at, current)}"
    if automation.where == "local" and not background:
        when += ", if CMDAI CODE is open then"
    return f"{when}, after the current run" if running and left < 600 else when


def outcome_text(run: Run) -> str:
    """One plain sentence on how the run ended and what it waits for."""
    if run.status == "running":
        return "Running"
    if run.conflicts:
        return f"You also changed {len(run.conflicts)} of these files, so a decision is needed"
    count = len(run.changed_files)
    files = f"{count} file{'' if count == 1 else 's'} changed"
    state = {"pending": f"{files}, waiting for you", "applied": f"{files}, applied",
             "rejected": f"{files}, rejected", "superseded": f"{files}, included in a newer run",
             "undone": f"{files}, undone"}.get(run.apply_state, "")
    if run.status == "done":
        return state or "No files changed"
    ended = run.reason or ("Stopped" if run.status == "stopped" else "Failed")
    return f"{ended.rstrip('.')}. {state}" if state else ended


# -------------------------------------------------------------------- chat


def sync_chat(automation_id: str) -> str:
    """Add finished runs to the automation's conversation and return its id."""
    from cmdai.core.sessions import SessionManager

    automation = get_automation(automation_id)
    if automation is None:
        raise ValueError("That automation no longer exists.")
    manager = SessionManager(project_dir=automation.workdir)
    chat = manager.load_session(automation.chat_id) or {}
    messages = list(chat.get("messages") or [])
    fresh = [r for r in reversed(list_runs(automation_id))
             if r.status not in ("running", "skipped") and (not r.in_chat or not messages)]
    if not fresh and messages:
        return automation.chat_id
    for run in fresh:
        messages.append({"role": "user", "content":
                         f"Automation run, {time.strftime('%d.%m.%Y %H:%M', time.localtime(run.started_at))}\n\n"
                         f"{automation.prompt}"})
        messages.append({"role": "assistant", "content": _run_message(run)})
    if not messages:
        raise ValueError("This automation has not run yet.")
    # No model is stored: opening a session switches the whole app to its model.
    if not manager.save_session(
        session_id=automation.chat_id, messages=messages, model_id="",
        title=automation.name, transcript=chat.get("transcript"),
        workdir=automation.workdir, agent_mode="auto",
    ):
        raise ValueError("The conversation could not be saved.")
    for run in fresh:
        _update_run(run.id, in_chat=True)
    return automation.chat_id


def _run_message(run: Run) -> str:
    parts = [run.report or outcome_text(run)]
    if run.changes:
        parts.append("**What changed**\n" + "\n".join(f"- {line}" for line in run.changes))
    if run.changed_files:
        names = [f"- `{f['path']}`" for f in run.changed_files[:30]]
        more = len(run.changed_files) - len(names)
        parts.append("**Files**\n" + "\n".join(names) + (f"\n- and {more} more" if more else ""))
    if run.steps:
        parts.append("**Steps**\n" + "\n".join(f"- `{s.replace('`', '')}`" for s in run.steps[-20:]))
    if run.check_output:
        parts.append("**Tests**\n" + run.check_output.splitlines()[0])
    parts.append(f"{outcome_text(run)}. Took {format_duration(run.seconds)}.")
    if run.apply_state == "pending":
        parts.append("The files above are not in your project yet. Open `/automations` to apply or reject them.")
    return "\n\n".join(parts)


# ----------------------------------------------------- create with a model


def draft_automation(conversation: List[Dict[str, str]], workdir: str, provider: str, model: str,
                     completion_fn: Optional[Callable[..., Tuple[str, str]]] = None,
                     current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Turn a plain wish into settings, or into one question back. ``current`` is what it changes."""
    from cmdai.core.agent_loop import call_model_step
    from cmdai.core.headless import _extract_json_value
    from cmdai.core.settings import get_settings

    system = (
        "You set up scheduled automations for a coding agent. Reply with JSON only.\n"
        'If something essential is unclear, reply {"question": "<one short question in the user\'s language>"}.\n'
        'Otherwise reply {"name": "<2-4 words>", "prompt": "<full instructions for the agent>", '
        '"schedule": "...", "access": "read|edit|full", "apply": "ask|tests|auto"}.\n'
        f"schedule is one of these forms: {SCHEDULE_HELP}. Times are the user's local time. "
        "A task that must be done but has no time given needs a question.\n"
        "access: read for reports only, edit for changing files, full when commands or tests must run.\n"
        "apply: ask unless the user clearly wants changes applied on their own; prefer tests over auto.\n"
        f"Write name and prompt in the user's language. Project folder: {os.path.basename(workdir)}. "
        f"Now: {time.strftime('%A %Y-%m-%d %H:%M')}."
    )
    if current:
        system += ("\nThe automation as it is now: " + json.dumps(current, ensure_ascii=False)
                   + "\nChange only what the user asks for and repeat everything else exactly. Fill in what is empty.")
    messages: List[Dict[str, Any]] = [{"role": "system", "content": system}, *conversation]
    settings = get_settings()
    problem = ""
    for _attempt in range(2):
        text, _thinking, _usage = call_model_step(
            provider, model, messages, api_key=settings.get_api_key(provider),
            gen_params={"temperature": 0.2, "max_tokens": 1500}, completion_fn=completion_fn,
        )
        try:
            data = _extract_json_value(text)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            if data.get("question"):
                return {"question": str(data["question"])}
            draft = {
                "name": str(data.get("name") or "").strip(),
                "prompt": str(data.get("prompt") or "").strip(),
                "schedule": normalize_schedule(str(data.get("schedule") or "manual")),
                "access": str(data.get("access") or "full"),
                "apply": str(data.get("apply") or "ask"),
            }
            if not draft["prompt"]:
                raise ValueError("prompt is missing")
            _check_options({"access": draft["access"], "apply": draft["apply"]})
            return draft
        except ValueError as exc:
            problem = str(exc)
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": f"That was not usable ({problem}). Reply with the JSON only."}]
    raise ValueError(f"The model did not return usable settings: {problem}")
