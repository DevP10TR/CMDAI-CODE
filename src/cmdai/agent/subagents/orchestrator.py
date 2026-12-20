import os
import threading
import time
from itertools import count
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Any, Callable, Optional, Tuple
from .models import SubagentTask, SubagentProgress, SubagentResult


class _QueuedSemaphore:
    """Semaphore that reports 1-based queue position when all slots are busy."""

    def __init__(self, limit: int) -> None:
        self._sem = threading.Semaphore(max(1, int(limit)))
        self._lock = threading.Lock()
        self._waiters = 0

    def acquire_with_position(self, on_queued: Optional[Callable[[int], None]] = None) -> None:
        if self._sem.acquire(blocking=False):
            return
        with self._lock:
            self._waiters += 1
            pos = self._waiters
        if on_queued is not None:
            try:
                on_queued(pos)
            except Exception:
                pass
        try:
            self._sem.acquire()
        finally:
            with self._lock:
                self._waiters = max(0, self._waiters - 1)

    def release(self) -> None:
        self._sem.release()


_COMMAND_SEMAPHORE = _QueuedSemaphore(6)
_BROWSER_SEMAPHORE = _QueuedSemaphore(1)
_READ_ONLY_SINGLEFLIGHT_TOOLS = frozenset({"read", "ls", "glob", "search", "code_search"})
_WRITE_LOCK_TOOLS = frozenset({"write", "edit"})
_SHELL_CMD_TOOLS = frozenset({"command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec"})
_BROWSER_TOOLS = frozenset({"browser", "screenshot", "shots"})


