"""Thread-safe shared TeamBoard for subagent collaboration (tasks + mailbox)."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional


class TeamBoard:
    """Shared task board and message mailbox for subagents running in the same team/turn."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tasks: List[Dict[str, Any]] = []
        self._next_task_id = 1
        self._messages: List[Dict[str, Any]] = []
        self._next_msg_id = 1
        self._read_cursors: Dict[str, set[int]] = {}

    def add_task(self, title: str, owner: str = "") -> Dict[str, Any]:
        """Add a shared task to the board and return its record."""
        clean_title = str(title or "").strip()
        if not clean_title:
            return {"success": False, "error": "Task title cannot be empty."}
        with self._lock:
            tid = self._next_task_id
            self._next_task_id += 1
            rec = {
                "id": tid,
                "title": clean_title,
                "status": "in_progress" if owner else "open",
                "owner": str(owner or "").strip(),
                "result": "",
                "created_at": time.time(),
            }
            self._tasks.append(rec)
            return {"success": True, "task": dict(rec)}

    def claim_task(self, task_id: int, role: str) -> Dict[str, Any]:
        """Claim an open task for `role` (or verify ownership if already claimed by `role`)."""
        clean_role = str(role or "").strip() or "Subagent"
        with self._lock:
            for t in self._tasks:
                if t["id"] == int(task_id):
                    if t["status"] == "done":
                        return {"success": False, "error": f"Task #{task_id} is already completed."}
                    if t["owner"] and t["owner"].lower() != clean_role.lower():
                        return {
                            "success": False,
                            "error": f"Task #{task_id} is already claimed by {t['owner']}.",
                        }
                    t["owner"] = clean_role
                    t["status"] = "in_progress"
                    return {"success": True, "task": dict(t)}
            return {"success": False, "error": f"Task #{task_id} not found."}

    def complete_task(self, task_id: int, role: str, result: str = "") -> Dict[str, Any]:
        """Mark a task completed with an optional summary `result`."""
        clean_role = str(role or "").strip() or "Subagent"
        with self._lock:
            for t in self._tasks:
                if t["id"] == int(task_id):
                    if t["owner"] and t["owner"].lower() != clean_role.lower():
                        return {
                            "success": False,
                            "error": f"Task #{task_id} belongs to {t['owner']}, not {clean_role}.",
                        }
                    t["owner"] = t["owner"] or clean_role
                    t["status"] = "done"
                    t["result"] = str(result or "").strip()
                    return {"success": True, "task": dict(t)}
            return {"success": False, "error": f"Task #{task_id} not found."}

    def list_tasks(self) -> List[Dict[str, Any]]:
        """Return a snapshot of all shared tasks."""
        with self._lock:
            return [dict(t) for t in self._tasks]

    def send_message(self, sender: str, recipient: str, content: str) -> Dict[str, Any]:
        """Send a message from `sender` to `recipient` (specific role or 'all')."""
        clean_sender = str(sender or "").strip() or "Subagent"
        clean_recipient = str(recipient or "all").strip() or "all"
        clean_content = str(content or "").strip()
        if not clean_content:
            return {"success": False, "error": "Message content cannot be empty."}
        with self._lock:
            mid = self._next_msg_id
            self._next_msg_id += 1
            msg = {
                "id": mid,
                "from": clean_sender,
                "to": clean_recipient,
                "content": clean_content,
                "timestamp": time.time(),
            }
            self._messages.append(msg)
            return {"success": True, "message": dict(msg)}

    def read_messages(self, recipient: str, unread_only: bool = True) -> List[Dict[str, Any]]:
        """Read messages addressed to `recipient` or `'all'`; marks returned messages as read."""
        key = str(recipient or "").strip().lower() or "subagent"
        with self._lock:
            seen = self._read_cursors.setdefault(key, set())
            out: List[Dict[str, Any]] = []
            for m in self._messages:
                to_low = str(m["to"]).strip().lower()
                from_low = str(m["from"]).strip().lower()
                if to_low != "all" and to_low != key:
                    continue
                if to_low == "all" and from_low == key:
                    continue
                if unread_only and m["id"] in seen:
                    continue
                seen.add(m["id"])
                out.append(dict(m))
            return out

    def format_snapshot(self) -> str:
        """Return a concise text summary of current tasks and recent messages."""
        with self._lock:
            lines: List[str] = []
            if self._tasks:
                lines.append("Shared Tasks:")
                for t in self._tasks:
                    owner = f" (@{t['owner']})" if t["owner"] else ""
                    res = f" — {t['result']}" if t["result"] else ""
                    lines.append(f"  #{t['id']} [{t['status']}]{owner} {t['title']}{res}")
            if self._messages:
                lines.append("Recent Team Messages:")
                for m in self._messages[-8:]:
                    lines.append(f"  {m['from']} -> {m['to']}: {m['content']}")
            return "\n".join(lines)
