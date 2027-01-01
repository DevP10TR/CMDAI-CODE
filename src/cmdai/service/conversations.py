"""Conversations of the SDK server: run in the background, stop, queue, survive a restart."""

from __future__ import annotations

import ast
import json
import os
import re
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from ..agent.runner import _strip_xml_tool_calls_clean
from ..core.agent_loop import READ_ONLY_TOOLS
from ..core import sandbox
from ..core.headless import run_headless
from ..core.path_utils import is_within
from ..core.sandbox import is_out_of_workspace_tool
from ..core.secret_store import write_json
from ..core.sessions import clean_title_from_prompt

MODES = ("auto", "plan", "code")
APPROVAL = ["Allow", "Always (auto mode)", "Deny"]
# Live events. A finished message or tool replaces them, so they are not kept.
_TEMPORARY = ("delta", "tool_start")
_ID = re.compile(r"[0-9a-f]{8}")
_COMMANDS = {"command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh"}
_SUBAGENTS = ["subagent", "spawn_subagent", "task"]
_BROWSER = ["browser", "shots", "screenshot"]
# These start programs of this computer outside the sandbox.
_NOT_ISOLATED = ["git_status", "git_diff", "schedule", "bugs", *_BROWSER]
_OPTIONS = ("allowed_tools", "disallowed_tools", "max_turns", "max_budget_usd", "json_schema", "files")


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def compact(value: Any, limit: int = 4000) -> Any:
    """A JSON copy of a tool result that is small enough to send to every client."""
    if isinstance(value, str):
        return value if len(value) <= limit else f"{value[:limit // 2]}\n…\n{value[-limit // 2:]}"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        # A subagent is one step here; its own history stays with it.
        return {str(k): compact(v, limit) for k, v in list(value.items())[:60]
                if k not in ("history", "events", "stream", "system_prompt", "thinking")}
    if isinstance(value, (list, tuple)):
        return [compact(v, limit) for v in value[:120]]
    return str(value)[:limit]


def _args(args: Any) -> str:
    """Tool arguments as text. Long values are cut, but it still reads as a dict."""
    try:
        return str(compact(ast.literal_eval(str(args)), 1500))
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return compact(str(args or ""), 1500)


class Conversation:
    """One chat. Every change goes through the lock of its manager."""

    def __init__(self, cid: str, workdir: str, provider: str = "", model: str = "", mode: str = "auto", title: str = ""):
        self.id = cid
        self.workdir = workdir
        self.provider = provider
        self.model = model
        self.mode = mode
        self.title = title
        self.created = self.updated = time.time()
        self.status = "idle"
        self.run = 0
        self.seq = 0
        self.events: List[Dict[str, Any]] = []
        self.messages: List[Dict[str, Any]] = []
        self.pending: Deque[Dict[str, Any]] = deque()
        self.question: Optional[Dict[str, Any]] = None
        self.abort = False
        self.started = 0.0
        self.worked = 0.0
        self._answered = threading.Event()
        self._answer = ""

    def info(self) -> Dict[str, Any]:
        live = time.time() - self.started if self.started else 0.0
        return {
            "id": self.id, "title": self.title or "New chat", "workdir": self.workdir, "provider": self.provider,
            "model": self.model, "mode": self.mode, "status": self.status, "created": self.created,
            "updated": self.updated, "seconds": round(self.worked + live, 1), "run": self.run,
            "waiting_messages": len(self.pending), "question": self.question, "last_event": self.seq,
        }


