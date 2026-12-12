"""Interval, one-shot, and 5-field cron scheduler for `/loop` and `schedule` tool."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


_DURATION_RE = re.compile(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?", re.IGNORECASE)


def parse_interval_seconds(text: str) -> Optional[float]:
    """Parse duration strings like '30s', '5m', '1h', '1h30m' into seconds."""
    s = (text or "").strip().lower()
    if not s or not re.fullmatch(r"(?:\d+\s*[hms]\s*)+", s):
        return None
    m = _DURATION_RE.fullmatch(s)
    if not m:
        return None
    h = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    sec = int(m.group(3) or 0)
    total = h * 3600 + mins * 60 + sec
    return float(total) if total > 0 else None


def _parse_cron_field(field_str: str, min_val: int, max_val: int) -> set[int]:
    vals: set[int] = set()
    for part in field_str.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            base, step_s = part.split("/", 1)
            step = max(1, int(step_s))
        else:
            base = part
        if base == "*":
            vals.update(range(min_val, max_val + 1, step))
        elif "-" in base:
            lo_s, hi_s = base.split("-", 1)
            lo = max(min_val, int(lo_s))
            hi = min(max_val, int(hi_s))
            vals.update(range(lo, hi + 1, step))
        else:
            v = int(base)
            if min_val <= v <= max_val:
                vals.add(v)
    return vals


def is_valid_cron(expr: str) -> bool:
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        return False
    ranges = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
    try:
        for part, (lo, hi) in zip(parts, ranges):
            if not _parse_cron_field(part, lo, hi):
                return False
        return True
    except Exception:
        return False


def compute_next_cron_run(expr: str, now_ts: Optional[float] = None) -> float:
    """Compute next wall-clock timestamp matching a 5-field cron expression."""
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        raise ValueError(f"Invalid cron expression: {expr}")
    mins = _parse_cron_field(parts[0], 0, 59)
    hours = _parse_cron_field(parts[1], 0, 23)
    doms = _parse_cron_field(parts[2], 1, 31)
    months = _parse_cron_field(parts[3], 1, 12)
    dows = _parse_cron_field(parts[4], 0, 6)

    base = datetime.fromtimestamp(now_ts if now_ts is not None else time.time()).replace(second=0, microsecond=0)
    cand = base + timedelta(minutes=1)
    # Search up to 366 days ahead
    for _ in range(366 * 24 * 60):
        # Python weekday(): Mon=0..Sun=6; cron: Sun=0..Sat=6
        cron_dow = (cand.weekday() + 1) % 7
        if (
            cand.minute in mins
            and cand.hour in hours
            and cand.day in doms
            and cand.month in months
            and cron_dow in dows
        ):
            return cand.timestamp()
        cand += timedelta(minutes=1)
    raise ValueError(f"No matching future run found for cron: {expr}")


def parse_schedule_spec(spec: str) -> Tuple[str, Optional[float], str]:
    """Parse spec into `(kind, interval_seconds, normalized_spec)`.

    `kind` is one of `'interval'`, `'oneshot'`, or `'cron'`.
    """
    raw = " ".join((spec or "").strip().split())
    if not raw:
        raise ValueError("Empty schedule specification.")
    low = raw.lower()
    if low.startswith("in "):
        secs = parse_interval_seconds(low[3:].strip())
        if secs is not None:
            return "oneshot", secs, raw
    secs = parse_interval_seconds(low)
    if secs is not None:
        return "interval", secs, low
    if is_valid_cron(raw):
        return "cron", None, raw
    raise ValueError(f"Unsupported schedule '{spec}'. Use e.g. '5m', '30s', 'in 10m', or 5-field cron '*/5 * * * *'.")


@dataclass
class ScheduledJob:
    job_id: str
    prompt: str
    schedule_spec: str
    kind: str  # interval | oneshot | cron
    interval_seconds: Optional[float] = None
    next_run_at: float = 0.0
    iteration: int = 0
    max_iterations: int = 0  # 0 = unlimited
    active: bool = True
    running: bool = False
    persistent: bool = False
    created_at: float = field(default_factory=time.time)
    last_run_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class LoopScheduler:
    """Thread-safe scheduler managing `/loop` and persistent directory schedules."""

    def __init__(self, workdir: str = ".") -> None:
        self.workdir = os.path.abspath(workdir or ".")
        self._lock = threading.RLock()
        self._jobs: Dict[str, ScheduledJob] = {}
        self.load_persistent()

    def _schedules_path(self) -> Path:
        return Path(self.workdir) / ".cmdaicode" / "schedules.json"

    def load_persistent(self) -> None:
        p = self._schedules_path()
        if not p.is_file():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            items = data.get("jobs") if isinstance(data, dict) else []
            if not isinstance(items, list):
                return
            now = time.time()
            with self._lock:
                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    jid = str(raw.get("job_id") or "").strip()
                    prompt = str(raw.get("prompt") or "").strip()
                    spec = str(raw.get("schedule_spec") or "").strip()
                    if not (jid and prompt and spec):
                        continue
                    try:
                        kind, iv_s, norm = parse_schedule_spec(spec)
                    except Exception:
                        continue
                    next_at = float(raw.get("next_run_at") or 0.0)
                    if next_at <= now:
                        next_at = self._compute_next(kind, iv_s, norm, now)
                    self._jobs[jid] = ScheduledJob(
                        job_id=jid,
                        prompt=prompt,
                        schedule_spec=norm,
                        kind=kind,
                        interval_seconds=iv_s,
                        next_run_at=next_at,
                        iteration=int(raw.get("iteration") or 0),
                        max_iterations=int(raw.get("max_iterations") or 0),
                        active=bool(raw.get("active", True)),
                        running=False,
                        persistent=True,
                        created_at=float(raw.get("created_at") or now),
                        last_run_at=float(raw.get("last_run_at") or 0.0),
                    )
        except Exception:
            pass

    def _save_persistent(self) -> None:
        p = self._schedules_path()
        with self._lock:
            pers = [j.to_dict() for j in self._jobs.values() if j.persistent and j.active]
        try:
            if not pers and not p.exists():
                return
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"jobs": pers}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def _compute_next(kind: str, iv_s: Optional[float], norm_spec: str, now_ts: float) -> float:
        if kind == "cron":
            return compute_next_cron_run(norm_spec, now_ts)
        return now_ts + float(iv_s or 60.0)

    def add_job(
        self,
        schedule_spec: str,
        prompt: str,
        *,
        max_iterations: int = 0,
        persistent: bool = False,
        run_immediately: bool = False,
        now_ts: Optional[float] = None,
    ) -> ScheduledJob:
        clean_prompt = str(prompt or "").strip()
        if not clean_prompt:
            raise ValueError("Prompt cannot be empty.")
        kind, iv_s, norm = parse_schedule_spec(schedule_spec)
        now = time.time() if now_ts is None else float(now_ts)
        next_at = now if run_immediately else self._compute_next(kind, iv_s, norm, now)
        jid = str(uuid.uuid4())[:6]
        job = ScheduledJob(
            job_id=jid,
            prompt=clean_prompt,
            schedule_spec=norm,
            kind=kind,
            interval_seconds=iv_s,
            next_run_at=next_at,
            iteration=0,
            max_iterations=1 if kind == "oneshot" else max(0, int(max_iterations)),
            active=True,
            running=False,
            persistent=bool(persistent),
            created_at=now,
        )
        with self._lock:
            self._jobs[jid] = job
            if persistent:
                self._save_persistent()
        return job

    def remove_job(self, job_id: str) -> bool:
        jid = str(job_id or "").strip()
        with self._lock:
            job = self._jobs.pop(jid, None)
            if job is None:
                return False
            job.active = False
            if job.persistent:
                self._save_persistent()
            return True

    def stop_all(self, include_persistent: bool = True) -> int:
        with self._lock:
            to_del = [
                jid for jid, j in self._jobs.items()
                if include_persistent or not j.persistent
            ]
            for jid in to_del:
                self._jobs[jid].active = False
                self._jobs.pop(jid, None)
            if include_persistent:
                self._save_persistent()
            return len(to_del)

    def list_jobs(self) -> List[ScheduledJob]:
        with self._lock:
            return [ScheduledJob(**j.to_dict()) for j in self._jobs.values() if j.active]

    def has_active_loop(self) -> bool:
        with self._lock:
            return any(j.active for j in self._jobs.values())

    def poll_due_jobs(self, now_ts: Optional[float] = None) -> List[ScheduledJob]:
        """Return due jobs and mark them `running=True` (skipping already-running jobs)."""
        now = time.time() if now_ts is None else float(now_ts)
        due: List[ScheduledJob] = []
        with self._lock:
            for job in list(self._jobs.values()):
                if not job.active or job.running:
                    continue
                if now >= job.next_run_at:
                    job.running = True
                    job.iteration += 1
                    job.last_run_at = now
                    due.append(ScheduledJob(**job.to_dict()))
        return due

    def mark_finished(self, job_id: str, now_ts: Optional[float] = None) -> None:
        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.running = False
            if job.kind == "oneshot" or (job.max_iterations > 0 and job.iteration >= job.max_iterations):
                job.active = False
                self._jobs.pop(job_id, None)
            elif job.active:
                job.next_run_at = self._compute_next(job.kind, job.interval_seconds, job.schedule_spec, now)
            if job.persistent:
                self._save_persistent()
