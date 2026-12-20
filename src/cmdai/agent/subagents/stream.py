"""Append-only event stream for one subagent.

The chat window consumes this stream instead of rebuilding state from a
positional list. Events have a monotonically increasing ``seq``, so leaving and
reopening the window can replay from the last seen event without duplicates or
lost tool calls.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class StreamEvent:
    seq: int
    agent_id: str
    kind: str
    timestamp: float = field(default_factory=time.time)
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq,
            "agent_id": self.agent_id,
            "kind": self.kind,
            "timestamp": self.timestamp,
            "data": self.data,
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "StreamEvent":
        return cls(
            seq=int(raw.get("seq") or 0),
            agent_id=str(raw.get("agent_id") or ""),
            kind=str(raw.get("kind") or ""),
            timestamp=float(raw.get("timestamp") or 0.0),
            data=dict(raw.get("data") or {}),
        )


class SubagentStream:
    """Thread-safe append-only stream for a single subagent."""

    def __init__(self, agent_id: str = ""):
        self.agent_id = str(agent_id or "")
        self._events: List[StreamEvent] = []
        self._seq = 0
        self._lock = threading.Lock()

    def append(self, kind: str, **data: Any) -> StreamEvent:
        with self._lock:
            k_str = str(kind or "event")
            if (
                k_str in ("text_delta", "thinking_delta")
                and self._events
                and self._events[-1].kind == k_str
                and "text" in data
                and "text" in self._events[-1].data
            ):
                last_ev = self._events[-1]
                last_ev.data["text"] = str(last_ev.data.get("text") or "") + str(data.get("text") or "")
                last_ev.timestamp = time.time()
                return last_ev
            self._seq += 1
            event = StreamEvent(
                seq=self._seq,
                agent_id=self.agent_id,
                kind=k_str,
                data=dict(data),
            )
            self._events.append(event)
            return event

    @property
    def events(self) -> List[StreamEvent]:
        with self._lock:
            return list(self._events)

    def since(self, seq: int) -> List[StreamEvent]:
        with self._lock:
            return [ev for ev in self._events if ev.seq > int(seq or 0)]

    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def to_list(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [ev.to_dict() for ev in self._events]

    @classmethod
    def from_list(cls, raw: List[Dict[str, Any]], agent_id: str = "") -> "SubagentStream":
        stream = cls(agent_id)
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            ev = StreamEvent.from_dict(item)
            if ev.seq <= 0:
                stream._seq += 1
                ev.seq = stream._seq
            stream._seq = max(stream._seq, ev.seq)
            stream._events.append(ev)
        return stream


def stream_from_task(task: Any, agent_id: str = "") -> Optional[SubagentStream]:
    """Return the stream stored on a task context, creating it if needed."""
    if task is None:
        return None
    ctx = getattr(task, "context", None)
    if not isinstance(ctx, dict):
        return None
    stream = ctx.get("stream")
    if isinstance(stream, SubagentStream):
        return stream
    if stream is None:
        stream = SubagentStream(str(agent_id or ctx.get("subagent_id") or ""))
        ctx["stream"] = stream
    return stream if isinstance(stream, SubagentStream) else None
