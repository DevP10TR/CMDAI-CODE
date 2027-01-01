import os
import re
import time
import subprocess
import tempfile
import threading
from typing import Dict, Any, Optional, List, Callable, Tuple

from ..core import shell
from ..core.path_utils import from_bash_path


def _decode_log_bytes(data: bytes) -> str:
    """Decode subprocess log bytes safely across UTF-8 and Windows codepages."""
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # Bash writes UTF-8 and some Windows programs their own codepage, so each line decides for itself.
    return "".join(_decode_line(line) for line in data.splitlines(keepends=True))


def _decode_line(line: bytes) -> str:
    for enc in ("utf-8", "cp1250", "cp852"):
        try:
            return line.decode(enc)
        except UnicodeDecodeError:
            continue
    return line.decode("utf-8", errors="replace")


def _extract_redirected_log_path(cmd: str, cwd: str = "") -> Optional[str]:
    """Detect shell output redirection like `> dev2.log` or `>> app.log` and resolve it."""
    if not cmd:
        return None
    base_dir = os.path.abspath(cwd) if cwd and os.path.isdir(cwd) else os.getcwd()
    # Check if command begins with `cd /d <dir> && ...`
    for sub_cmd in re.split(r"&&|;", cmd):
        m_cd = re.match(r"^\s*cd(?:\s+/d)?\s+([^\r\n]+)$", sub_cmd.strip(), flags=re.IGNORECASE)
        if m_cd:
            target_dir = from_bash_path(m_cd.group(1).strip().strip('"\''))
            cand = target_dir if os.path.isabs(target_dir) else os.path.normpath(os.path.join(base_dir, target_dir))
            if os.path.isdir(cand):
                base_dir = cand
    # Match `> path`, `>> path`, `1> path` (avoiding `2>&1` and `>&1`)
    matches = re.findall(r"(?:^|[\s&])(?:1)?>>?\s*(?!&)([^\s;&|\"'>]+|\"[^\"]+\")", cmd)
    for raw_target in reversed(matches):
        t = from_bash_path(raw_target.strip().strip('"\''))
        if not t or t.lower() in ("nul", "/dev/null"):
            continue
        p = t if os.path.isabs(t) else os.path.normpath(os.path.join(base_dir, t))
        if os.path.isfile(p):
            return p
    return None


def _read_tail_file(path: str, max_lines: int = 50) -> str:
    try:
        if not path or not os.path.isfile(path):
            return ""
        with open(path, "rb") as f:
            raw = f.read()
        txt = _decode_log_bytes(raw)
        if not txt:
            return ""
        lines = txt.splitlines(keepends=True)
        return "".join(lines[-max_lines:])
    except Exception:
        return ""


class BackgroundTask:
    def __init__(self, task_id: str, cmd: str, proc: subprocess.Popen, log_path: str, session_id: str = "", cwd: str = ""):
        self.task_id = task_id
        self.cmd = cmd
        self.proc = proc
        self.log_path = log_path
        self.session_id = session_id
        self.cwd = cwd
        self.start_time = time.time()

    def is_running(self) -> bool:
        return self.proc.poll() is None

    def poll(self) -> Optional[int]:
        return self.proc.poll()

    def kill(self) -> bool:
        try:
            if self.is_running():
                shell.kill_tree(self.proc)
                return True
        except Exception:
            pass
        return False

    def read_logs(self, max_lines: int = 50) -> str:
        txt = _read_tail_file(self.log_path, max_lines=max_lines)
        if txt.strip():
            return txt
        redir = _extract_redirected_log_path(self.cmd, self.cwd)
        if redir:
            tail = _read_tail_file(redir, max_lines=max_lines)
            if tail.strip():
                return f"[tail: {os.path.basename(redir)}]\n{tail}"
        return ""


