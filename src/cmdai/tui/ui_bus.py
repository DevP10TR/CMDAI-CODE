"""Frame-paced coalescing bus and shared state store for TUI updates.

Inspired by Claude Code / OpenCode pull-based rendering: worker threads
push deltas into a non-blocking in-memory buffer, and Textual's main loop
drains coalesced updates on a fixed frame cadence (~65 ms) with backpressure
so user keyboard/mouse input is never starved.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class _PendingOp:
    fn: Callable[[], None]
    key: Optional[str] = None


class UIUpdateBus:
    """Thread-safe coalescing queue drained on the Textual main loop."""

    FRAME_BUDGET_SEC = 0.035
    MAX_ORDERED_WHILE_PAUSED = 500

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._coalesced: Dict[str, Callable[[], None]] = {}
        self._ordered: List[_PendingOp] = []
        self._scroll_fn: Optional[Callable[[], None]] = None
        self._last_frame_sec: float = 0.0
        self._backoff_ticks: int = 0
        self._paused: bool = False

    def set_paused(self, paused: bool) -> None:
        """Pause/resume draining (e.g. during Idle Sleep Mode)."""
        with self._lock:
            self._paused = bool(paused)

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def post(
        self,
        fn: Callable[[], None],
        *,
        coalesce_key: Optional[str] = None,
        scroll_fn: Optional[Callable[[], None]] = None,
    ) -> None:
        """Queue a UI callback without blocking the caller thread."""
        with self._lock:
            if coalesce_key:
                self._coalesced[coalesce_key] = fn
            else:
                self._ordered.append(_PendingOp(fn=fn))
                if self._paused and len(self._ordered) > self.MAX_ORDERED_WHILE_PAUSED:
                    overflow = len(self._ordered) - self.MAX_ORDERED_WHILE_PAUSED
                    del self._ordered[:overflow]
            if scroll_fn is not None:
                self._scroll_fn = scroll_fn

    def post_scroll(self, scroll_fn: Callable[[], None]) -> None:
        with self._lock:
            self._scroll_fn = scroll_fn

    def is_under_pressure(self) -> bool:
        with self._lock:
            return self._last_frame_sec > self.FRAME_BUDGET_SEC or self._backoff_ticks > 0

    def has_pending(self) -> bool:
        with self._lock:
            return bool(self._coalesced or self._ordered or self._scroll_fn is not None)

    def drain(self) -> int:
        """Execute pending coalesced updates on the main thread.

        Returns the number of callbacks executed.
        """
        with self._lock:
            if self._paused:
                return 0
            if self._backoff_ticks > 0:
                self._backoff_ticks -= 1
                return 0
            ordered = self._ordered
            coalesced = self._coalesced
            scroll_fn = self._scroll_fn
            if not ordered and not coalesced and scroll_fn is None:
                return 0
            self._ordered = []
            self._coalesced = {}
            self._scroll_fn = None

        t0 = time.perf_counter()
        count = 0
        for op in ordered:
            try:
                op.fn()
            except Exception:
                pass
            count += 1
        for fn in coalesced.values():
            try:
                fn()
            except Exception:
                pass
            count += 1
        if scroll_fn is not None:
            try:
                scroll_fn()
            except Exception:
                pass
            count += 1

        elapsed = time.perf_counter() - t0
        with self._lock:
            self._last_frame_sec = elapsed
            if elapsed > self.FRAME_BUDGET_SEC:
                # Yield at least one frame to pending keyboard/mouse input.
                self._backoff_ticks = 1
        return count


@dataclass
class TeamStateSnapshot:
    """Immutable-by-convention snapshot of polled worker_proc team states."""

    rev: int = 0
    jobs: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    updated_at: float = 0.0


class TeamStateStore:
    """Thread-safe shared store for team status.json payloads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rev: int = 0
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._updated_at: float = 0.0

    def publish_job(self, job_dir: str, payload: Dict[str, Any]) -> int:
        if not job_dir or not isinstance(payload, dict):
            return self._rev
        with self._lock:
            self._rev += 1
            self._jobs[str(job_dir)] = dict(payload)
            self._updated_at = time.time()
            return self._rev

    def snapshot(self) -> TeamStateSnapshot:
        with self._lock:
            return TeamStateSnapshot(
                rev=self._rev,
                jobs={k: dict(v) for k, v in self._jobs.items()},
                updated_at=self._updated_at,
            )

    def current_rev(self) -> int:
        with self._lock:
            return self._rev
