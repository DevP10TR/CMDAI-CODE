"""Thread-safe shared TeamBoard for subagent collaboration (tasks, channels, private DMs, reactive wakeup)."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple


class TeamBoard:
    """Shared task board, group channel, private DM threads, and reactive wakeup coordinator."""

    def __init__(self, team_name: str = "", session_id: str = "default") -> None:
        self.team_name: str = str(team_name or "").strip()
        self.session_id: str = str(session_id or "default").strip() or "default"
        self.created_at: float = time.time()
        self._lock = threading.RLock()
        self._tasks: List[Dict[str, Any]] = []
        self._next_task_id = 1
        self._messages: List[Dict[str, Any]] = []
        self._next_msg_id = 1
        self._read_cursors: Dict[str, set[int]] = {}
        # Member roster & lifecycle: key = role.lower()
        self._members: Dict[str, Dict[str, Any]] = {}
        self._wake_events: Dict[str, threading.Event] = {}
        self._team_done = threading.Event()
        self._cancelled = False

    # ── Member Roster & Lifecycle ────────────────────────────────────────────

    def register_member(self, role: str) -> None:
        clean = str(role or "").strip() or "Subagent"
        key = clean.lower()
        with self._lock:
            self._team_done.clear()
            if key not in self._members:
                self._members[key] = {
                    "role": clean,
                    "state": "active",  # active | idle | done
                    "updated_at": time.time(),
                }
            else:
                self._members[key]["state"] = "active"
                self._members[key]["updated_at"] = time.time()
            self._wake_events.setdefault(key, threading.Event())

    def list_members(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(m) for m in self._members.values()]

    def mark_active(self, role: str) -> None:
        key = (str(role or "").strip() or "Subagent").lower()
        with self._lock:
            self._team_done.clear()
            if key in self._members:
                self._members[key]["state"] = "active"
                self._members[key]["updated_at"] = time.time()
            ev = self._wake_events.get(key)
            if ev is not None:
                ev.clear()

    def mark_idle(self, role: str) -> None:
        key = (str(role or "").strip() or "Subagent").lower()
        with self._lock:
            if key in self._members:
                self._members[key]["state"] = "idle"
                self._members[key]["updated_at"] = time.time()
            self._check_all_idle_locked()

    def mark_done(self, role: str) -> None:
        key = (str(role or "").strip() or "Subagent").lower()
        with self._lock:
            if key in self._members:
                self._members[key]["state"] = "done"
                self._members[key]["updated_at"] = time.time()
            self._check_all_idle_locked()

    def cancel_all(self) -> None:
        with self._lock:
            self._cancelled = True
            self._team_done.set()
            for ev in self._wake_events.values():
                ev.set()

    def _has_unread_for_locked(self, key: str) -> bool:
        seen = self._read_cursors.get(key, set())
        for m in self._messages:
            if m["id"] in seen:
                continue
            to_low = str(m["to"]).strip().lower()
            from_low = str(m["from"]).strip().lower()
            if (to_low == key or to_low == "all") and from_low != key:
                return True
        return False

    def _check_all_idle_locked(self) -> None:
        if not self._members:
            return
        if any(m["state"] == "active" for m in self._members.values()):
            return
        # If any idle member has unread direct messages, wake them instead of finishing.
        woke_any = False
        for key, m in self._members.items():
            if m["state"] == "idle" and self._has_unread_for_locked(key):
                ev = self._wake_events.get(key)
                if ev is not None:
                    ev.set()
                    woke_any = True
        if not woke_any:
            self._team_done.set()
            for ev in self._wake_events.values():
                ev.set()

    def wait_for_wakeup_or_team_done(
        self,
        role: str,
        poll_interval: float = 0.15,
        is_aborted: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """Block while `role` is idle.

        Returns True if woken up by a new direct message, or False when the whole
        team is idle/done or cancelled.
        """
        key = (str(role or "").strip() or "Subagent").lower()
        with self._lock:
            ev = self._wake_events.setdefault(key, threading.Event())
            # If a direct message already arrived before we slept, wake immediately.
            if self._has_unread_for_locked(key):
                self._members.setdefault(key, {"role": role, "state": "active", "updated_at": time.time()})
                self._members[key]["state"] = "active"
                ev.clear()
                return True
            if self._cancelled or self._team_done.is_set():
                return False

        while True:
            if is_aborted and is_aborted():
                return False
            ev.wait(timeout=poll_interval)
            with self._lock:
                if self._cancelled:
                    return False
                if self._has_unread_for_locked(key):
                    if key in self._members:
                        self._members[key]["state"] = "active"
                        self._members[key]["updated_at"] = time.time()
                    ev.clear()
                    return True
                if self._team_done.is_set():
                    return False
                ev.clear()

    # ── Shared Tasks ─────────────────────────────────────────────────────────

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

    # ── Group Channel & Private Direct Messages (DM) ─────────────────────────

    def send_message(self, sender: str, recipient: str, content: str, _routed: bool = False) -> Dict[str, Any]:
        """Send a message from `sender` to `recipient` (specific role for private DM, or 'all')."""
        clean_sender = str(sender or "").strip() or "Subagent"
        clean_recipient = str(recipient or "all").strip() or "all"
        clean_content = str(content or "").strip()
        if not clean_content:
            return {"success": False, "error": "Message content cannot be empty."}
        with self._lock:
            mid = self._next_msg_id
            self._next_msg_id += 1
            is_dm = clean_recipient.lower() != "all"
            msg = {
                "id": mid,
                "from": clean_sender,
                "to": clean_recipient,
                "channel": "dm" if is_dm else "all",
                "content": clean_content,
                "timestamp": time.time(),
            }
            self._messages.append(msg)
            # Mark as read for sender
            self._read_cursors.setdefault(clean_sender.lower(), set()).add(mid)
            # Reactive wakeup: wake the target on DM, or all teammates on #general ('all').
            to_key = clean_recipient.lower()
            from_key = clean_sender.lower()
            if is_dm:
                self._team_done.clear()
                ev = self._wake_events.get(to_key)
                if ev is not None:
                    ev.set()
            else:
                self._team_done.clear()
                for m_key, ev in self._wake_events.items():
                    if m_key != from_key and ev is not None:
                        ev.set()
            needs_cross_route = is_dm and (not _routed) and (to_key not in self._members)
        if needs_cross_route:
            try:
                TeamBoardRegistry.get_instance().route_cross_team_dm(
                    session_id=self.session_id,
                    sender=clean_sender,
                    sender_team=self.team_name,
                    recipient=clean_recipient,
                    content=clean_content,
                )
            except Exception:
                pass
        return {"success": True, "message": dict(msg)}

    def list_chats(self, role: str) -> List[Dict[str, Any]]:
        """List all available chats for `role` (#general + private DM per teammate) with unread counts."""
        me_key = (str(role or "").strip() or "Subagent").lower()
        with self._lock:
            seen = self._read_cursors.get(me_key, set())
            # #general
            gen_total = 0
            gen_unread = 0
            for m in self._messages:
                if str(m["to"]).strip().lower() == "all":
                    gen_total += 1
                    if m["id"] not in seen and str(m["from"]).strip().lower() != me_key:
                        gen_unread += 1
            chats: List[Dict[str, Any]] = [
                {
                    "chat": "all",
                    "type": "channel",
                    "label": "#general",
                    "total": gen_total,
                    "unread": gen_unread,
                }
            ]
            # Collect all known peer roles (from roster + message history)
            peers: Dict[str, str] = {}
            for k, info in self._members.items():
                if k != me_key:
                    peers[k] = info["role"]
            for m in self._messages:
                f_role = str(m["from"]).strip()
                t_role = str(m["to"]).strip()
                if f_role.lower() != me_key and f_role.lower() != "all":
                    peers.setdefault(f_role.lower(), f_role)
                if t_role.lower() != me_key and t_role.lower() != "all":
                    peers.setdefault(t_role.lower(), t_role)

            for p_key, p_role in peers.items():
                dm_total = 0
                dm_unread = 0
                for m in self._messages:
                    f_low = str(m["from"]).strip().lower()
                    t_low = str(m["to"]).strip().lower()
                    if (f_low == me_key and t_low == p_key) or (f_low == p_key and t_low == me_key):
                        dm_total += 1
                        if f_low == p_key and m["id"] not in seen:
                            dm_unread += 1
                chats.append({
                    "chat": p_role,
                    "type": "dm",
                    "label": f"DM: {p_role}",
                    "state": (self._members.get(p_key) or {}).get("state", "active"),
                    "total": dm_total,
                    "unread": dm_unread,
                })
            return chats

    def read_chat(self, role: str, with_role: str = "all", unread_only: bool = False) -> List[Dict[str, Any]]:
        """Read messages from '#general' (`with_role='all'`) or a private DM thread with `with_role`."""
        me_key = (str(role or "").strip() or "Subagent").lower()
        target_key = (str(with_role or "all").strip() or "all").lower()
        with self._lock:
            seen = self._read_cursors.setdefault(me_key, set())
            out: List[Dict[str, Any]] = []
            for m in self._messages:
                f_low = str(m["from"]).strip().lower()
                t_low = str(m["to"]).strip().lower()
                if target_key in ("all", "#general", "general"):
                    if t_low != "all":
                        continue
                else:
                    if not ((f_low == me_key and t_low == target_key) or (f_low == target_key and t_low == me_key)):
                        continue
                if unread_only and m["id"] in seen:
                    continue
                seen.add(m["id"])
                out.append(dict(m))
            return out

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

    def unread_summary(self, role: str) -> List[str]:
        """Return human-readable list of chats that have unread messages for `role`."""
        out: List[str] = []
        for ch in self.list_chats(role):
            if ch["unread"] > 0:
                out.append(f"{ch['label']} ({ch['unread']} unread)")
        return out

    # ── UI Helpers (for TeamWorkspaceModal) ──────────────────────────────────

    def list_general_messages(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(m) for m in self._messages if str(m["to"]).strip().lower() == "all"]

    def list_dm_pairs(self) -> List[Dict[str, Any]]:
        """Return all private DM pairs that have at least one message."""
        with self._lock:
            pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for m in self._messages:
                t_low = str(m["to"]).strip().lower()
                if t_low == "all":
                    continue
                f_role = str(m["from"]).strip()
                t_role = str(m["to"]).strip()
                key = tuple(sorted((f_role.lower(), t_role.lower())))
                if key not in pairs:
                    # Preserve canonical display order
                    a_role = (self._members.get(key[0]) or {}).get("role") or (f_role if f_role.lower() == key[0] else t_role)
                    b_role = (self._members.get(key[1]) or {}).get("role") or (t_role if t_role.lower() == key[1] else f_role)
                    pairs[key] = {"a": a_role, "b": b_role, "label": f"{a_role} ↔ {b_role}", "count": 0}
                pairs[key]["count"] += 1
            return list(pairs.values())

    def list_dm_messages(self, role_a: str, role_b: str) -> List[Dict[str, Any]]:
        a_low = str(role_a or "").strip().lower()
        b_low = str(role_b or "").strip().lower()
        with self._lock:
            return [
                dict(m)
                for m in self._messages
                if (str(m["from"]).strip().lower() == a_low and str(m["to"]).strip().lower() == b_low)
                or (str(m["from"]).strip().lower() == b_low and str(m["to"]).strip().lower() == a_low)
            ]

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


class TeamBoardRegistry:
    """Process-wide thread-safe registry of named TeamBoards keyed by (session_id, team_name)."""

    _instance: Optional["TeamBoardRegistry"] = None
    _init_lock = threading.Lock()

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._boards: Dict[Tuple[str, str], TeamBoard] = {}

    @classmethod
    def get_instance(cls) -> "TeamBoardRegistry":
        if cls._instance is None:
            with cls._init_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def get_or_create(self, session_id: str, team_name: str) -> TeamBoard:
        s_key = str(session_id or "default").strip() or "default"
        t_clean = str(team_name or "").strip()
        t_key = t_clean.lower()
        with self._lock:
            key = (s_key, t_key)
            board = self._boards.get(key)
            if board is None:
                board = TeamBoard(team_name=t_clean, session_id=s_key)
                self._boards[key] = board
            return board

    def get(self, session_id: str, team_name: str) -> Optional[TeamBoard]:
        s_key = str(session_id or "default").strip() or "default"
        t_key = str(team_name or "").strip().lower()
        with self._lock:
            return self._boards.get((s_key, t_key))

    def list_session_boards(self, session_id: str) -> List[TeamBoard]:
        s_key = str(session_id or "default").strip() or "default"
        with self._lock:
            return [b for (sk, _tk), b in self._boards.items() if sk == s_key]

    def route_cross_team_dm(
        self,
        session_id: str,
        sender: str,
        sender_team: str,
        recipient: str,
        content: str,
    ) -> bool:
        """Deliver a DM to a recipient residing in another TeamBoard in the same session."""
        s_key = str(session_id or "default").strip() or "default"
        rec_key = str(recipient or "").strip().lower()
        if not rec_key:
            return False
        target_board: Optional[TeamBoard] = None
        with self._lock:
            for (sk, _tk), b in self._boards.items():
                if sk != s_key:
                    continue
                if b.team_name.lower() == str(sender_team or "").strip().lower():
                    continue
                if rec_key in b._members:
                    target_board = b
                    break
        if target_board is not None:
            target_board.send_message(sender, recipient, content, _routed=True)
            return True
        return False

    def clear_session(self, session_id: str) -> None:
        s_key = str(session_id or "default").strip() or "default"
        with self._lock:
            for k in [k for k in self._boards if k[0] == s_key]:
                try:
                    self._boards[k].cancel_all()
                except Exception:
                    pass
                del self._boards[k]