class ConversationManager:
    """Runs conversations: a few at once, and only one at a time in the same folder."""

    def __init__(
        self,
        folder: str,
        settings: Callable[[], Dict[str, Any]],
        completion_fn: Optional[Callable[..., Tuple[str, str]]] = None,
        max_running: int = 2,
    ):
        self.folder = os.path.join(folder, "conversations")
        os.makedirs(self.folder, exist_ok=True)
        self.settings = settings
        self.completion_fn = completion_fn
        self.max_running = max(1, int(max_running))
        self.lock = threading.RLock()
        self.items: Dict[str, Conversation] = {}
        self.closed = False
        self._threads: List[threading.Thread] = []
        self._load()

    # ------------------------------------------------------------ files

    def _path(self, cid: str) -> str:
        return os.path.join(self.folder, f"{cid}.json")

    def _load(self) -> None:
        for name in os.listdir(self.folder):
            if not name.endswith(".json") or not _ID.fullmatch(name[:-5]):
                continue
            try:
                with open(os.path.join(self.folder, name), "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                conv = Conversation(name[:-5], data["workdir"], data["provider"], data["model"], data["mode"], data["title"])
                conv.created, conv.updated = data["created"], data["updated"]
                conv.status, conv.run, conv.seq = data["status"], data["run"], data["seq"]
                conv.events, conv.messages, conv.worked = data["events"], data["messages"], data["worked"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            self.items[conv.id] = conv
            if conv.status in ("working", "waiting", "queued"):
                self._finish(conv, "stopped", {"ok": False, "response": "", "error": "The server was closed during the work."})

    def _save(self, conv: Conversation) -> None:
        data = {k: getattr(conv, k) for k in (
            "workdir", "provider", "model", "mode", "title", "created", "updated", "status", "run", "seq", "messages", "worked")}
        data["events"] = [e for e in conv.events if e["type"] not in _TEMPORARY]
        try:
            write_json(self._path(conv.id), data)
        except (OSError, TypeError, ValueError):
            pass  # the chat goes on; only a restart would lose it

    # ----------------------------------------------------------- events

    def _emit(self, conv: Conversation, kind: str, /, **data: Any) -> None:
        with self.lock:
            conv.seq += 1
            conv.updated = time.time()
            conv.events.append({"seq": conv.seq, "run": conv.run, "type": kind, **data})

    def _drop(self, conv: Conversation, kind: str) -> None:
        conv.events = [e for e in conv.events if e["type"] != kind]

    def events(self, cid: str, after: int = 0) -> List[Dict[str, Any]]:
        with self.lock:
            events = self.get(cid).events
            start = len(events)
            while start and events[start - 1]["seq"] > after:
                start -= 1
            return events[start:]

    # ---------------------------------------------------------- actions

    def get(self, cid: str) -> Conversation:
        conv = self.items.get(str(cid))
        if conv is None:
            raise ServiceError("There is no such conversation.", 404)
        return conv

    def list(self) -> List[Dict[str, Any]]:
        with self.lock:
            return [c.info() for c in sorted(self.items.values(), key=lambda c: c.updated, reverse=True)]

    def busy(self) -> int:
        with self.lock:
            return sum(c.status in ("working", "waiting", "queued") for c in self.items.values())

    def allowed_folder(self, workdir: str) -> str:
        path = os.path.realpath(str(workdir or ""))
        if not workdir or not os.path.isdir(path):
            raise ServiceError(f"There is no folder '{workdir}'.")
        if not any(is_within(root, path) for root in self.settings()["folders"]):
            raise ServiceError(f"The folder '{path}' is not allowed. Add it with /folders in cmdai code --sdk.", 403)
        return path

    def create(self, workdir: str, provider: str = "", model: str = "", mode: str = "auto", title: str = "") -> Conversation:
        path = self.allowed_folder(workdir)
        self._check_mode(mode)
        with self.lock:
            cid = uuid.uuid4().hex[:8]
            while cid in self.items:
                cid = uuid.uuid4().hex[:8]
            conv = self.items[cid] = Conversation(cid, path, provider, model, mode, title.strip()[:120])
        return conv

    @staticmethod
    def _check_mode(mode: str) -> None:
        if mode not in MODES:
            raise ServiceError(f"The mode must be one of: {', '.join(MODES)}.")

    def update(self, cid: str, changes: Dict[str, Any]) -> Conversation:
        if "mode" in changes:
            self._check_mode(changes["mode"])
        with self.lock:
            conv = self.get(cid)
            for key in ("mode", "provider", "model", "title"):
                if isinstance(changes.get(key), str):
                    setattr(conv, key, changes[key])
            self._save(conv)
        return conv

    def send(self, cid: str, prompt: str, options: Optional[Dict[str, Any]] = None) -> int:
        """Add a message and return the number of its run. A busy conversation answers it next."""
        text = str(prompt or "").strip()
        if not text:
            raise ServiceError("The message is empty.")
        with self.lock:
            if self.closed:
                raise ServiceError("The server is closing.", 503)
            conv = self.get(cid)
            self.allowed_folder(conv.workdir)
            chosen = {k: v for k, v in (options or {}).items() if k in _OPTIONS and v}
            for name in chosen.get("files") or []:
                if not is_within(conv.workdir, os.path.join(conv.workdir, str(name))):
                    raise ServiceError(f"The file '{name}' is outside the project.", 403)
            busy = conv.status in ("working", "waiting", "queued")
            number = conv.run + len(conv.pending) + 1
            conv.pending.append({"prompt": text, "options": chosen})
            conv.title = conv.title or clean_title_from_prompt(text)
            conv.updated = time.time()
            if not busy:
                conv.status = "queued"
                conv.abort = False
            self._schedule()
            return number

    def stop(self, cid: str) -> bool:
        with self.lock:
            conv = self.get(cid)
            if conv.status not in ("working", "waiting", "queued"):
                return False
            waiting = len(conv.pending)
            if conv.status == "queued":
                conv.run += waiting
                conv.pending.clear()
                self._finish(conv, "stopped", {"ok": False, "response": "", "error": "Stopped by the user."})
            else:
                conv.abort = True
                conv._answered.set()
            return True

    def answer(self, cid: str, question_id: str, answer: str) -> None:
        with self.lock:
            conv = self.get(cid)
            if conv.question is None or conv.question["id"] != str(question_id):
                raise ServiceError("This question is no longer open.", 409)
            conv._answer = str(answer or "")
            conv._answered.set()

    def delete(self, cid: str) -> None:
        with self.lock:
            conv = self.get(cid)
            if conv.status in ("working", "waiting", "queued"):
                raise ServiceError("Stop the conversation first.", 409)
            del self.items[conv.id]
            try:
                os.unlink(self._path(conv.id))
            except FileNotFoundError:
                pass

    def close(self, timeout: float = 10.0) -> None:
        """Stop everything and wait until the agents have ended their commands."""
        with self.lock:
            self.closed = True
            for conv in list(self.items.values()):
                self.stop(conv.id)
            threads = list(self._threads)
        deadline = time.monotonic() + timeout
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    # ------------------------------------------------------------ runs

    def _schedule(self) -> None:
        with self.lock:
            if self.closed:
                return
            running = [c for c in self.items.values() if c.status in ("working", "waiting")]
            # A chat that waits for the user keeps its folder, but not a place among the running ones.
            free = self.max_running - sum(c.status == "working" for c in running)
            for conv in sorted((c for c in self.items.values() if c.status == "queued"), key=lambda c: c.updated):
                if free <= 0:
                    break
                if any(is_within(c.workdir, conv.workdir) or is_within(conv.workdir, c.workdir) for c in running):
                    continue
                conv.status = "working"
                conv.started = time.time()
                running.append(conv)
                free -= 1
                thread = threading.Thread(target=self._work, args=(conv,), name=f"cmdai-chat-{conv.id}", daemon=True)
                self._threads = [t for t in self._threads if t.is_alive()] + [thread]
                thread.start()

    def _finish(self, conv: Conversation, status: str, result: Dict[str, Any]) -> None:
        with self.lock:
            conv.status = status
            conv.question = None
            if conv.started:
                conv.worked += time.time() - conv.started
                conv.started = 0.0
            for kind in _TEMPORARY:
                self._drop(conv, kind)
            self._emit(conv, "result", status=status, **result)
            self._save(conv)

    def _work(self, conv: Conversation) -> None:
        with self.lock:
            task = conv.pending.popleft()
            conv.run += 1
            self._emit(conv, "user", text=task["prompt"])
            self._save(conv)
        started = time.time()
        try:
            res = self._run(conv, task)
        except Exception as exc:  # a broken run must not leave the chat "working" forever
            res = {"ok": False, "response": "", "error": f"{type(exc).__name__}: {exc}"}
        with self.lock:
            stopped = conv.abort
            conv.abort = False
            if stopped:
                conv.run += len(conv.pending)
                conv.pending.clear()
            result = {k: compact(res.get(k), 100_000) for k in ("ok", "response", "error", "structured_output", "stop_reason", "tests")}
            result["tool_calls"] = compact(res.get("tool_calls") or [], 500)
            result["seconds"] = round(time.time() - started, 1)
            self._finish(conv, "stopped" if stopped else "done" if result["ok"] else "failed", result)
            if conv.pending:
                conv.status = "queued"
        self._schedule()

    def _ask(self, conv: Conversation, question: str, options: List[str], kind: str = "question", detail: str = "") -> str:
        with self.lock:
            if conv.abort:
                return ""
            conv._answered.clear()
            conv._answer = ""
            conv.question = {"id": uuid.uuid4().hex[:8], "kind": kind, "text": str(question), "options": list(options or []), "detail": detail}
            conv.status = "waiting"
            self._emit(conv, "question", **conv.question)
        self._schedule()
        conv._answered.wait()
        with self.lock:
            asked, conv.question = conv.question, None
            conv.status = "working"
            answer = "" if conv.abort else conv._answer
            self._emit(conv, "answer", id=asked["id"] if asked else "", kind=kind, text=str(question), answer=answer)
        return answer

    def _guard(self, conv: Conversation, settings: Dict[str, Any], name: str, args: Dict[str, Any], ctx: Any) -> str:
        """Why the server refuses a tool call, or "". Also asked for the tools of subagents."""
        low = str(name or "").lower().strip()
        workdir = str(getattr(ctx, "workdir", conv.workdir))
        if settings.get("read_only") and low not in READ_ONLY_TOOLS and low not in ("ask_user", "todo", "todo_write"):
            return (f"Read-only: '{low}' is not allowed. To allow changes use "
                    'CMDAICode.create(mode="auto") or on_approval=...')
        if not is_within(conv.workdir, workdir):
            return "Subagents may only work in the folder of this conversation."
        blocked = [] if settings["browser"] else _BROWSER
        if sandbox.active():
            blocked = [*blocked, *_NOT_ISOLATED]
            if low in _SUBAGENTS and str(args.get("worktree") or "").lower() not in ("", "false", "0", "no", "off"):
                return "Worktrees are not available in the sandbox."
        if low in blocked:
            return f"The tool '{low}' is turned off on this server."
        if low in _COMMANDS:
            return ""  # the sandbox is what holds a command back, not its text
        outside, why = is_out_of_workspace_tool(low, args, conv.workdir)
        if outside:
            return f"Only the folder of this conversation is allowed: {why}."
        if sandbox.active() and low in ("write", "edit", "multi_edit", "delete"):
            path = str(next((args[k] for k in ("path", "file", "targetfile", "target_file", "filepath", "file_path",
                                              "filename", "file_name", "dest", "target") if args.get(k)), ""))
            if ".git" in re.split(r"[\\/]", path.lower()):
                return "`.git` is read-only in the sandbox."
        return ""

    def _run(self, conv: Conversation, task: Dict[str, Any]) -> Dict[str, Any]:
        settings = self.settings()
        options = dict(task["options"])
        text: List[str] = []
        said: List[str] = []
        tool_started = [0.0]

        def flush() -> None:
            """Replace the streamed pieces of a message with the whole message."""
            clean = _strip_xml_tool_calls_clean("".join(text)).strip()
            text.clear()
            with self.lock:
                self._drop(conv, "delta")
                if clean:
                    said.append(clean)
                    self._emit(conv, "message", text=clean)

        def on_event(event: Dict[str, Any]) -> None:
            kind = event["type"]
            if kind == "text":
                text.append(event["delta"])
                self._emit(conv, "delta", text=event["delta"])
            elif kind == "tool_start":
                flush()
                tool_started[0] = time.time()
                self._emit(conv, "tool_start", tool=event["tool"], args=_args(event.get("args")))
            elif kind == "tool_end" and (event.get("error") or event["tool"] == "tests"):
                # A refused call, or the automatic tests: these have no result of their own.
                with self.lock:
                    self._drop(conv, "tool_start")
                    self._emit(conv, "tool", tool=event["tool"], args="", seconds=0.0,
                               result={"success": event["ok"], "error": event.get("error") or ("" if event["ok"] else "Tests failed.")})
            elif kind == "turn_end":
                flush()
            elif kind == "mcp_error":
                self._emit(conv, "notice", text=f"MCP: {event['error']}")

        def on_tool_result(name: str, args: str, res: Any) -> None:
            with self.lock:
                self._drop(conv, "tool_start")
                self._emit(conv, "tool", tool=name, args=_args(args), result=compact(res),
                           seconds=round(time.time() - tool_started[0], 1))

        def approve(name: str, args: Dict[str, Any]) -> bool:
            if conv.mode != "code":
                return True
            target = str(args.get("cmd") or args.get("command") or args.get("path") or "")
            answer = self._ask(conv, f"Allow {name}?", APPROVAL, "approval", compact(target, 400))
            if answer == APPROVAL[1]:
                self.update(conv.id, {"mode": "auto"})
            return answer in APPROVAL[:2]

        def keep(messages: List[Dict[str, Any]], _cost: float = 0.0) -> None:
            with self.lock:
                conv.messages = [m for m in messages if m.get("role") != "system"]

        def checkpoint(messages: List[Dict[str, Any]], cost: float) -> None:
            with self.lock:
                keep(messages, cost)
                self._save(conv)

        off = list(options.pop("disallowed_tools", []))
        if not settings["browser"]:
            off += _BROWSER
        if not settings["subagents"]:
            off += _SUBAGENTS
        if sandbox.active():
            off += _NOT_ISOLATED
        if not settings["mcp"]:
            off.append("mcp")
        result = run_headless(
            prompt=task["prompt"], workdir=conv.workdir, provider=conv.provider, model=conv.model,
            session_id=conv.id, title=conv.title, mode=conv.mode, resume_messages=conv.messages or None,
            on_event=on_event, on_tool_result=on_tool_result, on_checkpoint=checkpoint, on_messages=keep,
            ask_handler=lambda question, choices, *_: self._ask(conv, question, choices), approve_fn=approve,
            is_aborted=lambda: conv.abort, disallowed_tools=off, mcp_servers=settings["mcp"],
            runner_guard=lambda name, args, ctx: self._guard(conv, settings, name, args, ctx),
            extra_instructions=sandbox.instructions(), auto_tests_enabled=not sandbox.active(),
            completion_fn=self.completion_fn, **options,
        )
        flush()
        response = str(result.get("response") or "")
        if response and response not in said:
            self._emit(conv, "message", text=response)
        return result