class BackgroundTaskManager:
    _instance: Optional["BackgroundTaskManager"] = None

    def __init__(self):
        self.tasks: Dict[str, BackgroundTask] = {}
        self.subagents: Dict[str, Dict[str, Any]] = {}
        self._foreground_logs: Dict[str, Dict[str, str]] = {}
        self._fg_lock = threading.Lock()
        self._notified_tasks: set = set()
        self._counter: int = 0

    @classmethod
    def get_instance(cls) -> "BackgroundTaskManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def has_finished_notifications(self, session_id: str = "") -> bool:
        for tid, t in list(self.tasks.items()):
            if session_id and str(getattr(t, "session_id", "") or "") != session_id:
                continue
            if not t.is_running() and tid not in self._notified_tasks:
                return True
        for sid, s in list(self.subagents.items()):
            if session_id and str(s.get("session_id") or "") != session_id:
                continue
            if s.get("background") and s.get("status") != "running" and sid not in self._notified_tasks:
                return True
        return False

    def get_finished_notifications(self, session_id: str = "") -> List[str]:
        notifications = []
        for tid, t in list(self.tasks.items()):
            if session_id and str(getattr(t, "session_id", "") or "") != session_id:
                continue
            if not t.is_running() and tid not in self._notified_tasks:
                self._notified_tasks.add(tid)
                code = t.poll()
                logs = t.read_logs(max_lines=40)
                msg = (
                    f'<tool_response name="background_task" id="{tid}">\n'
                    f"[Background command '{t.cmd}' ({tid}) has finished with exit code {code}]\n"
                )
                if logs.strip():
                    out_text = logs.strip()
                    if len(out_text) > 2000:
                        out_text = "... [older logs truncated]\n" + out_text[-2000:]
                    msg += f"Output (tail):\n{out_text}\n"
                msg += (
                    "Instructions: Give the user a brief, concise 1-2 sentence summary of what this background task accomplished. "
                    "DO NOT dump or repeat raw logs verbatim unless the user specifically asked for them. "
                    "If follow-up steps are required, proceed with them directly.\n</tool_response>"
                )
                notifications.append(msg)
        for sid, s in list(self.subagents.items()):
            if session_id and str(s.get("session_id") or "") != session_id:
                continue
            if s.get("background") and s.get("status") != "running" and sid not in self._notified_tasks:
                self._notified_tasks.add(sid)
                role = s.get("role", "Subagent")
                status = s.get("status", "finished")
                res = s.get("result") or ""
                msg = (
                    f'<tool_response name="background_subagent" id="{sid}">\n'
                    f"[Background subagent '{role}' ({sid}) has {status}]\n"
                )
                if str(res).strip():
                    msg += f"Report:\n{str(res).strip()}\n"
                msg += (
                    "Instructions: Give the user a concise summary in your own words of the subagent's findings. "
                    "DO NOT dump raw walls of text.\n</tool_response>"
                )
                notifications.append(msg)
        return notifications

    def register_foreground(self, cmd: str, log_path: str, cwd: str = "") -> None:
        with self._fg_lock:
            self._foreground_logs[log_path] = {"cmd": cmd, "log_path": log_path, "cwd": cwd}

    def unregister_foreground(self, log_path: str) -> None:
        with self._fg_lock:
            self._foreground_logs.pop(log_path, None)

    def read_live_output(self, task_id: str = "", cmd: str = "", max_lines: int = 50) -> Tuple[str, str]:
        """Return (output_text, source_label) for a running background or foreground command."""
        if task_id and task_id in self.tasks:
            t = self.tasks[task_id]
            return t.read_logs(max_lines=max_lines), task_id

        cmd_norm = " ".join((cmd or "").split()).lower()
        if cmd_norm:
            for tid, t in reversed(list(self.tasks.items())):
                if " ".join((t.cmd or "").split()).lower() == cmd_norm:
                    return t.read_logs(max_lines=max_lines), tid

            with self._fg_lock:
                fg_items = list(self._foreground_logs.values())
            for entry in reversed(fg_items):
                e_cmd = " ".join((entry.get("cmd") or "").split()).lower()
                if e_cmd == cmd_norm or (cmd_norm and cmd_norm in e_cmd):
                    lp = entry.get("log_path", "")
                    txt = _read_tail_file(lp, max_lines=max_lines)
                    if txt.strip():
                        return txt, "foreground"
                    redir = _extract_redirected_log_path(entry.get("cmd", ""), entry.get("cwd", ""))
                    if redir:
                        tail = _read_tail_file(redir, max_lines=max_lines)
                        if tail.strip():
                            return f"[tail: {os.path.basename(redir)}]\n{tail}", os.path.basename(redir)
                    return "", "foreground"
        return "", ""

    def spawn(self, cmd: str, cwd: str, session_id: str = "") -> Dict[str, Any]:
        if not shell.find_bash():
            return {"success": False, "cmd": cmd, "error": shell.MISSING_BASH}
        self._counter += 1
        task_id = f"task_{self._counter}"
        temp_dir = tempfile.gettempdir()
        log_path = os.path.join(temp_dir, f"cmdai_bg_{task_id}.log")
        log_file = open(log_path, "wb")

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["NO_COLOR"] = "1"

        proc = shell.popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        bg_task = BackgroundTask(task_id, cmd, proc, log_path, session_id=session_id, cwd=cwd)
        self.tasks[task_id] = bg_task
        return {
            "success": True,
            "background": True,
            "task_id": task_id,
            "pid": proc.pid,
            "cmd": cmd,
            "log_path": log_path,
        }

    def adopt(self, cmd: str, proc: subprocess.Popen, log_path: str, session_id: str = "", cwd: str = "") -> Dict[str, Any]:
        self._counter += 1
        task_id = f"task_{self._counter}"
        bg_task = BackgroundTask(task_id, cmd, proc, log_path, session_id=session_id, cwd=cwd)
        self.tasks[task_id] = bg_task
        return {
            "success": True,
            "background": True,
            "task_id": task_id,
            "pid": proc.pid,
            "cmd": cmd,
            "log_path": log_path,
        }

    def list_tasks(self) -> List[Dict[str, Any]]:
        res = []
        for tid, t in self.tasks.items():
            running = t.is_running()
            rc = t.poll()
            res.append({
                "task_id": tid,
                "session_id": str(getattr(t, "session_id", "") or ""),
                "cmd": t.cmd,
                "status": "running" if running else f"finished (code {rc})",
                "running": running,
                "returncode": rc,
                "elapsed": round(time.time() - t.start_time, 1),
            })
        return res

    def kill_task(self, task_id: str) -> bool:
        t = self.tasks.get(task_id)
        if t:
            return t.kill()
        return False

    def get_task(self, task_id: str) -> Optional[BackgroundTask]:
        return self.tasks.get(task_id)

    def active_background(self, session_id: Optional[str] = None) -> List[str]:
        """One key per thing still working in the background: what `&bg N` counts.

        A team counts once, and a subagent that is done no longer counts even
        while its report waits for the rest of the batch.
        """
        want = str(session_id or "").strip()

        def _ours(owner: Any) -> bool:
            owner = str(owner or "").strip()
            return not want or not owner or owner == want

        keys = [
            tid for tid, t in list(self.tasks.items())
            if t.is_running() and _ours(getattr(t, "session_id", ""))
        ]
        for sid, s in list(self.subagents.items()):
            if not s.get("background") or s.get("status") != "running" or s.get("done"):
                continue
            if not _ours(s.get("session_id")):
                continue
            team = str(s.get("team") or s.get("team_name") or "").strip().lower()
            key = f"team:{team}" if team else sid
            if key not in keys:
                keys.append(key)
        return keys

    def has_active_background(self, session_id: Optional[str] = None) -> bool:
        return bool(self.active_background(session_id))

    def register_subagent(
        self,
        sid: str,
        role: str,
        task: str,
        background: bool = False,
        session_id: str = "",
        cancel_cb: Optional[Callable[[], None]] = None,
    ) -> None:
        self.subagents[sid] = {
            "subagent_id": sid,
            "session_id": session_id,
            "role": role,
            "task": task,
            "start_time": time.time(),
            "status": "running",
            "result": None,
            "background": background,
            "abort_requested": False,
            "cancel_cb": cancel_cb,
        }

    def mark_subagent_background(self, sid: str) -> None:
        if sid in self.subagents:
            self.subagents[sid]["background"] = True

    def update_subagent_tool(self, sid: str, tool: str, target: str = "") -> None:
        if sid in self.subagents:
            self.subagents[sid]["current_tool"] = tool
            self.subagents[sid]["tool_target"] = target

    def update_subagent_stream(self, sid: str, stream: Any) -> None:
        if sid in self.subagents:
            self.subagents[sid]["stream"] = stream

    def get_subagent_stream(self, sid: str) -> Any:
        return (self.subagents.get(sid) or {}).get("stream")

    def finish_subagent(self, sid: str, status: str = "finished", result: Any = None) -> None:
        if sid in self.subagents:
            self.subagents[sid]["status"] = status
            self.subagents[sid]["result"] = result

    def mark_subagent_done(self, sid: str) -> None:
        """Its own work has ended, but its report comes with the rest of the batch.

        The status stays "running" until then: a finished status sends the
        report to the lead agent, and there is no report yet.
        """
        if sid in self.subagents:
            self.subagents[sid]["done"] = True

    def is_subagent_working(self, sid: str) -> bool:
        s = self.subagents.get(sid)
        return bool(s and s.get("status") == "running" and not s.get("done"))

    def cancel_subagent(self, sid: str) -> bool:
        """Cancel a running subagent immediately."""
        s = self.subagents.get(sid)
        if s:
            s["status"] = "cancelled"
            s["abort_requested"] = True
            cb = s.get("cancel_cb")
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass
            return True
        return False

    def is_subagent_cancelled(self, sid: str) -> bool:
        s = self.subagents.get(sid)
        if s:
            return bool(s.get("abort_requested") or s.get("status") in ("cancelled", "stopped"))
        return False

    def cancel_all_for_session(self, session_id: str) -> int:
        """Cancel all running subagents and tasks for a given session."""
        cancelled_count = 0
        sid_str = str(session_id or "").strip()
        for sid, s in list(self.subagents.items()):
            if not sid_str or str(s.get("session_id") or "") == sid_str:
                if s.get("status") == "running":
                    self.cancel_subagent(sid)
                    cancelled_count += 1
        for tid, t in list(self.tasks.items()):
            if not sid_str or str(getattr(t, "session_id", "") or "") == sid_str:
                if t.is_running():
                    t.kill()
                    cancelled_count += 1
        return cancelled_count

    def list_subagents(self) -> List[Dict[str, Any]]:
        res = []
        for sid, s in list(self.subagents.items()):
            res.append({
                "subagent_id": sid,
                "session_id": str(s.get("session_id") or ""),
                "role": s["role"],
                "task": s["task"],
                "status": "finished" if s.get("done") and s["status"] == "running" else s["status"],
                "elapsed": round(time.time() - s["start_time"], 1),
                "background": bool(s.get("background", False)),
                "team": str(s.get("team") or s.get("team_name") or ""),
            })
        return res

    def get_subagent(self, sid: str) -> Optional[Dict[str, Any]]:
        return self.subagents.get(sid)
