"""Thread-safe in-memory session store and SSE event broadcaster."""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple


RunnerFn = Callable[..., Dict[str, Any]]


def _default_runner(**kwargs: Any) -> Dict[str, Any]:
    from ..core.headless import run_headless

    return run_headless(**kwargs)


@dataclass
class SessionRecord:
    """In-memory state for a single agent session."""

    id: str
    workdir: str = "."
    provider: str = ""
    model: str = ""
    status: str = "idle"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    events: List[Dict[str, Any]] = field(default_factory=list)
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    done_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "workdir": self.workdir,
            "provider": self.provider,
            "model": self.model,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "event_count": len(self.events),
            "result": self.result,
            "error": self.error,
        }


class SessionStore:
    """Manages sessions, background runs, cancellation, and SSE streaming."""

    def __init__(self, runner_fn: Optional[RunnerFn] = None) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._sessions: Dict[str, SessionRecord] = {}
        self._runner_fn: RunnerFn = runner_fn or _default_runner

    def create_session(
        self,
        workdir: str = ".",
        provider: str = "",
        model: str = "",
    ) -> SessionRecord:
        sid = "s_" + uuid.uuid4().hex[:12]
        rec = SessionRecord(
            id=sid,
            workdir=workdir or ".",
            provider=provider or "",
            model=model or "",
        )
        with self._lock:
            self._sessions[sid] = rec
        return rec

    def get_session(self, session_id: str) -> Optional[SessionRecord]:
        with self._lock:
            return self._sessions.get(session_id)

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = sorted(self._sessions.values(), key=lambda s: s.created_at, reverse=True)
            return [s.to_dict() for s in items]

    def _append_event(self, session_id: str, event: Dict[str, Any]) -> None:
        with self._cond:
            rec = self._sessions.get(session_id)
            if rec is None:
                return
            rec.events.append(dict(event))
            rec.updated_at = time.time()
            self._cond.notify_all()

    def start_run(
        self,
        session_id: str,
        prompt: str,
        files: Optional[List[str]] = None,
        max_turns: int = 0,
        runner_fn: Optional[RunnerFn] = None,
    ) -> SessionRecord:
        with self._cond:
            rec = self._sessions.get(session_id)
            if rec is None:
                raise KeyError(f"Session not found: {session_id}")
            if rec.status == "running":
                raise RuntimeError(f"Session already running: {session_id}")
            rec.status = "running"
            rec.error = None
            rec.result = None
            rec.cancel_event = threading.Event()
            rec.done_event = threading.Event()
            rec.updated_at = time.time()
            self._cond.notify_all()

        fn = runner_fn or self._runner_fn

        def _worker() -> None:
            def _on_event(ev: Dict[str, Any]) -> None:
                self._append_event(session_id, ev)

            try:
                res = fn(
                    prompt=prompt,
                    workdir=rec.workdir,
                    provider=rec.provider,
                    model=rec.model,
                    session_id=rec.id,
                    files=files,
                    max_turns=max_turns,
                    on_event=_on_event,
                    is_aborted=lambda: rec.cancel_event.is_set(),
                )
                with self._cond:
                    rec.result = res
                    if rec.cancel_event.is_set():
                        rec.status = "stopped"
                    elif isinstance(res, dict) and not res.get("ok", True):
                        rec.status = "error"
                        rec.error = str(res.get("error") or "Run failed")
                    else:
                        rec.status = "done"
                    rec.updated_at = time.time()
                    has_result_ev = any(ev.get("type") == "result" for ev in rec.events)
                    if not has_result_ev and isinstance(res, dict):
                        rec.events.append({"type": "result", "session_id": rec.id, **res})
                    rec.done_event.set()
                    self._cond.notify_all()
            except Exception as exc:
                with self._cond:
                    rec.status = "stopped" if rec.cancel_event.is_set() else "error"
                    rec.error = str(exc)
                    rec.updated_at = time.time()
                    rec.events.append(
                        {
                            "type": "result",
                            "ok": False,
                            "session_id": rec.id,
                            "response": "",
                            "error": str(exc),
                        }
                    )
                    rec.done_event.set()
                    self._cond.notify_all()

        thread = threading.Thread(target=_worker, name=f"cmdai-srv-{session_id}", daemon=True)
        thread.start()
        return rec

    def stop_session(self, session_id: str) -> bool:
        with self._cond:
            rec = self._sessions.get(session_id)
            if rec is None:
                return False
            rec.cancel_event.set()
            if rec.status == "running":
                rec.status = "stopped"
            rec.updated_at = time.time()
            self._cond.notify_all()
            return True

    def iter_events(
        self,
        session_id: str,
        after: int = 0,
        timeout: float = 15.0,
    ) -> Iterator[Tuple[int, Dict[str, Any]]]:
        idx = max(0, int(after))
        terminal = {"done", "stopped", "error"}
        while True:
            with self._cond:
                rec = self._sessions.get(session_id)
                if rec is None:
                    return
                while idx >= len(rec.events) and not (rec.status in terminal and rec.done_event.is_set()):
                    self._cond.wait(timeout=timeout)
                    rec = self._sessions.get(session_id)
                    if rec is None:
                        return
                    if idx >= len(rec.events) and not (rec.status in terminal and rec.done_event.is_set()):
                        # Emit nothing on idle timeout wakeup; loop keeps waiting.
                        continue
                if idx < len(rec.events):
                    batch = [(i, rec.events[i]) for i in range(idx, len(rec.events))]
                    idx = len(rec.events)
                else:
                    batch = []
                finished = rec.status in terminal and rec.done_event.is_set() and idx >= len(rec.events)

            for item in batch:
                yield item
            if finished:
                return