class _FileWriteLockManager:
    """Thread-safe per-path write lock so concurrent edits to the same file serialize cleanly."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: Dict[str, threading.Lock] = {}

    def _norm_key(self, workdir: str, raw_path: str) -> str:
        p = str(raw_path or "").strip()
        if not p:
            return ""
        if not os.path.isabs(p) and workdir:
            p = os.path.join(workdir, p)
        return os.path.normcase(os.path.abspath(os.path.normpath(p)))

    def acquire(self, workdir: str, raw_path: str) -> Optional[threading.Lock]:
        key = self._norm_key(workdir, raw_path)
        if not key:
            return None
        with self._guard:
            lk = self._locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._locks[key] = lk
        lk.acquire()
        return lk


class _SingleFlightToolCache:
    """Deduplicate identical concurrent read-only/command tool calls and cache briefly (2s)."""

    def __init__(self, ttl_seconds: float = 2.0) -> None:
        self._ttl = ttl_seconds
        self._guard = threading.Lock()
        self._inflight: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
        self._cache: Dict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = {}

    @staticmethod
    def make_key(cname: str, cargs: Dict[str, Any], workdir: str) -> Tuple[Any, ...]:
        norm_wd = os.path.normcase(os.path.abspath(workdir or "."))
        items = tuple(sorted((str(k), str(v)) for k, v in (cargs or {}).items()))
        return (cname.lower(), norm_wd, items)

    def invalidate_path(self, workdir: str, raw_path: str) -> None:
        if not raw_path:
            return
        norm_wd = os.path.normcase(os.path.abspath(workdir or "."))
        p = str(raw_path).strip()
        abs_p = os.path.normcase(os.path.abspath(os.path.join(norm_wd, p) if not os.path.isabs(p) else p))
        base = os.path.basename(abs_p)
        with self._guard:
            for k in list(self._cache.keys()):
                if k[1] == norm_wd or any(base and base in str(val) for _, val in k[2]):
                    self._cache.pop(k, None)

    def run(
        self,
        key: Tuple[Any, ...],
        fn: Callable[[], Dict[str, Any]],
        allow_ttl_cache: bool = True,
    ) -> Dict[str, Any]:
        now = time.monotonic()
        leader = False
        slot: Dict[str, Any]
        with self._guard:
            if allow_ttl_cache:
                cached = self._cache.get(key)
                if cached is not None:
                    ts, res = cached
                    if (now - ts) <= self._ttl:
                        return dict(res)
                    self._cache.pop(key, None)
            existing = self._inflight.get(key)
            if existing is not None:
                slot = existing
            else:
                slot = {"event": threading.Event(), "result": None, "error": None}
                self._inflight[key] = slot
                leader = True

        if not leader:
            slot["event"].wait(timeout=120.0)
            if slot["error"] is not None:
                raise slot["error"]
            res = slot["result"]
            return dict(res) if isinstance(res, dict) else {"success": False, "error": "empty singleflight result"}

        try:
            res = fn()
            with self._guard:
                slot["result"] = res
                if allow_ttl_cache and isinstance(res, dict) and res.get("success", True) and "error" not in res:
                    self._cache[key] = (time.monotonic(), dict(res))
                self._inflight.pop(key, None)
                slot["event"].set()
            return dict(res) if isinstance(res, dict) else res
        except Exception as exc:
            with self._guard:
                slot["error"] = exc
                self._inflight.pop(key, None)
                slot["event"].set()
            raise


_FILE_WRITE_LOCKS = _FileWriteLockManager()
_SINGLE_FLIGHT_CACHE = _SingleFlightToolCache(ttl_seconds=2.0)

# Subagents get every tool the lead agent has, except "subagent" itself (see
# run_subagent, which discards it from the allowlist). "agent_note" is added
# here because it only makes sense from inside a subagent.
SUBAGENT_AVAILABLE_TOOLS = [
    "read",
    "edit",
    "write",
    "command",
    "ls",
    "glob",
    "search",
    "scratch",
    "todo",
    "tasks",
    "ask",
    "web",
    "code_search",
    "bugs",
    "mcps",
    "screenshot",
    "vision",
    "browser",
    "agent_note",
    "team_message",
    "team_tasks",
]

def _format_tool_snippet(cname: str, res: Dict[str, Any]) -> str:
    if not res.get("success", True) or "error" in res:
        return f"ERROR: {res.get('error') or res.get('stderr') or 'Execution failed'}"
    if cname == "read":
        return str(res.get("content", ""))
    elif cname == "ls":
        entries = res.get("entries", [])
        if not entries:
            return "(Directory is empty)"
        lines = []
        for e in entries:
            t = "[DIR] " if e.get("type") == "dir" else "      "
            lines.append(f"{t}{e.get('name')}")
        return "\n".join(lines)
    elif cname == "glob":
        matches = res.get("matches", [])
        if not matches:
            return "(No files matched pattern)"
        return "\n".join(matches)
    elif cname in ("search", "code_search"):
        if "symbols" in res:
            syms = res.get("symbols", [])
            return "\n".join(f"{s.get('filepath')}:{s.get('start_line')} [{s.get('symbol_type')}] {s.get('signature')}" for s in syms) or "(No symbols found)"
        results = res.get("results", [])
        if not results:
            return "(No text matches found)"
        return "\n".join(f"{m.get('file')}:{m.get('line')}: {m.get('content')}" for m in results[:25])
    elif cname == "command":
        out = (res.get("stdout") or "") + "\n" + (res.get("stderr") or "")
        return out.strip() or f"Command finished with return code {res.get('returncode', 0)}"
    elif cname == "web":
        results = res.get("results", [])
        if results:
            return "\n".join(f"{r.get('title')}: {r.get('snippet')} ({r.get('url')})" for r in results[:5])
        return str(res.get("content", ""))[:1500] or "Done"
    elif cname in ("edit", "write"):
        return f"Successfully updated {res.get('path', '')}"
    elif cname == "agent_note":
        note = str(res.get("note", "")).strip()
        return f"Note recorded for the lead agent: {note}" if note else "Note recorded for the lead agent."
    elif cname == "team_message":
        if "messages" in res:
            msgs = res.get("messages") or []
            if not msgs:
                return "(No new team messages)"
            return "\n".join(f"[{m.get('from')} -> {m.get('to')}]: {m.get('content')}" for m in msgs)
        m = res.get("message") or {}
        return f"Team message sent to {m.get('to', 'all')}: {m.get('content', '')}"
    elif cname == "team_tasks":
        if "tasks" in res:
            ts = res.get("tasks") or []
            if not ts:
                return "(No shared team tasks)"
            return "\n".join(
                f"#{t.get('id')} [{t.get('status')}]"
                + (f" (@{t.get('owner')})" if t.get("owner") else "")
                + f" {t.get('title')}"
                + (f" — {t.get('result')}" if t.get("result") else "")
                for t in ts
            )
        t = res.get("task") or {}
        return f"Team task #{t.get('id', '?')} [{t.get('status', '')}]: {t.get('title', '')}"
    elif cname in ("bugs", "tool_bugs"):
        errors = res.get("errors", {})
        if not errors:
            return "0 syntax errors found."
        lines = []
        for f, errs in errors.items():
            lines.append(f"{f}:")
            for e in errs:
                lines.append(f"  - {e}")
        return "\n".join(lines)
    elif "content" in res:
        return str(res["content"])
    elif "summary" in res:
        return str(res["summary"])
    return "OK"


class SubagentOrchestrator:

    def __init__(self, engine=None):
        self.engine = engine

    def build_task(self, name: str, system: str, goal: str, tools: Optional[List[str]] = None) -> SubagentTask:
        return SubagentTask(
            role=(name or "Subagent").strip()[:60],
            goal=(goal or "").strip(),
            system_prompt=(system or "").strip(),
            tools=list(tools or SUBAGENT_AVAILABLE_TOOLS),
        )

    def is_local_model(self) -> bool:
        if not self.engine:
            return True
        provider = getattr(self.engine, "active_provider", None) or getattr(self.engine, "current_provider", "local_gguf")
        if provider in ("local_gguf", "local", "llama_cpp", "ollama"):
            return True
        return False

    def run_subagent(
        self,
        task: SubagentTask,
        model_call: Optional[Callable[[List[Dict[str, Any]], SubagentTask], str]] = None,
        tool_executor: Optional[Callable[[str, Dict[str, str]], Dict[str, Any]]] = None,
        max_turns: Optional[int] = None,
        on_progress: Optional[Callable[[SubagentProgress], None]] = None
    ) -> SubagentResult:
        allowed = set(t.lower() for t in (task.tools or SUBAGENT_AVAILABLE_TOOLS))
        if getattr(task, "team_board", None) is not None:
            allowed.add("team_message")
            allowed.add("message_list")
            allowed.add("team_tasks")
        allowed.discard("subagent")
        allowed.discard("spawn_subagent")
        allowed.discard("task")
        allowed.discard("tasks")
        allowed.discard("bg_task")
        allowed.discard("background_task")
        raw_workdir = task.context.get("workdir", ".") if isinstance(task.context, dict) else "."
        if not raw_workdir or raw_workdir == ".":
            raw_workdir = os.getcwd()
        workdir = os.path.abspath(raw_workdir)

        try:
            from ...core.settings import get_settings
            browser_ok = bool((get_settings().config.get("browser") or {}).get("enabled", False))
        except Exception:
            browser_ok = False
        browser_line = (
            "- Browser (autonomous): <tool:browser url=\"https://... or src/index.html\" task=\"what to open, click and inspect\" />\n"
            if browser_ok else ""
        )
        browser_rule = (
            "4. NO EXTERNAL GUI APPS: NEVER launch or automate external GUI applications or a browser through commands (msedge, chrome, firefox, playwright). "
            "To inspect a web page, use the dedicated <tool:browser ... /> tool; it runs an isolated headless browser and returns a report.\n"
            if browser_ok else
            "4. NO GUI APPS OR BROWSERS: NEVER attempt to launch, search for, or automate external GUI applications, web browsers (such as msedge, chrome, firefox), or web servers. You cannot interact with graphical windows.\n"
        )

        team_board = getattr(task, "team_board", None)
        if team_board is not None:
            t_name_lbl = f' "{team_board.team_name}"' if getattr(team_board, "team_name", "") else ""
            roster_names = [m["role"] for m in team_board.list_members()]
            roster_str = ", ".join(roster_names) if roster_names else task.role
            team_lines = (
                f"- Team{t_name_lbl} Collaboration (members: {roster_str}):\n"
                "  - List Chats (general + private DMs + unread counts): <tool:message_list /> or <tool:team_message action=\"list\" />\n"
                "  - Read Chat: <tool:team_message action=\"read\" with=\"Role|all\" />\n"
                "  - Send Private DM or Group Message: <tool:team_message to=\"Role|all\" text=\"...\" /> (sending a DM to an idle teammate wakes them up!)\n"
                "  - Team Tasks: <tool:team_tasks action=\"list|add|claim|complete\" id=\"1\" title=\"...\" result=\"...\" />\n"
            )
        else:
            team_lines = ""
        system_content = (
            f"You are {task.role}, a specialized autonomous subagent.\n"
            f"{task.system_prompt}\n\n"
            f"Workspace directory: {workdir}\n"
            "CRITICAL WORKSPACE CONSTRAINT:\n"
            f"- You MUST work exclusively within this workspace directory: {workdir}\n"
            "- All file paths (reads, edits, writes, globs, searches) are strictly relative to this workspace directory.\n"
            "- NEVER read, inspect, or reference files outside this workspace directory.\n\n"
            "You have full direct access to inspect the project and local filesystem using XML tags:\n"
            "- List Directory: <tool:ls path=\".\" />\n"
            "- Find Files: <tool:glob pattern=\"*.*\" dir=\".\" />\n"
            "- Read File: <tool:read path=\"relative/path.ext\" />\n"
            "- Search Text: <tool:search query=\"term\" path=\".\" />\n"
            "- Web Search: <tool:web query=\"query\" />\n"
            "- Symbol Search: <tool:code_search query=\"symbol\" />\n"
            "- Run Command: <tool:command cmd=\"command\" />\n"
            "- Scratchpad: <tool:scratch action=\"add\" note=\"...\" />\n"
            "- Note To Lead Agent: <tool:agent_note text=\"...\" />\n"
            f"{team_lines}\n"
            f"{browser_line}"
            "CRITICAL INSTRUCTIONS:\n"
            "1. WORK LIKE A REAL AUTONOMOUS AGENT IN A CHAT: Converse and explain your actions just like in a normal chat. Always write explanations, thoughts, and commentary before your tool calls (e.g. what you are going to check, what you just discovered from the previous tool, and what you plan to do next).\n"
            "2. EXECUTE REAL TOOLS FOR EVERY ACTION: Whenever you state that you are going to check, list, read, or search something, you MUST IMMEDIATELY EMIT the corresponding <tool:...> XML tag in that exact turn! NEVER write about checking a file or directory without actually executing the tool. NEVER imagine, assume, or fabricate tool results — wait for the real result.\n"
            "3. DIRECT INSPECTION: You MUST use <tool:read> and <tool:glob> to inspect files directly. Never search disk paths or write PowerShell probe scripts when <tool:read> can read the file.\n"
            f"{browser_rule}"
            "5. NEVER SPAWN SUBAGENTS OR BACKGROUND TASKS: You CANNOT spawn other subagents or background tasks. NEVER emit <tool:subagent> tags or background commands. Execute your assignment yourself directly.\n"
            "6. Never claim you do not have access to files, filesystem, or tools — use <tool:ls path=\".\"/> or <tool:glob pattern=\"*.*\"/> to inspect the files.\n"
            "7. FINAL REPORT: Once you have gathered sufficient findings, conclude with a thorough, well-structured final report answering the task with concrete recommendations, line numbers, and conclusions.\n"
            "8. Send <tool:agent_note text=\"...\" /> as soon as you find something the lead agent should know about, so it is not waiting for your report at the end.\n"
        )
        history: List[Dict[str, Any]] = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": task.goal}
        ]
        findings: List[str] = []
        last_text = ""
        # Tool activity in call order, as real dicts. The TUI replays these into
        # the same ToolBlock widgets the lead agent's chat uses.
        events: List[Dict[str, Any]] = []

        import time as _time
        _t0 = _time.monotonic()
        try:
            from ...core.custom_extensions import run_subagent_hooks
            run_subagent_hooks(workdir, "SubagentStart", task.role, goal=task.goal)
        except Exception:
            pass

        def _emit(status: str, tool: str = "", arg: str = "", thought: str = "", note: str = "") -> None:
            sid = str((getattr(task, "context", {}) or {}).get("subagent_id") or "")
            try:
                from .stream import stream_from_task
                stream = stream_from_task(task, task.role)
                if stream is not None:
                    stream.append(
                        "status",
                        status=status,
                        tool=tool,
                        arg=arg,
                        thought=thought,
                        note=note,
                    )
                    try:
                        from ..tasks import BackgroundTaskManager
                        if sid:
                            BackgroundTaskManager.get_instance().update_subagent_stream(sid, stream)
                    except Exception:
                        pass
            except Exception:
                pass
            if on_progress:
                try:
                    elapsed_now = max(0.0, _time.monotonic() - _t0)
                    is_terminal = status in ("completed", "failed", "cancelled")
                    on_progress(SubagentProgress(
                        role=task.role,
                        status=status,
                        current_tool=tool,
                        tool_arg=arg,
                        thought=thought,
                        goal=task.goal,
                        system_prompt=task.system_prompt,
                        history=list(history) if is_terminal else [],
                        findings=list(findings) if is_terminal else [],
                        note=note,
                        events=(list(events) + list(getattr(task, "events", []) or [])) if is_terminal else [],
                        elapsed=elapsed_now,
                        subagent_id=sid,
                        stream=stream,
                    ))
                except Exception:
                    pass

        _emit("running", "loading model", "…", f"Subagent {task.role} started.")
        if model_call is None:
            _emit("failed", thought="No model backend wired.")
            return SubagentResult(role=task.role, summary=f"{task.role}: no model backend available.", findings=[], history=history, system_prompt=task.system_prompt, notes=list(task.notes), success=False, status="failed")

        # One argument or two. The protocol carries the task so a backend with
        # server-side tools can attribute what ran; a backend from before that
        # still takes only the history. Checked once, not per turn, and by
        # signature rather than by catching TypeError - which would also
        # swallow a real bug raised inside the call.
        _takes_task = False
        if model_call is not None:
            try:
                import inspect as _inspect
                _takes_task = len(_inspect.signature(model_call).parameters) >= 2
            except (TypeError, ValueError):
                _takes_task = False

        was_aborted = False
        failed_tool_counts = {}
        consecutive_tool_failures = 0

        try:
            for _turn_idx in count():
                if max_turns is not None and _turn_idx >= max_turns:
                    break
                if getattr(task, "abort_requested", False):
                    was_aborted = True
                    last_text = "Subagent was cancelled."
                    break

                sub_history = list(history)
                if len(sub_history) > 20:
                    # Keep the system prompt, the task, and a longer tail of tool
                    # results. The old cap of 8 (last 6) threw away most tool output,
                    # so a subagent doing real work kept re-reading the same files.
                    sub_history = [sub_history[0], sub_history[1]] + sub_history[-18:]
                try:
                    # The task travels with the call, so a model backend that runs
                    # its own tools server-side can attribute what ran to the
                    # subagent it ran for. A bare history cannot say that, which is
                    # how server-side tool calls used to vanish: the loop only
                    # understood `<tool:...>` tags in the text, and a model that
                    # calls native tools instead emits none.
                    text = (model_call(sub_history, task) if _takes_task
                            else model_call(sub_history)) or ""
                except Exception as e:
                    last_text = f"Subagent {task.role} model error: {e}"
                    break

                if getattr(task, "abort_requested", False):
                    was_aborted = True
                    last_text = "Subagent was cancelled."
                    break

                if not text.strip():
                    has_prior_work = bool(events) or bool(
                        str(getattr(task, "thinking", "") or "").strip()
                    )
                    if has_prior_work:
                        history.append({
                            "role": "user",
                            "content": (
                                "You produced only reasoning. Now perform the next "
                                "concrete step: emit a tool call (e.g. "
                                "<tool:ls path=\".\" />) or, if the task is complete, "
                                "write the final report."
                            ),
                        })
                        continue
                    last_text = f"Subagent {task.role} model error: empty response"
                    break
                if any(text.startswith(p) for p in ("⚠", "Connection error:", "API key required")):
                    last_text = f"Subagent {task.role} model error: {text}"
                    break
                last_text = text
                calls = self._extract_calls(text)
                history.append({"role": "assistant", "content": last_text})
                if not calls:
                    # The lead agent treats "Let me start by..." as an announcement,
                    # not an answer, and nudges the model to act.  Do the same here
                    # instead of ending the subagent on its first intent-only turn.
                    premature = False
                    try:
                        from ...core.agent_loop import is_premature_intent_stop
                        premature = bool(is_premature_intent_stop(
                            last_text,
                            task.goal,
                            turn=_turn_idx + 1,
                            tools_ran_this_turn=len(events),
                        ))
                    except Exception:
                        premature = False
                    if premature:
                        history.append({
                            "role": "user",
                            "content": (
                                "Continue with the actual tool call; do not stop at "
                                "announcing intent. Emit the next real <tool:...> call now."
                            ),
                        })
                        continue
                    if (
                        _turn_idx == 0
                        and (max_turns is None or max_turns > 1)
                        and not events
                        and not any(
                            isinstance(ev, dict)
                            and bool(str(ev.get("tool", "") or "").strip())
                            and ev.get("type") not in ("text", "thinking")
                            for ev in (getattr(task, "events", None) or [])
                        )
                    ):
                        history.append({
                            "role": "user",
                            "content": (
                                "Start by inspecting the workspace files immediately. Emit <tool:ls path=\".\" /> now."
                            ),
                        })
                        continue
                    break
                done = False
                for cname, cargs in calls:
                    if getattr(task, "abort_requested", False):
                        was_aborted = True
                        last_text = "Subagent was cancelled."
                        done = True
                        break

                    if cname in ("subagent", "spawn_subagent", "task", "tasks", "bg_task", "background_task"):
                        history.append({"role": "user", "content": f"[ERROR: Tool '{cname}' is forbidden for subagents. You cannot spawn subagents or background tasks. Execute your task directly using read/edit/write/search.]"})
                        continue
                    tl = cname.lower().strip()
                    if tl in ("shell", "terminal", "bash", "cmd", "sh", "run_command", "exec"):
                        cname = "command"
                    elif tl in ("file_read", "read_file"):
                        cname = "read"
                    elif tl in ("file_write", "write_file"):
                        cname = "write"
                    elif tl in ("file_edit", "edit_file"):
                        cname = "edit"
                    if cname not in allowed:
                        history.append({"role": "user", "content": f"[tool {cname} not allowed for subagents]"})
                        continue
                    arg_summary = str(
                        cargs.get("path")
                        or cargs.get("file")
                        or cargs.get("filePath")
                        or cargs.get("target")
                        or cargs.get("command")
                        or cargs.get("cmd")
                        or cargs.get("CommandLine")
                        or cargs.get("query")
                        or cargs.get("pattern")
                        or cargs.get("glob")
                        or cargs.get("text")
                        or cargs.get("note")
                        or (list(cargs.values())[0] if cargs and isinstance(list(cargs.values())[0], str) else "")
                        or ""
                    )[:80]
                    _emit("running", cname, arg_summary)
                    try:
                        from .stream import stream_from_task
                        _stream = stream_from_task(task, task.role)
                        _tid = f"tool_{_turn_idx}_{len(events)}"
                        if _stream is not None:
                            _stream.append("tool_start", tool_call_id=_tid, tool=cname, target=arg_summary)
                    except Exception:
                        _stream = None
                        _tid = ""
                    try:
                        if cname == "message_list":
                            if team_board is None:
                                res = {"success": False, "error": "No shared TeamBoard attached to this subagent."}
                            else:
                                res = {"success": True, "chats": team_board.list_chats(task.role)}
                        elif cname == "team_message":
                            if team_board is None:
                                res = {"success": False, "error": "No shared TeamBoard attached to this subagent."}
                            else:
                                act = str(cargs.get("action") or ("read" if not (cargs.get("text") or cargs.get("message") or cargs.get("content")) else "send")).strip().lower()
                                if act == "list":
                                    res = {"success": True, "chats": team_board.list_chats(task.role)}
                                elif act == "read":
                                    unread = str(cargs.get("unread", "false" if cargs.get("with") else "true")).strip().lower() not in ("false", "0", "no")
                                    with_peer = str(cargs.get("with") or cargs.get("channel") or cargs.get("chat") or "").strip()
                                    if with_peer:
                                        msgs = team_board.read_chat(task.role, with_role=with_peer, unread_only=unread)
                                    else:
                                        msgs = team_board.read_messages(task.role, unread_only=unread)
                                    res = {"success": True, "messages": msgs}
                                else:
                                    to_role = str(cargs.get("to") or cargs.get("recipient") or "all").strip()
                                    msg_txt = str(cargs.get("text") or cargs.get("message") or cargs.get("content") or "").strip()
                                    res = team_board.send_message(task.role, to_role, msg_txt)
                        elif cname == "team_tasks":
                            if team_board is None:
                                res = {"success": False, "error": "No shared TeamBoard attached to this subagent."}
                            else:
                                act = str(cargs.get("action") or "list").strip().lower()
                                if act == "list":
                                    res = {"success": True, "tasks": team_board.list_tasks()}
                                elif act == "add":
                                    res = team_board.add_task(
                                        str(cargs.get("title") or cargs.get("note") or cargs.get("text") or ""),
                                        owner=str(cargs.get("owner") or ""),
                                    )
                                elif act == "claim":
                                    tid_raw = cargs.get("id") or cargs.get("task_id") or 0
                                    try:
                                        res = team_board.claim_task(int(tid_raw), task.role)
                                    except (TypeError, ValueError):
                                        res = {"success": False, "error": f"Invalid task id: {tid_raw}"}
                                elif act == "complete":
                                    tid_raw = cargs.get("id") or cargs.get("task_id") or 0
                                    try:
                                        res = team_board.complete_task(
                                            int(tid_raw),
                                            task.role,
                                            result=str(cargs.get("result") or cargs.get("text") or ""),
                                        )
                                    except (TypeError, ValueError):
                                        res = {"success": False, "error": f"Invalid task id: {tid_raw}"}
                                else:
                                    res = {"success": False, "error": f"Unknown team_tasks action: {act}"}
                        else:
                            if not tool_executor:
                                res = {"success": False, "error": "no executor"}
                            elif cname in _WRITE_LOCK_TOOLS:
                                target_path = str((cargs or {}).get("path") or (cargs or {}).get("file") or "")
                                w_lock = _FILE_WRITE_LOCKS.acquire(workdir, target_path)
                                try:
                                    res = tool_executor(cname, cargs)
                                finally:
                                    if w_lock is not None:
                                        w_lock.release()
                                _SINGLE_FLIGHT_CACHE.invalidate_path(workdir, target_path)
                            elif cname in _READ_ONLY_SINGLEFLIGHT_TOOLS:
                                sf_key = _SINGLE_FLIGHT_CACHE.make_key(cname, cargs or {}, workdir)
                                res = _SINGLE_FLIGHT_CACHE.run(
                                    sf_key,
                                    lambda: tool_executor(cname, cargs),
                                    allow_ttl_cache=True,
                                )
                            elif cname in _BROWSER_TOOLS:
                                def _on_browser_queued(pos: int) -> None:
                                    _emit("running", "queue", f"· #{pos} in queue")
                                _BROWSER_SEMAPHORE.acquire_with_position(_on_browser_queued)
                                try:
                                    _emit("running", cname, arg_summary)
                                    res = tool_executor(cname, cargs)
                                finally:
                                    _BROWSER_SEMAPHORE.release()
                            elif cname in _SHELL_CMD_TOOLS:
                                sf_key = _SINGLE_FLIGHT_CACHE.make_key(cname, cargs or {}, workdir)
                                def _run_cmd_guarded() -> Dict[str, Any]:
                                    def _on_cmd_queued(pos: int) -> None:
                                        _emit("running", "queue", f"· #{pos} in queue")
                                    _COMMAND_SEMAPHORE.acquire_with_position(_on_cmd_queued)
                                    try:
                                        _emit("running", cname, arg_summary)
                                        return tool_executor(cname, cargs)
                                    finally:
                                        _COMMAND_SEMAPHORE.release()
                                res = _SINGLE_FLIGHT_CACHE.run(
                                    sf_key,
                                    _run_cmd_guarded,
                                    allow_ttl_cache=False,
                                )
                            else:
                                res = tool_executor(cname, cargs)
                    except Exception as e:
                        res = {"success": False, "error": str(e)}
                    ok = bool(res.get("success", True)) and "error" not in res
                    events.append({
                        "tool": cname,
                        "args": dict(cargs or {}),
                        "target": arg_summary,
                        "result": dict(res) if isinstance(res, dict) else {"content": str(res)},
                        "ok": ok,
                    })
                    try:
                        if _stream is not None:
                            _stream.append(
                                "tool_result",
                                tool_call_id=_tid,
                                tool=cname,
                                target=arg_summary,
                                result=dict(res) if isinstance(res, dict) else {"content": str(res)},
                                ok=ok,
                            )
                    except Exception:
                        pass
                    if cname == "agent_note" and ok:
                        # The executor appended the text to task.notes; surface it in
                        # the progress stream so the TUI marker and the modal can show
                        # the note without polling the task object.
                        _emit("running", "agent_note", str(res.get("note", ""))[:80], note=str(res.get("note", "")))
                    snippet = _format_tool_snippet(cname, res)[:2000]
                    history.append({"role": "user", "content": f"[tool:{cname} result]\n{snippet}"})
                    if not ok:
                        call_sig = f"{cname}:{arg_summary}"
                        failed_tool_counts[call_sig] = failed_tool_counts.get(call_sig, 0) + 1
                        consecutive_tool_failures += 1
                        if consecutive_tool_failures >= 3:
                            history.append({
                                "role": "user",
                                "content": (
                                    f"[tool:{cname} failed {consecutive_tool_failures} times in a row. "
                                    "Stop retrying the same call. Use a different tool or arguments, "
                                    "or write your final report with what you have.]"
                                ),
                            })
                        elif failed_tool_counts[call_sig] >= 2:
                            history.append({
                                "role": "user",
                                "content": (
                                    f"[tool:{cname} repeated error: '{arg_summary}' failed repeatedly. "
                                    "Do not retry this exact call; change the arguments or use "
                                    "another tool, then continue.]"
                                ),
                            })
                    else:
                        consecutive_tool_failures = 0
                if team_board is not None and not done:
                    unread_list = team_board.unread_summary(task.role)
                    if unread_list:
                        history.append({
                            "role": "user",
                            "content": (
                                "[Team inbox notification] Unread messages in: "
                                + ", ".join(unread_list)
                                + '. Use <tool:message_list /> or <tool:team_message action="read" with="..." /> to read them.'
                            ),
                        })
                _emit("running", "thinking", "processing…")
                if done:
                    # Reactive swarm wakeup: if we are in a multi-member team and not aborted,
                    # go idle instead of terminating immediately so a teammate's DM can wake us up.
                    if (
                        team_board is not None
                        and getattr(team_board, "team_name", "")
                        and len(team_board.list_members()) > 1
                        and not was_aborted
                        and not getattr(task, "abort_requested", False)
                    ):
                        team_board.mark_idle(task.role)
                        _emit("running", "idle", "Idle")
                        woken = team_board.wait_for_wakeup_or_team_done(
                            task.role,
                            is_aborted=lambda: bool(getattr(task, "abort_requested", False)),
                        )
                        if woken:
                            new_msgs = team_board.read_messages(task.role, unread_only=True)
                            if new_msgs:
                                formatted = "\n".join(
                                    f"- {m['from']} -> {m['to']}: {m['content']}" for m in new_msgs
                                )
                                history.append({
                                    "role": "user",
                                    "content": (
                                        "[Team wakeup — new message(s) from your teammate(s)]\n"
                                        f"{formatted}\n\n"
                                        "Respond or perform any requested follow-up work, then reply with your updated summary."
                                    ),
                                })
                                done = False
                                _emit("running", "thinking", "processing…")
                                continue
                    break
        finally:
            if team_board is not None:
                team_board.mark_done(task.role)

        for line in last_text.splitlines():
            s = line.strip().lstrip("-*• ").strip()
            if len(s) > 20:
                findings.append(s[:200])
        findings = findings[:10]
        tokens_in = sum(max(1, len(str(m.get("content", "")).split()) * 4 // 3) for m in history if m.get("role") != "assistant")
        tokens_out = sum(max(1, len(str(m.get("content", "")).split()) * 4 // 3) for m in history if m.get("role") == "assistant")
        is_model_err = bool(
            any(last_text.startswith(p) for p in (f"Subagent {task.role} model error:", "Failed:", "Error:", "⚠", "Connection error:"))
        )
        has_work = bool(events) or bool(str(getattr(task, "thinking", "") or "").strip())
        if not last_text.strip() and not has_work:
            is_model_err = True

        if was_aborted or getattr(task, "abort_requested", False):
            _emit("cancelled", thought="Subagent was cancelled by user.")
            res_status = "cancelled"
            is_success = False
        elif is_model_err:
            _emit("failed", thought=last_text or f"Subagent {task.role} failed.")
            res_status = "failed"
            is_success = False
        else:
            _emit("completed", "", "", f"Subagent {task.role} finished.")
            res_status = "completed"
            is_success = True

        if last_text.strip():
            final_summary = last_text[:8000]
        elif has_work:
            final_summary = f"{task.role} finished without a final text response; tool activity was recorded."
        else:
            final_summary = f"{task.role} produced no output."
        try:
            from ...core.custom_extensions import run_subagent_hooks
            run_subagent_hooks(workdir, "SubagentStop", task.role, goal=task.goal, success=is_success)
        except Exception:
            pass
        return SubagentResult(
            role=task.role,
            summary=final_summary,
            findings=findings,
            history=history,
            system_prompt=task.system_prompt,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            notes=list(task.notes),
            # Locally executed tools first. The window pairs parsed `<tool:...>`
            # calls with events by position, so the locally produced events
            # must stay where the text put them; server-side outcomes recorded
            # on the task trail behind, and render as their own blocks.
            events=list(events) + list(task.events),
            elapsed=max(0.0, _time.monotonic() - _t0),
            thinking=str(getattr(task, "thinking", "") or ""),
            success=is_success,
            status=res_status,
        )

    def _extract_calls(self, text: str) -> List[Any]:
        """Tool calls in one subagent turn.

        Delegates to the lead agent's parser instead of keeping a second copy
        of the patterns. That copy only understood <tool:name ...>, so a
        subagent on a local Gemma emitting <|tool_call>call:ls path="." />
        had zero calls found: the raw tag stayed in the text and showed up in
        the chat window verbatim, with the tool never running.
        """
        if not text:
            return []
        from ..runner import _parse_only
        calls = []
        for segment in _parse_only(text):
            if segment and segment[0] == "tool":
                calls.append(segment[1])
        return calls

    def _ensure_shared_board(self, tasks: List[SubagentTask]) -> None:
        if len(tasks) <= 1:
            return
        existing = next((getattr(t, "team_board", None) for t in tasks if getattr(t, "team_board", None) is not None), None)
        if existing is None:
            from .team_board import TeamBoard
            existing = TeamBoard()
        for t in tasks:
            if getattr(t, "team_board", None) is None:
                t.team_board = existing

    def execute_tasks(
        self,
        tasks: List[SubagentTask],
        on_progress: Optional[Callable[[SubagentProgress], None]] = None,
        is_local: Optional[bool] = None,
        model_call: Optional[Callable[[List[Dict[str, Any]], SubagentTask], str]] = None,
        tool_executor: Optional[Callable[[str, Dict[str, str]], Dict[str, Any]]] = None,
        max_turns: Optional[int] = None,
        tool_executor_factory: Optional[Callable[[str], Callable[[str, Dict[str, str]], Dict[str, Any]]]] = None,
    ) -> List[SubagentResult]:
        self._ensure_shared_board(tasks)
        if is_local is None:
            is_local = self.is_local_model()

        if is_local:
            return self.run_sequential(tasks, on_progress, model_call, tool_executor, max_turns, tool_executor_factory)
        else:
            return self.run_concurrent(tasks, on_progress, model_call, tool_executor, max_turns, tool_executor_factory)

    def run_sequential(
        self,
        tasks: List[SubagentTask],
        on_progress: Optional[Callable[[SubagentProgress], None]] = None,
        model_call: Optional[Callable[[List[Dict[str, Any]], SubagentTask], str]] = None,
        tool_executor: Optional[Callable[[str, Dict[str, str]], Dict[str, Any]]] = None,
        max_turns: Optional[int] = None,
        tool_executor_factory: Optional[Callable[[str], Callable[[str, Dict[str, str]], Dict[str, Any]]]] = None,
    ) -> List[SubagentResult]:
        if on_progress:
            for t in tasks:
                on_progress(SubagentProgress(
                    role=t.role,
                    status="pending",
                    current_tool="loading model",
                    tool_arg="waiting in queue...",
                    thought="Waiting for local execution slot...",
                    goal=t.goal,
                    system_prompt=t.system_prompt,
                    subagent_id=str((getattr(t, "context", {}) or {}).get("subagent_id") or ""),
                ))

        results: List[SubagentResult] = []
        for t in tasks:
            ex = tool_executor_factory(t.role) if tool_executor_factory else tool_executor
            res = self.run_subagent(t, model_call, ex, max_turns, on_progress)
            results.append(res)
        return results

    def run_concurrent(
        self,
        tasks: List[SubagentTask],
        on_progress: Optional[Callable[[SubagentProgress], None]] = None,
        model_call: Optional[Callable[[List[Dict[str, Any]], SubagentTask], str]] = None,
        tool_executor: Optional[Callable[[str, Dict[str, str]], Dict[str, Any]]] = None,
        max_turns: Optional[int] = None,
        tool_executor_factory: Optional[Callable[[str], Callable[[str, Dict[str, str]], Dict[str, Any]]]] = None,
    ) -> List[SubagentResult]:
        import sys
        self._ensure_shared_board(tasks)
        results: List[SubagentResult] = []
        prev_switch = sys.getswitchinterval()
        if len(tasks) > 4:
            try:
                sys.setswitchinterval(0.002)
            except Exception:
                pass
        try:
            with ThreadPoolExecutor(max_workers=max(1, len(tasks))) as executor:
                futures = {
                    executor.submit(self.run_subagent, t, model_call,
                                    tool_executor_factory(t.role) if tool_executor_factory else tool_executor,
                                    max_turns, on_progress): t
                    for t in tasks
                }
                for fut in as_completed(futures):
                    try:
                        res = fut.result()
                        results.append(res)
                    except Exception as e:
                        task = futures[fut]
                        results.append(SubagentResult(
                            role=task.role,
                            summary=f"Failed: {e}",
                            findings=[f"Failed: {e}"],
                            history=[],
                            system_prompt=task.system_prompt,
                            success=False,
                            status="failed",
                        ))
        finally:
            try:
                sys.setswitchinterval(prev_switch)
            except Exception:
                pass
        return results

    def run_concurrent_worktrees(
        self,
        tasks: List[SubagentTask],
        repo_dir: str,
        tool_executor_for_workdir: Callable[[str, str], Callable[[str, Dict[str, str]], Dict[str, Any]]],
        on_progress: Optional[Callable[[SubagentProgress], None]] = None,
        model_call: Optional[Callable[[List[Dict[str, Any]], SubagentTask], str]] = None,
        max_turns: Optional[int] = None,
        cleanup_clean: bool = True,
    ) -> List[SubagentResult]:
        """Run concurrent subagents, each isolated in its own git worktree."""
        from .worktree import create_worktree, is_git_repo, remove_worktree, worktree_changed_files

        if not is_git_repo(repo_dir):
            return self.run_concurrent(
                tasks=tasks,
                on_progress=on_progress,
                model_call=model_call,
                max_turns=max_turns,
                tool_executor_factory=lambda role: tool_executor_for_workdir(role, repo_dir),
            )

        worktrees: Dict[str, Any] = {}
        try:
            for t in tasks:
                worktrees[t.role] = create_worktree(repo_dir, t.role)

            results = self.run_concurrent(
                tasks=tasks,
                on_progress=on_progress,
                model_call=model_call,
                max_turns=max_turns,
                tool_executor_factory=lambda role: tool_executor_for_workdir(role, worktrees[role].path),
            )
            for res in results:
                wt = worktrees.get(res.role)
                if wt is not None:
                    changed = worktree_changed_files(wt)
                    if changed:
                        res.findings.append(f"Worktree ({wt.branch}) modified: {', '.join(changed)}")
                    elif cleanup_clean:
                        remove_worktree(wt, delete_branch=True)
            return results
        except Exception:
            for wt in worktrees.values():
                try:
                    remove_worktree(wt, delete_branch=True)
                except Exception:
                    pass
            raise
