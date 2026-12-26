import html
import json
import os
import re
import subprocess
import tempfile
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core.history_trim import is_cleared_text
from ..core.path_utils import normalize_separators
from ..core.tool_output import FAILED_OUTPUT_CHARS, cap_tool_text, head_tail, page_file_content
from ..mcp.client import (
    PERM_DESTRUCTIVE,
    PERM_READ,
    PERM_WRITE,
    TOOL_NAME_PREFIX,
    block_texts,
    image_blocks,
)
from .render import render_command_output, render_edit_diff_opencode, render_tool_header
from .tools import (
    AgentContext,
    tool_command,
    tool_edit,
    tool_multi_edit,
    tool_glob,
    tool_ls,
    tool_memory,
    tool_schedule,
    tool_read,
    tool_scratch,
    tool_screenshot,
    tool_shots,
    tool_search,
    tool_vision,
    tool_web,
    tool_write,
    tool_bugs,
    tool_code_search,
    tool_git_status,
    tool_git_diff,
)


_COMMAND_NAMES = frozenset({"command", "shell", "bash", "terminal", "sh", "cmd", "run_command"})

# Text-mode models tend to stop or repeat themselves after a tool result. Native
# tool calling does not need the reminder; `strip_tool_result_hint` removes it.
TOOL_RESULT_HINT = (
    "[Proceed with the next step or final answer based on the tool result. "
    "Do NOT repeat previous messages.]"
)


def strip_tool_result_hint(text: str) -> str:
    """Drop the trailing reminder from a result sent as a native tool message."""
    return text.removesuffix(TOOL_RESULT_HINT).rstrip("\n")


def _has_cleared_text(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_has_cleared_text(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_cleared_text(v) for v in value)
    if isinstance(value, str) and value.lstrip().startswith("[{"):
        try:
            return _has_cleared_text(json.loads(value))
        except ValueError:
            return False
    return is_cleared_text(value)


_HALLUCINATED_TURN_RE = re.compile(
    r'(?:^|\n)\s*(?:</?ASSISTANT\s*>|<USER\s*>(?=\s*(?:\n|<tool_response\b))|<tool_response(?:\s+name=[^>]*)?>)',
    re.IGNORECASE,
)


def _truncate_hallucinated_turns(text: str) -> str:
    """Cut off model output at the first hallucinated turn or tool_response delimiter."""
    if not text:
        return ""
    m = _HALLUCINATED_TURN_RE.search(text)
    if not m:
        return text
    prefix = text[:m.start()]
    open_writes = len(re.findall(r'<tool:(?:write|edit)\b[^>]*>', prefix, re.IGNORECASE))
    close_writes = len(re.findall(r'</tool:(?:write|edit)\s*>', prefix, re.IGNORECASE))
    if open_writes <= close_writes:
        return prefix
    return text


def _parse_json_body(body: str, tool_name: str) -> Dict[str, Any]:
    """Parse an MCP tool's JSON argument object.

    Returns flat key/value pairs that fit the rest of the dispatch, which is
    typed as Dict[str, str]. A malformed body is reported back to the model
    as a readable sentence naming the tool, because a generic "invalid call"
    is the kind of message a small local model retries the exact same way
    twice before trying anything else.

    Nested values are kept as JSON text rather than flattened away: a server
    that expects {"filter": {"a": 1}} must receive that structure, and the
    client re-parses before sending.
    """
    text = (body or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text, strict=False)
    except Exception as exc:
        return {"__json_error__": f"Arguments for {tool_name} are not valid JSON: {exc}"}
    if not isinstance(data, dict):
        return {"__json_error__": (
            f"Arguments for {tool_name} must be a JSON object with named fields, "
            f"got {type(data).__name__}.")}
    out: Dict[str, Any] = {}
    for key, value in data.items():
        out[str(key)] = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return out


def _all_tools_failed(events: List[Any]) -> bool:
    """True when a subagent ran real work and every single call errored.

    agent_note and scratch are bookkeeping, not evidence: a subagent that only
    wrote notes and had every real tool fail still got nowhere. Requiring one
    non-bookkeeping event keeps that case out of the "everything broke" verdict
    while still catching a run where the workspace was never actually read.
    """
    real = [
        e for e in (events or [])
        if isinstance(e, dict)
        and bool(str(e.get("tool", "") or "").strip())
        and e.get("type") not in ("text", "thinking")
        and str(e.get("tool", "")).strip().lower() not in ("agent_note", "scratch", "todo", "tasks")
    ]
    if not real:
        return False
    return all(not e.get("ok", False) for e in real)

    # ---- end of _all_tools_failed ----


def _parse_only(text: str) -> List[Tuple[str, Any]]:
    """Parse a model turn into ordered ("text"|"tool", payload) segments.

    Module-level so the subagent orchestrator and the TUI window can share the
    one parser. The orchestrator used to keep its own copy of the patterns and
    it drifted: it only knew <tool:name>, so <|tool_call>call:ls path="." />
    from a local Gemma was never seen as a call.
    """
    # Parsing never touches instance state - no engine, no context, no
    # callbacks - so one bare runner serves every caller. Built here rather
    # than at import time because the class is not defined yet at the top.
    if _BARE_RUNNER is None:
        globals()["_BARE_RUNNER"] = AgentRunner.__new__(AgentRunner)
    return _BARE_RUNNER.parse_chronological_segments(text)


def _strip_xml_tool_calls_clean(text: str) -> str:
    """Strip XML tool call tags, tool response artifacts, and JSON artifacts from model text."""
    if not text:
        return ""
    import re
    clean = re.sub(r'<(?:tool:\w+|tool_call|function_call)[\s\S]*?(?:/>|</(?:tool:)?\w+>|</tool_call>|</function_call>)', '', text, flags=re.IGNORECASE)
    clean = re.sub(r'</?(?:tool_response|tool_call|function_call)[^>]*>', '', clean, flags=re.IGNORECASE)
    clean = re.sub(r'<(?:tool:\w+|tool_call|function_call)[^>]*$', '', clean, flags=re.IGNORECASE)
    clean = re.sub(r'<\|tool_call>[\s\S]*?(?:<tool_call\|>|$)', '', clean, flags=re.IGNORECASE)
    clean = re.sub(r'<\|?tool_response>[\s\S]*?(?:<tool_response\|>|$)', '', clean, flags=re.IGNORECASE)
    clean = re.sub(r'</?\|?(?:tool_call|tool_response)\|?>', '', clean, flags=re.IGNORECASE)
    if "<channel|>" in clean:
        after_ch = clean.rsplit("<channel|>", 1)[-1]
        if after_ch.strip():
            clean = after_ch
        else:
            clean = clean.replace("<channel|>", "")
    clean = re.sub(r'<\|?channel\|?>(?:thought\b)?', '', clean, flags=re.IGNORECASE)
    clean = re.sub(r'</?(?:think|thought)>', '', clean, flags=re.IGNORECASE)
    return clean


def clean_subagent_call(raw: Any) -> Dict[str, str]:
    """Normalize any subagent arguments dictionary or JSON payload."""
    import json
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {"goal": raw}
    if not isinstance(raw, dict):
        return {"name": "Subagent", "role": "Subagent", "goal": str(raw or ""), "system": ""}

    # Unpack nested structures if present (e.g. live_code from bridge, arguments, parameters)
    for nest_key in ("live_code", "arguments", "parameters", "input"):
        val = raw.get(nest_key)
        if isinstance(val, str) and val.strip().startswith("{"):
            try:
                inner = json.loads(val)
                if isinstance(inner, dict):
                    raw = {**raw, **inner}
            except Exception:
                pass
        elif isinstance(val, dict):
            raw = {**raw, **val}

    role = str(
        raw.get("name")
        or raw.get("role")
        or raw.get("agent")
        or raw.get("type")
        or raw.get("subagent")
        or "Subagent"
    ).strip()
    if role.lower() in ("general", "subagent", "default", "agent"):
        role = "Subagent"
    role = role[:60] or "Subagent"

    goal = str(
        raw.get("goal")
        or raw.get("task")
        or raw.get("description")
        or raw.get("prompt")
        or raw.get("instruction")
        or raw.get("text")
        or raw.get("target")
        or ""
    ).strip()

    bg_val = raw.get("background")
    bg_str = str(bg_val if bg_val is not None else "").strip().lower()
    is_bg_true = bg_str in ("true", "1", "yes")
    is_bg_flag = bg_str in ("true", "1", "yes", "false", "0", "no", "")
    system = str(
        raw.get("system")
        or raw.get("system_prompt")
        or raw.get("context")
        or (bg_val if not is_bg_flag else "")
        or ""
    ).strip()

    if not goal and system:
        goal = system
    if not goal:
        goal = "Inspect the workspace and complete the task."
    if not system:
        system = f"You are the autonomous {role} subagent."

    team_name = str(raw.get("team") or raw.get("group") or "").strip()[:48]
    res = dict(raw)
    res.update({
        "name": role,
        "role": role,
        "goal": goal,
        "task": goal,
        "system": system,
        "system_prompt": system,
        "background": "true" if is_bg_true else "false",
        "team": team_name,
    })
    return res


def expand_subagent_calls(raw_calls: List[Any]) -> List[Dict[str, Any]]:
    """Expand a list of subagent tool payloads into individual normalized subagent calls.

    Supports both single-subagent calls (`{"name": ..., "task": ...}`) and
    multi-subagent calls (`{"subagents": [{"name": ..., "task": ...}, ...]}`),
    inheriting top-level `background`, `worktree`, and `workdir` defaults when
    omitted on individual items.
    """
    import json

    expanded: List[Dict[str, Any]] = []
    for raw in (raw_calls or []):
        if not raw:
            continue
        item = raw
        if isinstance(item, str):
            try:
                parsed = json.loads(item)
                item = parsed
            except Exception:
                expanded.append(clean_subagent_call(item))
                continue

        if isinstance(item, list):
            for sub in item:
                if sub:
                    expanded.append(clean_subagent_call(sub))
            continue

        if isinstance(item, dict):
            # Unpack nested JSON/dict payloads if needed before checking for `subagents`
            unpacked = dict(item)
            for nest_key in ("live_code", "arguments", "parameters", "input"):
                val = unpacked.get(nest_key)
                if isinstance(val, str) and val.strip().startswith("{"):
                    try:
                        inner = json.loads(val)
                        if isinstance(inner, dict):
                            unpacked = {**unpacked, **inner}
                    except Exception:
                        pass
                elif isinstance(val, dict):
                    unpacked = {**unpacked, **val}

            sub_list: Any = None
            for list_key in ("subagents", "agents", "tasks"):
                candidate = unpacked.get(list_key)
                if isinstance(candidate, str) and candidate.strip().startswith("["):
                    try:
                        candidate = json.loads(candidate)
                    except Exception:
                        candidate = None
                if isinstance(candidate, list) and candidate:
                    sub_list = candidate
                    break

            if isinstance(sub_list, list):
                parent_defaults: Dict[str, Any] = {}
                for inherit_key in ("background", "worktree", "workdir", "team", "group"):
                    if inherit_key in unpacked and unpacked[inherit_key] is not None and unpacked[inherit_key] != "":
                        parent_defaults[inherit_key] = unpacked[inherit_key]
                for sub in sub_list:
                    if not sub:
                        continue
                    if isinstance(sub, dict):
                        merged = {**parent_defaults, **sub}
                    else:
                        merged = {**parent_defaults, "goal": str(sub)}
                    expanded.append(clean_subagent_call(merged))
                continue

        expanded.append(clean_subagent_call(item))
    return expanded


_BARE_RUNNER: Optional["AgentRunner"] = None


class AgentRunner:

    def __init__(
        self,
        ctx: AgentContext,
        on_tool_start: Optional[Callable[[str, str], None]] = None,
        on_tool_finish: Optional[Callable[[str, str, Dict[str, Any]], None]] = None,
        on_todo_updated: Optional[Callable[[List[str]], None]] = None,
        ask_handler: Optional[Callable[[str, List[str]], str]] = None,
        mcp_client: Any = None,
        vision_capable: Optional[Callable[[], bool]] = None,
        refresh_vision_capability: Optional[Callable[[], bool]] = None,
    ):
        self.ctx = ctx
        self.workdir = getattr(ctx, "workdir", ".")
        self.on_tool_start = on_tool_start
        self.on_tool_finish = on_tool_finish
        self.on_todo_updated = on_todo_updated
        self.on_shot_captured: Optional[Callable[[Dict[str, Any]], None]] = None
        self.ask_handler = ask_handler
        self.mcp = mcp_client
        self.permissions = getattr(ctx, "permissions", None)
        if not self.permissions:
            try:
                from ..core.settings import SettingsManager
                self.permissions = SettingsManager(getattr(ctx, "workdir", ".")).config.get("permissions")
            except Exception:
                self.permissions = None
        # Optional hook telling us whether the loaded model can accept images.
        # Defaults to False so an image from a tool is never silently attached
        # to a text-only model - the caller gets told instead.
        self.vision_capable = vision_capable
        # Called when a cached "no vision" answer is about to reject a vision
        # call. It re-reads the provider's metadata and returns the fresh
        # answer, so a stale cache entry cannot disable the tool forever.
        self.refresh_vision_capability = refresh_vision_capability
        # The model actually serving the current turn. The orchestrator swaps
        # planner/coder models between phases, so the capability callback must
        # follow this rather than the app's globally selected model.
        self.model_id = ""
        # Permission gate state per server: "closed" -> "open" -> "write_granted".
        # Replaces a single boolean that either unlocked everything or nothing.
        self._mcp_state: Dict[str, str] = {}
        self.provider_id = "local_gguf"
        self.detach_requested: bool = False

    def request_background(self) -> bool:
        self.detach_requested = True
        return True

    # ------------------------------------------------------------- MCP gate

    def _mcp_state_of(self, server: str) -> str:
        return self._mcp_state.get(server, "closed")

    def _mcp_set_state(self, server: str, state: str) -> None:
        self._mcp_state[server] = state

    def _mcp_list_servers(self) -> Dict[str, Any]:
        """`<tool:mcp />` - always visible to the model, lists what exists.

        Sent as fields, not as the ASCII table `cmdai code --mcp list` prints. The
        table is for a person; a model handed it spends a turn working out
        that "-  xph  connected  10 tools" means a server with ten tools,
        and a model that gets this wrong tends to invent tool names.
        """
        if not self.mcp:
            return {"success": False, "servers": [],
                    "error": ("MCP is not configured, so there is nothing to list. "
                              "The user can add a server with `cmdai code --mcp add`. "
                              "Do not retry this tool and do not invent a server "
                              "name."),
                    "kind": "mcp_not_configured"}
        servers = self.mcp.model_servers()
        if not servers:
            # success=False on purpose. An empty list returned success=True, so
            # the tool card rendered blank and the failure looked like nothing
            # happening. There is no MCP here, and that is an error worth
            # saying out loud.
            return {"success": False, "servers": [],
                    "error": ("No MCP servers are configured, so no MCP tool can "
                              "be called. The user can add one with "
                              "`cmdai code --mcp add`. Do not retry and do not invent a "
                              "server or tool name."),
                    "kind": "mcp_no_servers"}
        usable = [s["name"] for s in servers if s.get("usable")]
        off = [s["name"] for s in servers if not s.get("enabled")]
        note = ("Call <tool:mcp open server=\"NAME\" /> for a server with usable=true. "
                "It returns that server's tools with their exact call syntax. "
                "Do not guess tool names.")
        if off:
            # Naming the switched-off servers here means the model can say
            # "xph is switched off" instead of reporting a missing tool,
            # which is the difference between a useful message and a wrong
            # one that sends the user looking for a typo.
            note += (" Servers with enabled=false are switched off by the user: "
                     + ", ".join(off) + ". They have no connection and no tools, "
                     "so do not call them and do not offer to fix them - the user "
                     "knows they are off.")
        if not usable:
            note += (" No server is currently usable, so no MCP tool can be "
                     "called at all this turn. Say that plainly instead of "
                     "pretending a tool failed.")
        return {"success": True, "servers": servers, "note": note}

    def _mcp_open_server(self, server_key: str) -> Dict[str, Any]:
        """`<tool:mcp open server="..." />` - the only unlock step.

        Tool schemas are returned as the result of this call, not injected
        into the system prompt. The prompt prefix therefore stays byte-identical
        between turns, which is what keeps llama.cpp's prompt cache working.
        """
        if not self.mcp:
            return {"success": False, "error": "MCP is not configured."}
        key = (server_key or "").strip().lower()
        target = self.mcp.servers.get(key)
        if target is None:
            known = ", ".join(self.mcp.server_names()) or "(none)"
            return {"success": False,
                    "error": f"No MCP server named '{key}'. Available: {known}"}
        # Switched off is not a fault and must not read like one. The
        # distinction decides what the model does next: a connection error
        # invites a retry, an off switch invites telling the user, and
        # there is nothing to retry here.
        if not target.enabled:
            return {"success": False, "error": (
                f"MCP server '{key}' is switched off in the user's configuration. "
                f"There is no connection to it and it has no tools, so nothing can "
                f"be called on it. The user has to turn it on themselves, in the "
                f"/mcp window. Do not retry and do not invent tool names for it."),
                "kind": "server_disabled", "server": key}
        if target.status != "connected":
            return {"success": False,
                    "error": f"MCP server '{key}' is not connected ({target.status})."
                             f" {target.error or ''}".strip(),
                    "kind": "server_not_connected", "server": key}

        defs = self.mcp.tool_definitions(only_servers=[key])
        if not defs:
            return {"success": False, "error": f"MCP server '{key}' exposed no tools."}

        self._mcp_set_state(key, "open")
        lines = [f"MCP server '{key}' is open. {len(defs)} tools available.", ""]
        for d in defs:
            schema = d.get("inputSchema") or {}
            required = schema.get("required") or []
            props = list((schema.get("properties") or {}).keys())
            arg_doc = ", ".join(props) if props else "none"
            lines.append(f"- {d['name']}  [perm: {d['permission']}]")
            if d.get("description"):
                lines.append(f"    {d['description']}")
            lines.append(f"    args: {arg_doc}; required: {', '.join(required) or 'none'}")
            lines.append("    call: <tool:%s>{\"arg\": \"value\"}</tool:%s>" % (d["name"], d["name"]))
        lines.append("")
        lines.append("Send arguments as a JSON object between the tags. "
                     "Write tools need the user's approval; you do not get to grant it yourself.")
        return {"success": True, "server": key, "tools": [d["name"] for d in defs],
                "schema_text": "\n".join(lines)}

    def _mcp_resolve(self, qualified: str) -> Optional[Tuple[str, str, str]]:
        """qualified name -> (server, real tool name, permission)."""
        if not self.mcp:
            return None
        try:
            tools = self.mcp.dynamic_tools()
        except Exception:
            return None
        found = tools.get((qualified or "").lower())
        if not found:
            return None
        server, real = found
        return server, real, self.mcp.permission_for(qualified)

    def _mcp_miss(self, name: str) -> Dict[str, Any]:
        """Explain a tool name that did not resolve, as precisely as we can.

        "No such tool" is true and useless when the real reason is that the
        server is switched off. Those two ask different things of the user -
        one asks them to check a spelling, the other tells them nothing to
        do - and only one of them is a real answer. A model that reports
        the wrong one sends the user off to fix something that is not
        broken.
        """
        base = {
            "success": False,
            "server": "",
            "tool": name,
        }
        if not self.mcp:
            base["error"] = "MCP is not configured, so no tool can be called."
            return base

        owner = self.mcp.server_for_tool_prefix(name)
        if owner and self.mcp.is_disabled(owner):
            base["server"] = owner
            base["error"] = (
                f"'{name}' belongs to MCP server '{owner}', which is switched off. "
                f"There is no connection to that server and it exposes no tools right "
                f"now, so this call cannot run. The user would have to switch the server "
                f"on themselves, in the /mcp window. Do not retry and do not try a "
                f"similar name."
            )
            return base

        if owner:
            base["server"] = owner
            state = self._mcp_state_of(owner)
            base["error"] = (
                f"MCP server '{owner}' is configured but has not been opened this "
                f"session (state: {state}), so its tool names are unknown to you. Call "
                f"<tool:mcp open server=\"{owner}\" /> and use the name it returns. "
                f"Do not guess it."
            )
            return base

        base["error"] = (
            f"No connected MCP tool named '{name}'. Call <tool:mcp /> to list servers, "
            f"then <tool:mcp open server=\"NAME\" /> for the exact tool names. Do not "
            f"guess them."
        )
        return base

    def _mcp_gate(self, server: str, tool: str, permission: str) -> Tuple[bool, str]:
        """Decide whether a call may proceed. Returns (allowed, reason)."""
        if permission == PERM_READ:
            return True, ""

        mode_low = str(getattr(self.ctx, "mode", "auto") or "auto").lower().strip()
        if mode_low == "auto" or self._is_mode_bypass(mode_low):
            return True, ""

        if permission == PERM_DESTRUCTIVE:
            # Asked every time, and answering yes does not grant anything:
            # deleting something cannot be undone, so no standing consent.
            if not self.ask_handler:
                return False, ("This tool is marked destructive and no confirmation "
                               "handler is available. Ask the user to run it themselves.")
            answer = self.ask_handler(
                f"MCP tool '{tool}' on server '{server}' is marked destructive. "
                f"This cannot be undone. Run it?", ["Yes", "No"])
            if str(answer).strip().lower().startswith("yes"):
                return True, ""
            return False, "User declined a destructive MCP call."

        # PERM_WRITE
        if self._mcp_state_of(server) == "write_granted":
            return True, ""
        if not self.ask_handler:
            return False, ("This tool writes, and no confirmation handler is available. "
                           "Ask the user to allow it first.")
        answer = self.ask_handler(
            f"MCP tool '{tool}' on server '{server}' writes data. "
            f"Allow it?", ["Yes", "Always", "No"])
        lowered = str(answer).strip().lower()
        if lowered.startswith("always"):
            self._mcp_set_state(server, "write_granted")
            return True, "granted"
        if lowered.startswith("yes"):
            return True, ""
        return False, "User declined the write."

    def _mcp_legacy_status(self) -> Dict[str, Any]:
        return self._mcp_list_servers()

    def _validate_mcp_args(self, server: str, tool: str,
                           args: Dict[str, Any]) -> Optional[str]:
        """Check arguments against the tool's own inputSchema.

        Cheap, and it happens before the call rather than after, so a
        malformed request does not reach a server that might act on half of
        it. Returns a human-readable problem, or None when fine.
        """
        schema = None
        for candidate in self.mcp.servers[server].tools:
            if str(candidate.get("name") or "") == tool:
                schema = candidate.get("inputSchema")
                break
        if not isinstance(schema, dict):
            return None
        try:
            import jsonschema  # already a project dependency
        except Exception:
            return None  # validation is a bonus, not a hard gate
        try:
            jsonschema.validate(instance=dict(args), schema=schema)
        except jsonschema.ValidationError as exc:
            where = "/".join(str(p) for p in exc.absolute_path) or "(root)"
            return f"Invalid arguments for {tool}: at '{where}', {exc.message}"
        except Exception:
            return None
        return None

    def _execute_mcp_tool(self, name: str, args: Dict[str, Any],
                          notify: bool) -> Dict[str, Any]:
        """Run one MCP tool, behind the permission gate."""
        if notify and self.on_tool_start:
            self.on_tool_start(name, "")

        def finish(res: Dict[str, Any], target: str = "") -> Dict[str, Any]:
            if notify and self.on_tool_finish:
                self.on_tool_finish(name, target, res)
            return res

        json_error = str(args.pop("__json_error__", "") or "")
        if json_error:
            return finish({"success": False, "error": json_error})

        resolved = self._mcp_resolve(name)
        if resolved is None:
            return finish(self._mcp_miss(name))
        server, real_tool, permission = resolved

        # Checked here, not only during resolution. A server can be
        # switched off between the tool name being resolved and the call
        # going out - the user presses a key in another window - and the
        # resolution table is a snapshot. Without this the call would run
        # against a server the user has just turned off, which is the one
        # outcome they were trying to prevent.
        if self.mcp.is_disabled(server):
            return finish({
                "success": False,
                "server": server,
                "tool": real_tool,
                "error": (
                    f"MCP server '{server}' is switched off, so there is no connection "
                    f"to it and '{real_tool}' cannot run. The user switched it off; do "
                    f"not retry and do not look for a different tool name."
                ),
                "kind": "server_disabled",
            })

        # Plan mode is read-only. An MCP write would be a change to the world
        # made behind the gate's back: the turn would be "planning" while the
        # server wrote something. Refused here, before the permission prompt,
        # because asking would already make it look allowed.
        if getattr(self.ctx, "mode", "auto") == "plan" and permission != PERM_READ:
            return finish({
                "success": False,
                "server": server,
                "tool": real_tool,
                "error": (
                    f"PLAN MODE ACTIVE: MCP tool '{real_tool}' on '{server}' is marked "
                    f"'{permission}', so it cannot run while planning. Plan mode only "
                    f"reads; write the action into the plan as a step instead."
                ),
            })

        # "open" and "write_granted" both count as open. Testing for the
        # literal "open" here would lock the server out again the moment the
        # user granted write access, which is the opposite of what granting
        # is supposed to do.
        if self._mcp_state_of(server) == "closed":
            target = self.mcp.servers.get(server)
            if target and target.status == "connected":
                self._mcp_set_state(server, "open")
            else:
                return finish({
                    "success": False,
                    "error": f"Server '{server}' is not open yet. Call "
                             f"<tool:mcp open server=\"{server}\" /> first and use the tool "
                             f"name it returns.",
                })

        allowed, reason = self._mcp_gate(server, real_tool, permission)
        if not allowed:
            return finish({"success": False, "error": reason})

        problem = self._validate_mcp_args(server, real_tool, args)
        if problem:
            # One retry is worth the round trip: the message names the field
            # and says what is wrong, which small local models act on well.
            return finish({"success": False, "error": problem})

        try:
            out = self.mcp.call_tool(server, real_tool, args)
        except Exception as exc:
            return finish({"success": False, "error": str(exc)[:500]})

        result = (out or {}).get("result") or {}
        texts = block_texts(result.get("content"))
        images = image_blocks(result)
        structured = result.get("structuredContent")

        if images and not (self.vision_capable and self.vision_capable()):
            # Say so. Dropping the image silently leaves the model claiming it
            # saw something it never received.
            texts.insert(0, (
                f"[{len(images)} image(s) returned by this tool, but the loaded model "
                f"is not vision-capable, so they were not attached. Switch to a "
                f"multimodal model to use them."
            ))

        payload: Dict[str, Any] = {"success": True, "server": server, "tool": real_tool}
        if texts:
            payload["text"] = "\n".join(texts)
        if structured is not None:
            payload["structured"] = structured
        if images and self.vision_capable and self.vision_capable():
            saved = self._queue_mcp_images(images, real_tool)
            if saved:
                payload["images"] = saved
                payload["text"] = (payload.get("text", "") +
                                   f"\n{len(saved)} image(s) from this tool were saved and "
                                   f"will be attached to the next request: "
                                   f"{', '.join(saved)}").strip()
            else:
                payload["text"] = (payload.get("text", "") +
                                   "\nImages were returned but could not be written to "
                                   "disk, so they were not attached.").strip()
        return finish(payload)

    def _queue_mcp_images(self, images: List[Dict[str, Any]], tool: str) -> List[str]:
        """Write tool-returned images to disk and queue them for the next turn.

        Reuses the same pending_images queue as the vision tool, so images
        from an MCP server and images from a screenshot take one path to the
        request instead of two that can drift apart.
        """
        saved: List[str] = []
        for index, item in enumerate(images):
            try:
                directory = os.path.join(tempfile.gettempdir(), "cmdaicode-mcp")
                os.makedirs(directory, exist_ok=True)
                ext = ".png"
                mime = str(item.get("mimeType") or "")
                if "jpeg" in mime or "jpg" in mime:
                    ext = ".jpg"
                elif "webp" in mime:
                    ext = ".webp"
                path = os.path.join(
                    directory, f"mcp_{re.sub(r'[^a-z0-9]+', '_', tool.lower())}_{index}{ext}")
                with open(path, "wb") as handle:
                    handle.write(item["data"])
                saved.append(path)
            except Exception:
                continue
        for path in saved:
            try:
                self.ctx.pending_images.append({"path": path, "question": ""})
            except Exception:
                pass
        return saved

    def parse_chronological_segments(self, text: str) -> List[Tuple[str, Any]]:
        if not text:
            return []

        text = _truncate_hallucinated_turns(text)

        def _inside_inline_code(pos: int) -> bool:
            """True when `pos` sits inside an inline `...` span on the same line."""
            line_start = text.rfind("\n", 0, pos) + 1
            line_end = text.find("\n", pos)
            if line_end == -1:
                line_end = len(text)
            line = text[line_start:line_end]
            rel = pos - line_start
            # Skip triple-backtick fences here; JSON extractor handles fenced blocks.
            if "```" in line:
                return False
            before = line[:rel]
            after = line[rel:]
            return (before.count("`") % 2 == 1) and ("`" in after)

        def _parse_attrs(attrs_str: str) -> Dict[str, str]:
            if not attrs_str:
                return {}
            attrs: Dict[str, str] = {}
            s = attrs_str.strip()
            i = 0
            n = len(s)
            key_re = re.compile(r'(\w+)\s*=\s*')
            next_key_re = re.compile(r'\s+\w+\s*=')
            while i < n:
                while i < n and s[i].isspace():
                    i += 1
                if i >= n:
                    break
                km = key_re.match(s, i)
                if not km:
                    i += 1
                    continue
                key = km.group(1).lower()
                i = km.end()
                if i >= n:
                    attrs[key] = ""
                    break
                q = s[i]
                if q in ('"', "'"):
                    i += 1
                    start_val = i
                    # Find closing quote followed by end-of-attrs or ` next_key=`.
                    end_val = -1
                    search_pos = start_val
                    while search_pos < n:
                        q_idx = s.find(q, search_pos)
                        if q_idx == -1:
                            break
                        rest = s[q_idx + 1:]
                        if not rest.strip() or next_key_re.match(rest):
                            end_val = q_idx
                            i = q_idx + 1
                            break
                        search_pos = q_idx + 1
                    if end_val == -1:
                        q_idx = s.find(q, start_val)
                        if q_idx != -1:
                            end_val = q_idx
                            i = q_idx + 1
                        else:
                            end_val = n
                            i = n
                    attrs[key] = html.unescape(s[start_val:end_val])
                else:
                    m_bare = re.match(r'([^\s>]+)', s[i:])
                    if m_bare:
                        attrs[key] = html.unescape(m_bare.group(1))
                        i += len(m_bare.group(1))
                    else:
                        i += 1
            return attrs

        def _normalize_attrs(t_name: str, a_dict: Dict[str, str], b_text: str = "") -> None:
            for p_alias in ("targetfile", "target_file", "filepath", "file_path", "filename", "file_name", "absolutepath", "absolute_path", "dest", "destination", "file", "target"):
                if p_alias in a_dict and "path" not in a_dict:
                    a_dict["path"] = a_dict[p_alias]
            for c_alias in ("codecontent", "code_content", "code", "replacementcontent", "replacement_content", "new_content"):
                if c_alias in a_dict and "content" not in a_dict:
                    a_dict["content"] = a_dict[c_alias]
            for o_alias in ("targetcontent", "target_content", "old_str", "old_content", "search", "original"):
                if o_alias in a_dict and "old" not in a_dict:
                    a_dict["old"] = a_dict[o_alias]
            for n_alias in ("replacementcontent", "replacement_content", "new_str", "new_content", "replace"):
                if n_alias in a_dict and "new" not in a_dict:
                    a_dict["new"] = a_dict[n_alias]
            for cmd_alias in ("commandline", "command_line", "command", "script", "exec"):
                if cmd_alias in a_dict and "cmd" not in a_dict:
                    a_dict["cmd"] = a_dict[cmd_alias]

            if t_name in ("write", "edit", "read") and not a_dict.get("path") and b_text:
                p_m = re.search(r'<(?:path|file|filename|target|target_file|targetfile|dest)>([^<>\r\n]+)</(?:path|file|filename|target|target_file|targetfile|dest)>', b_text, re.IGNORECASE)
                if p_m:
                    a_dict["path"] = p_m.group(1).strip()
                    b_text = re.sub(r'<(?:path|file|filename|target|target_file|targetfile|dest)>[^<>\r\n]+</(?:path|file|filename|target|target_file|targetfile|dest)>', '', b_text, flags=re.IGNORECASE).strip()
                else:
                    lines = [l.strip() for l in b_text.splitlines() if l.strip()]
                    if lines and "." in lines[0] and len(lines[0]) < 100 and not any(k in lines[0] for k in ("<", "{", "(", "import", "def", "class", "=", " ", "\t")):
                        a_dict["path"] = lines[0]
                        b_text = "\n".join(b_text.splitlines()[1:]).strip()

            def _strip_code_fence(s: str, target_path: str) -> str:
                if not s:
                    return s
                if str(target_path or "").lower().endswith((".md", ".markdown", ".mdx")):
                    return s
                st = s.strip()
                if st.startswith("```"):
                    first_nl = st.find("\n")
                    if first_nl != -1:
                        inner = st[first_nl + 1:]
                        if inner.rstrip().endswith("```"):
                            inner = inner.rstrip()[:-3].rstrip("\r\n")
                        return inner
                return s

            if t_name == "write":
                c_m = re.search(r'<(?:content|code|codecontent)>([\s\S]*?)</(?:content|code|codecontent)>', b_text, re.IGNORECASE)
                if c_m and "content" not in a_dict:
                    a_dict["content"] = c_m.group(1).strip()
                elif "content" not in a_dict and b_text:
                    a_dict["content"] = b_text
                if "content" in a_dict:
                    a_dict["content"] = _strip_code_fence(a_dict["content"], a_dict.get("path", ""))
            elif t_name == "edit":
                old_m = re.search(r'<old>(.*?)</old>', b_text, re.DOTALL | re.IGNORECASE)
                new_m = re.search(r'<new>(.*?)</new>', b_text, re.DOTALL | re.IGNORECASE)
                if old_m:
                    a_dict["old"] = _strip_code_fence(old_m.group(1), a_dict.get("path", ""))
                if new_m:
                    a_dict["new"] = _strip_code_fence(new_m.group(1), a_dict.get("path", ""))
                elif not old_m and "new" not in a_dict and b_text:
                    a_dict["new"] = _strip_code_fence(b_text, a_dict.get("path", ""))
            elif t_name in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh", "execute_command", "run_shell_command", "shell_command"):
                if b_text and "cmd" not in a_dict:
                    a_dict["cmd"] = _strip_code_fence(b_text, "")
            elif t_name in ("scratch", "todo", "tasks"):
                if b_text and "note" not in a_dict:
                    a_dict["note"] = b_text
            elif t_name == "web":
                if "query" not in a_dict and b_text:
                    a_dict["query"] = b_text
            elif t_name == "ask":
                if "question" not in a_dict and b_text:
                    a_dict["question"] = b_text
            elif t_name == "subagent":
                if not a_dict.get("goal") and not a_dict.get("task") and b_text:
                    a_dict["goal"] = b_text
            elif t_name == "exit_plan_mode":
                if b_text and not a_dict.get("plan") and not a_dict.get("content") and not a_dict.get("text"):
                    a_dict["plan"] = b_text
            elif t_name == "enter_plan_mode":
                if b_text and not a_dict.get("summary") and not a_dict.get("content") and not a_dict.get("text"):
                    a_dict["summary"] = b_text

        _NORM_NAMES = {
            "create_file": "write", "write_file": "write", "write_to_file": "write", "save_file": "write",
            "replace_file_content": "edit", "edit_file": "edit", "patch_file": "edit",
            "read_file": "read", "view_file": "read", "cat": "read",
            "list_directory": "ls", "list_dir": "ls",
            "grep": "search", "rg": "search", "ripgrep": "search", "find_in_files": "search",
            "run_command": "command", "execute_command": "command", "bash": "command", "sh": "command", "terminal": "command", "cmd": "command",
            "shell": "command", "exec": "command", "powershell": "command", "pwsh": "command", "run_shell_command": "command", "shell_command": "command",
            "web_search": "web", "search_web": "web", "fetch_web_page": "webfetch", "read_url_content": "webfetch", "read_browser_page": "webfetch",
        }

        raw_matches = []

        # Gemma 4 native syntax: <|tool_call>call:name{...}<tool_call|>
        gemma4_native_pattern = re.compile(
            r'<\|tool_call>call:(\w+)\s*(\{[\s\S]*?\})\s*<tool_call\|>',
            re.DOTALL | re.IGNORECASE,
        )
        _gemma4_kv_re = re.compile(
            r'([A-Za-z_][A-Za-z0-9_]*)\s*:\s*<\|"\|>([\s\S]*?)<\|"\|>',
            re.DOTALL,
        )
        for match in gemma4_native_pattern.finditer(text):
            if _inside_inline_code(match.start()):
                continue
            tool_name = _NORM_NAMES.get(match.group(1).lower(), match.group(1).lower())
            raw_obj = match.group(2).strip()
            attrs: Dict[str, str] = {}
            # First extract `<|"|>...<|"|>` fields directly so raw newlines & unescaped quotes in HTML/JS/CSS never break JSON!
            if '<|"|>' in raw_obj:
                for kv_m in _gemma4_kv_re.finditer(raw_obj):
                    attrs[kv_m.group(1)] = kv_m.group(2)
                # Also pick up simple non-string scalar fields (booleans/numbers) if present
                stripped_obj = _gemma4_kv_re.sub("", raw_obj)
                for sc_m in re.finditer(r'([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(true|false|\d+(?:\.\d+)?)', stripped_obj, re.IGNORECASE):
                    if sc_m.group(1) not in attrs:
                        attrs[sc_m.group(1)] = sc_m.group(2)
            if not attrs:
                norm_obj = raw_obj.replace('<|"|>', '"')
                norm_obj = re.sub(r'([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)\s*:', r'\1"\2":', norm_obj)
                try:
                    parsed_obj = json.loads(norm_obj, strict=False)
                    if isinstance(parsed_obj, dict):
                        attrs = {str(k): ("" if v is None else str(v)) for k, v in parsed_obj.items()}
                except Exception:
                    attrs = _parse_json_body(norm_obj, tool_name)
            _normalize_attrs(tool_name, attrs, "")
            raw_matches.append((match.start(), match.end(), tool_name, attrs))

        gemma_pattern = re.compile(
            r'<\|tool_call>call:(\w+)(?:\s+([^>]*?))?(?:\s*/>|>(.*?)</\|tool_call>)',
            re.DOTALL | re.IGNORECASE,
        )
        for match in gemma_pattern.finditer(text):
            if _inside_inline_code(match.start()):
                continue
            tool_name = _NORM_NAMES.get(match.group(1).lower(), match.group(1).lower())
            attrs_str = match.group(2) or ""
            body = (match.group(3) or "").strip()
            attrs = _parse_attrs(attrs_str)
            _normalize_attrs(tool_name, attrs, body)
            raw_matches.append((match.start(), match.end(), tool_name, attrs))

        # DeepSeek DSML syntax: <｜DSML｜invoke name="read" ...> or malformed < | DSML | invoke name="read path="src/player.js" />">
        dsml_invoke_pattern = re.compile(
            r'<\s*[｜|]\s*DSML\s*[｜|]\s*invoke\s+([^>]+)>(.*?)(?:</\s*[｜|]\s*DSML\s*[｜|]\s*invoke\s*>|$)',
            re.DOTALL | re.IGNORECASE,
        )
        dsml_param_pattern = re.compile(
            r'<\s*[｜|]\s*DSML\s*[｜|]\s*parameter\s+name=["\']([^"\']+)["\'][^>]*>(.*?)</\s*[｜|]\s*DSML\s*[｜|]\s*parameter\s*>',
            re.DOTALL | re.IGNORECASE,
        )
        for match in dsml_invoke_pattern.finditer(text):
            if _inside_inline_code(match.start()):
                continue
            open_tag_body = (match.group(1) or "").strip()
            inner_body = (match.group(2) or "").strip()
            nm_m = re.search(r'\bname\s*=\s*["\']?([^\s"\'/>]+)', open_tag_body, re.IGNORECASE)
            if not nm_m:
                continue
            base_name = nm_m.group(1).strip().lower()
            if base_name.startswith("tool:"):
                base_name = base_name[5:]
            tool_name = _NORM_NAMES.get(base_name, base_name)
            attrs: Dict[str, str] = {}
            # Parse all key="value" attributes from the remainder of the opening tag
            # (handles malformed DeepSeek forms like: name="read path="src/player.js" />")
            rest_tag = open_tag_body[nm_m.end():].lstrip('"\' ').rstrip('/>"\' ')
            if rest_tag:
                attrs.update(_parse_attrs(rest_tag))
            for pm in dsml_param_pattern.finditer(inner_body):
                pk = pm.group(1).strip().lower()
                pv = pm.group(2).strip()
                if pk.startswith("tool:"):
                    continue
                attrs[pk] = pv
            _normalize_attrs(tool_name, attrs, "")
            raw_matches.append((match.start(), match.end(), tool_name, attrs))

        body_pattern = re.compile(
            r'<tool:(\w+)(?:\s+([^>]*?))?\s*/?>(.*?)</(?:tool:)?(?:\1|tool)>',
            re.DOTALL | re.IGNORECASE,
        )
        for match in body_pattern.finditer(text):
            if _inside_inline_code(match.start()):
                continue
            tool_name = _NORM_NAMES.get(match.group(1).lower(), match.group(1).lower())
            attrs_str = (match.group(2) or "").rstrip("/").strip()
            body = match.group(3).strip()
            attrs = _parse_attrs(attrs_str)
            _normalize_attrs(tool_name, attrs, body)
            if tool_name.startswith(TOOL_NAME_PREFIX) and body:
                attrs.update(_parse_json_body(body, tool_name))
            raw_matches.append((match.start(), match.end(), tool_name, attrs))

        unclosed_body_pattern = re.compile(
            r'<tool:(write|edit|command|shell|bash|terminal|cmd|sh|run_command|subagent)\b(?:\s+([^>]*?))?\s*/?>\s*((?:(?!</?(?:tool:|tool_call|\|tool_call)).)+)$',
            re.DOTALL | re.IGNORECASE,
        )
        for match in unclosed_body_pattern.finditer(text):
            if _inside_inline_code(match.start()):
                continue
            tool_name = _NORM_NAMES.get(match.group(1).lower(), match.group(1).lower())
            attrs_str = (match.group(2) or "").rstrip("/").strip()
            body = match.group(3).strip()
            # Ignore stray placeholder mentions at end of prose such as "<tool:command>).".
            if body and (attrs_str or not re.fullmatch(r'[\s\)\.,;:\'"`>]+', body)):
                attrs = _parse_attrs(attrs_str)
                _normalize_attrs(tool_name, attrs, body)
                raw_matches.append((match.start(), match.end(), tool_name, attrs))

        single_tag_pattern = re.compile(r'<tool:(\w+)(?:\s+([^>]*?))?\s*(/?)>', re.DOTALL | re.IGNORECASE)
        for match in single_tag_pattern.finditer(text):
            if _inside_inline_code(match.start()):
                continue
            attrs_str = (match.group(2) or "").strip()
            is_self_closing = (match.group(3) == "/")
            # Bare non-self-closing tags without attributes (e.g. "np. <tool:write>, <tool:ls>") are prose mentions, not tool calls.
            if not is_self_closing and not attrs_str:
                continue
            tool_name = _NORM_NAMES.get(match.group(1).lower(), match.group(1).lower())
            attrs = _parse_attrs(attrs_str)
            _normalize_attrs(tool_name, attrs, "")
            raw_matches.append((match.start(), match.end(), tool_name, attrs))

        tool_call_block = re.compile(
            r'<tool_call>(?:call:)?(\w+)(?:\s+([^>]*?))?(?:\s*/>|>(.*?)</tool_call>)',
            re.DOTALL | re.IGNORECASE,
        )
        for match in tool_call_block.finditer(text):
            tool_name = _NORM_NAMES.get(match.group(1).lower(), match.group(1).lower())
            attrs_str = match.group(2) or ""
            body = (match.group(3) or "").strip()
            attrs = _parse_attrs(attrs_str)
            _normalize_attrs(tool_name, attrs, body)
            raw_matches.append((match.start(), match.end(), tool_name, attrs))
        dec = json.JSONDecoder()
        scan_pos = 0
        while scan_pos < len(text):
            idx_obj = text.find("{", scan_pos)
            idx_arr = text.find("[", scan_pos)
            candidates = [p for p in (idx_obj, idx_arr) if p != -1]
            if not candidates:
                break
            start_idx = min(candidates)
            try:
                parsed, end_offset = dec.raw_decode(text[start_idx:])
                full_end = start_idx + end_offset
                calls = parsed if isinstance(parsed, list) else [parsed]
                has_tool = False
                for call_obj in calls:
                    if not isinstance(call_obj, dict):
                        continue
                    raw_name = call_obj.get("tool_name") or call_obj.get("name") or call_obj.get("tool") or ""
                    if not raw_name and isinstance(call_obj.get("function"), dict):
                        raw_name = call_obj["function"].get("name", "")
                    elif not raw_name and isinstance(call_obj.get("function"), str):
                        raw_name = call_obj["function"]
                    if not raw_name:
                        continue
                    norm_name = _NORM_NAMES.get(str(raw_name).lower().strip(), str(raw_name).lower().strip())
                    args: Dict[str, str] = {}
                    raw_args = call_obj.get("arguments") or call_obj.get("args") or call_obj.get("parameters")
                    if isinstance(raw_args, str):
                        try:
                            raw_args = json.loads(raw_args)
                        except Exception:
                            raw_args = {}
                    if isinstance(raw_args, dict):
                        args.update({str(k).lower(): str(v) if not isinstance(v, (dict, list)) else json.dumps(v, ensure_ascii=False) for k, v in raw_args.items()})
                    for k, v in call_obj.items():
                        k_low = str(k).lower()
                        if k_low not in ("tool_name", "name", "tool", "tool_call_id", "id", "type", "function", "arguments", "args", "parameters"):
                            if k_low not in args:
                                args[k_low] = str(v) if not isinstance(v, (dict, list)) else json.dumps(v, ensure_ascii=False)

                    # Normalize common parameter aliases
                    for p_alias in ("targetfile", "target_file", "filepath", "file_path", "filename", "file_name", "absolutepath", "absolute_path", "dest", "destination"):
                        if p_alias in args and "path" not in args:
                            args["path"] = args[p_alias]
                    for c_alias in ("codecontent", "code_content", "code", "replacementcontent", "replacement_content", "new_content"):
                        if c_alias in args and "content" not in args:
                            args["content"] = args[c_alias]
                    for o_alias in ("targetcontent", "target_content", "old_str", "old_content", "search", "original"):
                        if o_alias in args and "old" not in args:
                            args["old"] = args[o_alias]
                    for n_alias in ("replacementcontent", "replacement_content", "new_str", "new_content", "replace"):
                        if n_alias in args and "new" not in args:
                            args["new"] = args[n_alias]
                    for cmd_alias in ("commandline", "command_line", "command", "script", "exec"):
                        if cmd_alias in args and "cmd" not in args:
                            args["cmd"] = args[cmd_alias]

                    m_start = start_idx
                    m_end = full_end
                    pre_text = text[:start_idx].rstrip()
                    if pre_text.endswith("```json") or pre_text.endswith("```"):
                        fence_idx = pre_text.rfind("```")
                        if fence_idx != -1:
                            m_start = fence_idx
                    post_text = text[full_end:].lstrip()
                    if post_text.startswith("```"):
                        m_end = full_end + text[full_end:].find("```") + 3

                    raw_matches.append((m_start, m_end, norm_name, args))
                    has_tool = True
                scan_pos = full_end if has_tool else (start_idx + 1)
            except Exception:
                scan_pos = start_idx + 1

        raw_matches.sort(key=lambda m: (m[0], -m[1]))

        non_overlapping = []
        last_end = 0
        for start, end, tool_name, attrs in raw_matches:
            if start >= last_end:
                non_overlapping.append((start, end, tool_name, attrs))
                last_end = end

        segments: List[Tuple[str, Any]] = []
        pos = 0
        last_tool_sig: Optional[Tuple[str, str, str]] = None
        for start, end, tool_name, attrs in non_overlapping:
            if start > pos:
                raw_chunk = text[pos:start]
                clean_chunk = self.strip_xml_tool_calls(raw_chunk).strip()
                clean_chunk = re.sub(r'</?(?:tool_response|tool_call|function_call)[^>]*>', '', clean_chunk, flags=re.IGNORECASE).strip()
                if clean_chunk:
                    segments.append(("text", clean_chunk))
                    last_tool_sig = None

            # Deduplicate immediate identical tool calls (e.g. repeated write calls for same file).
            # Never collapse consecutive subagents: they carry name/goal instead of path/content.
            cur_path = str(
                attrs.get("path") or attrs.get("targetfile") or attrs.get("file") or attrs.get("cmd")
                or attrs.get("name") or attrs.get("role") or ""
            ).strip()
            cur_content = str(
                attrs.get("content") or attrs.get("code") or attrs.get("codecontent")
                or attrs.get("goal") or attrs.get("task") or ""
            ).strip()
            cur_sig = (tool_name, cur_path, cur_content[:100])
            if tool_name != "subagent" and last_tool_sig and cur_sig == last_tool_sig:
                pos = end
                continue

            last_tool_sig = cur_sig
            segments.append(("tool", (tool_name, attrs)))
            pos = end

        if pos < len(text):
            raw_chunk = text[pos:]
            clean_chunk = self.strip_xml_tool_calls(raw_chunk).strip()
            clean_chunk = re.sub(r'</?(?:tool_response|tool_call|function_call)[^>]*>', '', clean_chunk, flags=re.IGNORECASE).strip()
            if clean_chunk:
                segments.append(("text", clean_chunk))

        return segments

    def parse_xml_tool_calls(self, text: str) -> List[Tuple[str, Dict[str, str]]]:
        segments = self.parse_chronological_segments(text)
        return [data for kind, data in segments if kind == "tool"]

    _CMD_ALIASES = ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command")

    def _is_mode_bypass(self, mode: str) -> bool:
        """Return True when bypass is enabled for the given mode."""
        mode_low = str(mode or "auto").lower().strip()
        ctx = getattr(self, "ctx", None)
        ctx_perms = getattr(ctx, "permissions", None) if ctx is not None else None
        if isinstance(ctx_perms, dict) and ctx_perms:
            tools = ("read", "ls", "glob", "search", "write", "edit", "command")
            return all(str(ctx_perms.get(t, "")).lower().strip() == "allow" for t in tools)
        try:
            from ..core.settings import get_settings
            if get_settings().is_mode_bypass(mode_low):
                return True
        except Exception:
            pass
        workdir = getattr(ctx, "workdir", self.workdir) if ctx is not None else self.workdir
        try:
            from ..core.settings import SettingsManager
            if SettingsManager(workdir).is_mode_bypass(mode_low):
                return True
        except Exception:
            pass
        return False

    def check_tool_permission(self, tool_name: str, args: Dict[str, Any], mode: str) -> str:
        """Evaluate granular permission: returns 'allow', 'ask', or 'deny'."""
        import fnmatch
        name = tool_name.lower().strip()
        mode_low = str(mode or "auto").lower().strip()
        if mode_low == "plan" and (name in ("write", "edit", "multi_edit", "subagent", "spawn_subagent", "task") or name in self._CMD_ALIASES):
            return "deny"
        if name == "memory":
            act = str((args or {}).get("action") or "list").strip().lower()
            if mode_low == "plan" and act in ("add", "remove", "clear"):
                return "deny"
            return "allow"
        if self._is_mode_bypass(mode_low):
            return "allow"

        ctx = getattr(self, "ctx", None)
        workdir = getattr(ctx, "workdir", self.workdir) if ctx is not None else self.workdir
        out_of_workspace = False
        # Auto mode never prompts, inside or outside the workspace, so the
        # boundary only matters for the other modes. Explicit 'deny' still applies.
        if mode_low != "auto":
            try:
                from ..core.sandbox import is_out_of_workspace_tool
                out_of_workspace, _ = is_out_of_workspace_tool(name, args or {}, workdir)
            except Exception:
                out_of_workspace = False

        def _resolve_decision(dec: str) -> str:
            d = str(dec or "").lower().strip()
            if d not in ("allow", "ask", "deny"):
                d = "ask"
            # Auto mode never asks: 'ask' means go ahead, only 'deny' stops a tool.
            if mode_low == "auto" and d == "ask":
                return "allow"
            # In code mode, file edits inside the workspace flow to the live
            # ApprovalBar + post-turn Approve/Remove rollback instead of blocking
            # mid-turn before every write/edit.
            if mode_low == "code" and d == "ask" and name in ("write", "edit", "multi_edit") and not out_of_workspace:
                return "allow"
            return d

        ctx_perms = getattr(ctx, "permissions", None) if ctx is not None else None
        perms: Optional[Dict[str, Any]] = None
        if isinstance(ctx_perms, dict) and ctx_perms:
            perms = dict(ctx_perms)
        else:
            try:
                from ..core.settings import get_settings, SettingsManager
                cfg = get_settings().config or {}
                if not isinstance(cfg.get("permissions"), dict) and not isinstance(cfg.get("permissions_by_mode"), dict):
                    cfg = SettingsManager(getattr(ctx, "workdir", self.workdir) if ctx is not None else self.workdir).config
                base_perms = cfg.get("permissions")
                mode_perms = (cfg.get("permissions_by_mode") or {}).get(mode_low)
                if isinstance(base_perms, dict) or isinstance(mode_perms, dict):
                    perms = dict(base_perms or {})
                    if isinstance(mode_perms, dict):
                        perms.update(mode_perms)
            except Exception:
                perms = None
            if not perms:
                fallback_perms = getattr(self, "permissions", None)
                if isinstance(fallback_perms, dict):
                    perms = dict(fallback_perms)

        if not perms or not isinstance(perms, dict):
            if out_of_workspace:
                return "ask"
            if mode_low == "code" and name in self._CMD_ALIASES:
                return "ask"
            return "allow"

        rule = perms.get(name)
        if rule is None and name in self._CMD_ALIASES:
            rule = perms.get("command") or perms.get("bash")
        if rule is None and name == "multi_edit":
            rule = perms.get("edit")

        if rule is None:
            if out_of_workspace:
                return "ask"
            if mode_low == "code" and name in self._CMD_ALIASES:
                return "ask"
            return "allow"

        if isinstance(rule, str):
            return _resolve_decision(rule)

        if isinstance(rule, dict):
            target = ""
            if name in self._CMD_ALIASES:
                target = str(args.get("cmd") or args.get("command") or "").strip()
            elif name in ("write", "edit", "multi_edit", "read"):
                target = str(args.get("path") or "").strip()

            for pattern, decision in rule.items():
                if fnmatch.fnmatch(target, pattern):
                    d = str(decision).lower().strip()
                    if d in ("allow", "ask", "deny"):
                        return _resolve_decision(d)
            return _resolve_decision("ask")

        return "allow"

    def execute_tool(self, tool_name: str, args: Dict[str, str], ctx: Any = None,
                   ask: bool = True, notify: bool = True) -> Dict[str, Any]:
        """Run one tool.

        ctx:  override the AgentContext. Subagents get their own instance so
              their scratch/todo list does not land on the lead agent's
              checklist. Defaults to the runner context.
        ask:    set False for subagent calls. Subagents work without popping the
                approval dialog (variant C: the commit modal stays the gate).
        notify: set False for subagent calls. Without this a subagent's own tool
                activity fires on_tool_start/on_tool_finish and lands in the lead
                agent's chat as extra markers next to the subagent marker.
        """
        name = tool_name.lower().strip()
        try:
            from ..core.settings import get_settings
            _dis = {str(t).strip().lower() for t in (get_settings().config.get("disabled_tools") or []) if str(t).strip()}
        except Exception:
            _dis = set()
        _alias_to_doc = {
            "shell": "command", "bash": "command", "terminal": "command", "sh": "command", "cmd": "command", "run_command": "command",
            "web": "fetch", "web_fetch": "fetch", "web_search": "fetch",
            "scratch": "todo",
            "multi_edit": "edit",
            "code_search": "search",
        }
        canonical_tool = _alias_to_doc.get(name, name)
        if name in _dis or canonical_tool in _dis:
            return {
                "success": False,
                "error": f"Tool '{canonical_tool}' is disabled by user in /tools.",
            }

        # Without this every tool that takes a context (ls, read, write, glob,
        # search...) got None and died on "NoneType has no attribute
        # resolve_path". The subagent window showed it twice in a row.
        ctx = ctx if ctx is not None else self.ctx

        mode = getattr(ctx, "mode", "auto")
        if mode == "plan" and name in ("write", "edit", "multi_edit", "command", "subagent", "spawn_subagent", "task"):
            return {
                "success": False,
                "error": (
                    f"PLAN MODE ACTIVE: '{name}' is not available in Plan mode - the app "
                    "refuses it, so do not call it again in this turn. Record your plan "
                    "with <tool:todo action=\"set\" todos=\"step one|step two\" /> (one "
                    "call, 4-8 steps, each step naming the file it touches) and then write "
                    "the plan out for the user: Goal / Files to create / Files to change / "
                    "Steps / How to verify. The plan is executed later, in Code mode."
                ),
            }

        # Old arguments are cleared from the copy of the history the model sees.
        # A model that copies the clearing note back would destroy the file.
        if name in ("write", "edit", "multi_edit", "multiedit") and _has_cleared_text(args):
            return {
                "success": False,
                "error": (
                    "the content is only a note about cleared history, not real text. "
                    "Read the file again and send the full content."
                ),
            }

        # An empty argument is a malformed call, not something to confirm.
        # `<tool:command />` with no cmd reaches here as args={}, and asking
        # "allow running this?" with a blank command pops a dialog the user
        # cannot judge - they cannot see what they would be allowing. The model
        # needs to be told what was wrong so it can send the real call.
        if name in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command") and not str(args.get("cmd", "") or args.get("command", "") or "").strip():
            return {
                "success": False,
                "error": (
                    'The command tool was called with no command. Send it as '
                    '<tool:command cmd="the shell command to run" /> with the '
                    "command inside the cmd attribute. If you were trying to "
                    "look something up rather than run it, you want a different "
                    "tool: <tool:mcp /> lists MCP servers, <tool:ls /> lists a "
                    "directory, <tool:search /> searches files."
                ),
                "kind": "missing_argument",
            }


        perm_decision = self.check_tool_permission(name, args, mode)
        if perm_decision == "deny" and mode != "plan":
            return {
                "success": False,
                "error": f"Permission denied: execution of tool '{name}' is forbidden by permissions configuration.",
            }

        # Normalize tool family for lifecycle hooks (`PreToolUse` / `PostToolUse`)
        if name in ("multi_edit", "multiedit"):
            _hook_tool = "multi_edit"
        elif name in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command"):
            _hook_tool = "command"
        else:
            _hook_tool = name

        _hook_args = dict(args or {})
        if _hook_tool in ("write", "edit", "multi_edit") and not _hook_args.get("path"):
            _hook_args["path"] = (
                args.get("file") or args.get("targetfile") or args.get("target_file")
                or args.get("filepath") or args.get("file_path") or args.get("filename")
                or args.get("file_name") or args.get("dest") or args.get("target") or ""
            )
        elif _hook_tool == "command" and not _hook_args.get("cmd"):
            _hook_args["cmd"] = args.get("command") or args.get("command_line") or ""

        if _hook_tool in ("write", "edit", "multi_edit", "command"):
            try:
                from ..core.custom_extensions import run_pre_tool_hooks
                pre_res = run_pre_tool_hooks(getattr(ctx, "workdir", self.workdir), _hook_tool, _hook_args)
                if pre_res.get("blocked"):
                    reason = str(pre_res.get("reason") or f"Blocked by PreToolUse hook on '{_hook_tool}'.")
                    tgt_lbl = str(_hook_args.get("cmd") or _hook_args.get("path") or _hook_tool)
                    err_res = {"success": False, "error": f"Blocked by PreToolUse hook: {reason}", "blocked_by_hook": True}
                    if notify and self.on_tool_start:
                        self.on_tool_start(_hook_tool, tgt_lbl)
                    if notify and self.on_tool_finish:
                        self.on_tool_finish(_hook_tool, tgt_lbl, err_res)
                    return err_res
            except Exception:
                pass

        should_ask = (perm_decision == "ask")
        if should_ask and self.ask_handler and ask:
            cmd_val = args.get("cmd") or args.get("command") or ""
            target = args.get("path") or cmd_val or name
            diff_info = ""
            if name in ("edit", "multi_edit"):
                old_lines = len(args.get("old", "").splitlines())
                new_lines = len(args.get("new", "").splitlines())
                diff_info = f"+{new_lines} -{old_lines} lines"
            elif name == "write":
                diff_info = f"+{len(args.get('content', '').splitlines())} lines"
            elif name in self._CMD_ALIASES:
                diff_info = f"command: {cmd_val}"

            details = {
                "action": name,
                "target": target,
                "path": args.get("path", target),
                "cmd": cmd_val,
                "old": args.get("old", ""),
                "new": args.get("new", ""),
                "content": args.get("content", ""),
                "diff_info": diff_info,
                "file_count": 1,
            }
            try:
                approved = self.ask_handler(
                    f"Allow agent to execute '{name}' on '{target}' ({diff_info})?",
                    ["Yes, proceed", "No, skip"],
                    details,
                )
            except TypeError:
                approved = self.ask_handler(
                    f"Allow agent to execute '{name}' on '{target}' ({diff_info})?",
                    ["Yes, proceed", "No, skip"],
                )
            if approved not in ("Yes, proceed", "allow", "yes"):
                return {
                    "success": False,
                    "error": f"User rejected execution of '{name}': {target}. Do not retry this action without the user's permission.",
                }

        try:
            if name == "read":
                path = (
                    args.get("path")
                    or args.get("file")
                    or args.get("targetfile")
                    or args.get("target_file")
                    or args.get("filepath")
                    or args.get("file_path")
                    or args.get("filename")
                    or args.get("file_name")
                    or args.get("target")
                    or ""
                )
                lines = args.get("lines")
                if not path:
                    err_res = {
                        "success": False,
                        "error": "missing required attribute 'path'",
                        "missing": "path",
                        "example": '<tool:read path="filename.ext" />',
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("read", "")
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("read", "", err_res)
                    return err_res
                if notify and self.on_tool_start:
                    self.on_tool_start("read", path)
                res = tool_read(ctx, path, lines)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("read", path, res)
                return res

            elif name == "edit":
                path = (
                    args.get("path")
                    or args.get("file")
                    or args.get("targetfile")
                    or args.get("target_file")
                    or args.get("filepath")
                    or args.get("file_path")
                    or args.get("filename")
                    or args.get("file_name")
                    or args.get("target")
                    or ""
                )
                old = (
                    args.get("old")
                    or args.get("targetcontent")
                    or args.get("target_content")
                    or args.get("old_str")
                    or args.get("old_content")
                    or args.get("search")
                    or args.get("original")
                    or ""
                )
                new = (
                    args.get("new")
                    or args.get("replacementcontent")
                    or args.get("replacement_content")
                    or args.get("new_str")
                    or args.get("new_content")
                    or args.get("replace")
                    or args.get("content")
                    or ""
                )
                if not path and (old or new):
                    combined = f"{old}\n{new}"
                    p_m = re.search(r'<(?:path|file|filename|target|target_file|targetfile|dest)>([^<>\r\n]+)</(?:path|file|filename|target|target_file|targetfile|dest)>', combined, re.IGNORECASE)
                    if p_m:
                        path = p_m.group(1).strip()
                if not path:
                    err_res = {
                        "success": False,
                        "error": "missing required attribute 'path'",
                        "missing": "path",
                        "example": '<tool:edit path="file.ext"><old>exact text</old><new>replacement</new></tool:edit>',
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("edit", "")
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("edit", "", err_res)
                    return err_res
                if not old:
                    err_res = {
                        "success": False,
                        "error": "missing <old> snippet to replace",
                        "missing": "old snippet (<old>...</old>)",
                        "example": '<tool:edit path="' + path + '"><old>exact text to replace</old><new>replacement</new></tool:edit>',
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("edit", path)
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("edit", path, err_res)
                    return err_res
                if notify and self.on_tool_start:
                    self.on_tool_start("edit", path)
                res = tool_edit(ctx, path, old, new)
                if isinstance(res, dict) and res.get("success", True):
                    try:
                        from ..core.custom_extensions import run_post_tool_hooks
                        hook_res = run_post_tool_hooks(getattr(ctx, "workdir", self.workdir), "edit", args)
                        if hook_res:
                            res["hook_results"] = hook_res
                    except Exception:
                        pass
                if notify and self.on_tool_finish:
                    self.on_tool_finish("edit", path, res)
                return res

            elif name in ("multi_edit", "multiedit"):
                path = args.get("path") or args.get("file") or args.get("filepath") or args.get("file_path") or ""
                raw_edits = args.get("edits") if args.get("edits") is not None else args.get("content", "")
                if isinstance(raw_edits, str):
                    try:
                        raw_edits = json.loads(raw_edits)
                    except Exception:
                        raw_edits = []
                if not path:
                    err_res = {"success": False, "error": "missing required attribute 'path'"}
                    if notify and self.on_tool_start:
                        self.on_tool_start("multi_edit", "")
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("multi_edit", "", err_res)
                    return err_res
                if notify and self.on_tool_start:
                    self.on_tool_start("multi_edit", path)
                res = tool_multi_edit(ctx, path, raw_edits if isinstance(raw_edits, list) else [])
                if isinstance(res, dict) and res.get("success", True):
                    try:
                        from ..core.custom_extensions import run_post_tool_hooks
                        hook_res = run_post_tool_hooks(getattr(ctx, "workdir", self.workdir), "multi_edit", _hook_args)
                        if hook_res:
                            res["hook_results"] = hook_res
                    except Exception:
                        pass
                if notify and self.on_tool_finish:
                    self.on_tool_finish("multi_edit", path, res)
                return res

            elif name == "write":
                path = (
                    args.get("path")
                    or args.get("file")
                    or args.get("targetfile")
                    or args.get("target_file")
                    or args.get("filepath")
                    or args.get("file_path")
                    or args.get("filename")
                    or args.get("file_name")
                    or args.get("dest")
                    or args.get("destination")
                    or args.get("target")
                    or ""
                )
                content = (
                    args.get("content")
                    or args.get("codecontent")
                    or args.get("code_content")
                    or args.get("code")
                    or args.get("replacementcontent")
                    or args.get("text")
                    or args.get("body")
                    or args.get("data")
                    or ""
                )
                if not path and content:
                    p_m = re.search(r'<(?:path|file|filename|target|target_file|targetfile|dest)>([^<>\r\n]+)</(?:path|file|filename|target|target_file|targetfile|dest)>', content, re.IGNORECASE)
                    if p_m:
                        path = p_m.group(1).strip()
                        content = re.sub(r'<(?:path|file|filename|target|target_file|targetfile|dest)>[^<>\r\n]+</(?:path|file|filename|target|target_file|targetfile|dest)>', '', content, flags=re.IGNORECASE).strip()
                    else:
                        lines = [l.strip() for l in content.splitlines() if l.strip()]
                        if lines and "." in lines[0] and len(lines[0]) < 100 and not any(k in lines[0] for k in ("<", "{", "(", "import", "def", "class", "=", " ", "\t")):
                            path = lines[0]
                            content = "\n".join(content.splitlines()[1:]).strip()
                if not path:
                    err_res = {
                        "success": False,
                        "error": "missing required attribute 'path'",
                        "missing": "path",
                        "example": '<tool:write path="filename.ext">content</tool:write>',
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("write", "")
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("write", "", err_res)
                    return err_res
                if not content:
                    err_res = {
                        "success": False,
                        "error": "missing file content to write",
                        "missing": "content",
                        "example": '<tool:write path="' + path + '">file content here</tool:write>',
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("write", path)
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("write", path, err_res)
                    return err_res
                if notify and self.on_tool_start:
                    self.on_tool_start("write", path)
                res = tool_write(ctx, path, content)
                if isinstance(res, dict) and res.get("success", True):
                    try:
                        from ..core.custom_extensions import run_post_tool_hooks
                        hook_res = run_post_tool_hooks(getattr(ctx, "workdir", self.workdir), "write", args)
                        if hook_res:
                            res["hook_results"] = hook_res
                    except Exception:
                        pass
                if notify and self.on_tool_finish:
                    self.on_tool_finish("write", path, res)
                return res

            elif name == "ls":
                path = args.get("path") or args.get("dir") or "."
                if notify and self.on_tool_start:
                    self.on_tool_start("ls", path)
                res = tool_ls(ctx, path)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("ls", path, res)
                return res

            elif name == "glob":
                pattern = args.get("pattern", "*")
                dir_path = args.get("dir", ".")
                if notify and self.on_tool_start:
                    self.on_tool_start("glob", pattern)
                res = tool_glob(ctx, pattern, dir_path)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("glob", pattern, res)
                return res

            elif name in ("search", "grep", "rg", "ripgrep", "find_in_files"):
                query = args.get("query") or args.get("pattern") or args.get("regex") or ""
                path = args.get("path") or args.get("dir") or "."
                literal = str(args.get("literal", "")).lower() in ("true", "1", "yes")
                if not query:
                    err_res = {
                        "success": False,
                        "error": "missing required attribute 'query'",
                        "missing": "query",
                        "example": '<tool:search query="search_term" path="." />',
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("search", "")
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("search", "", err_res)
                    return err_res
                if notify and self.on_tool_start:
                    self.on_tool_start("search", query)
                res = tool_search(ctx, query, path, literal=literal)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("search", query, res)
                return res

            elif name in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command"):
                cmd = args.get("cmd") or args.get("command") or args.get("command_line") or ""
                if not cmd:
                    err_res = {
                        "success": False,
                        "error": "missing required attribute 'cmd'",
                        "missing": "cmd",
                        "example": '<tool:command cmd="command_line" />',
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("command", "")
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("command", "", err_res)
                    return err_res
                is_bg = str(args.get("background", "") or args.get("daemon", "")).lower() in ("true", "1", "yes")
                if notify and self.on_tool_start:
                    target_display = f"{cmd} (background)" if is_bg else cmd
                    self.on_tool_start("command", target_display)
                self.detach_requested = False
                try:
                    res = tool_command(
                        ctx,
                        cmd,
                        background=is_bg,
                        detach_check=lambda: self.detach_requested,
                    )
                finally:
                    self.detach_requested = False
                if isinstance(res, dict) and res.get("success", True):
                    try:
                        from ..core.custom_extensions import run_post_tool_hooks
                        hook_res = run_post_tool_hooks(getattr(ctx, "workdir", self.workdir), "command", _hook_args)
                        if hook_res:
                            res["hook_results"] = hook_res
                    except Exception:
                        pass
                if notify and self.on_tool_finish:
                    self.on_tool_finish("command", cmd, res)
                return res

            elif name in ("task", "tasks", "bg_task", "background_task"):
                from .tasks import BackgroundTaskManager
                mgr = BackgroundTaskManager.get_instance()
                action = str(args.get("action", "list")).lower()
                tid = str(args.get("task_id", "") or args.get("id", "")).strip()
                if notify and self.on_tool_start:
                    self.on_tool_start("task", f"{action} {tid}".strip())
                if action == "kill":
                    ok = mgr.kill_task(tid)
                    res = {"success": ok, "task_id": tid, "action": "kill"}
                elif action in ("status", "logs", "read"):
                    t = mgr.get_task(tid)
                    if t:
                        logs = t.read_logs()
                        res = {"success": True, "task_id": tid, "running": t.is_running(), "status": "running" if t.is_running() else f"finished (code {t.poll()})", "logs": logs}
                    else:
                        res = {"success": False, "error": f"Task '{tid}' not found."}
                else:
                    tasks_list = mgr.list_tasks()
                    res = {"success": True, "tasks": tasks_list}
                if notify and self.on_tool_finish:
                    self.on_tool_finish("task", f"{action} {tid}".strip(), res)
                return res


            elif name in ("web", "webfetch", "fetch", "web_fetch"):
                target = args.get("query") or args.get("url") or args.get("q") or ""
                if not target:
                    err_res = {
                        "success": False,
                        "error": "missing required attribute 'query' or 'url'",
                        "missing": "query",
                        "example": '<tool:web query="search query" /> or <tool:webfetch url="https://example.com" />',
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("web", "")
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("web", "", err_res)
                    return err_res
                if notify and self.on_tool_start:
                    self.on_tool_start("web", target)
                res = tool_web(ctx, target)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("web", target, res)
                return res

            elif name == "browser":
                from .tools import tool_browser
                task_arg = str(args.get("task") or args.get("goal") or "").strip()
                url_arg = str(args.get("url") or args.get("path") or args.get("file") or "").strip()
                port_raw = args.get("port")
                port_arg = int(port_raw) if port_raw not in (None, "") and str(port_raw).strip().isdigit() else None
                device_arg = str(args.get("device") or args.get("viewport") or "desktop").strip().lower()
                action = str(args.get("action") or ("run" if (task_arg or url_arg) else "snapshot")).strip()
                if action == "open" and task_arg:
                    action = "run"
                sel_arg = str(args.get("selector") or "").strip()
                txt_arg = str(args.get("text") or "")
                dir_arg = str(args.get("direction") or "down").strip()
                submit_arg = str(args.get("submit", "")).strip().lower() in ("true", "1", "yes")
                idx_raw = args.get("index")
                idx_arg = int(idx_raw) if idx_raw not in (None, "") and str(idx_raw).isdigit() else None
                x_raw, y_raw = args.get("x"), args.get("y")
                x_arg = int(float(x_raw)) if x_raw not in (None, "") else None
                y_arg = int(float(y_raw)) if y_raw not in (None, "") else None
                target_lbl = url_arg or f"{action} {sel_arg or (f'#{idx_arg}' if idx_arg else '')}".strip()
                if notify and self.on_tool_start:
                    self.on_tool_start("browser", target_lbl)
                res = tool_browser(
                    ctx,
                    action=action,
                    url=url_arg,
                    task=task_arg,
                    port=port_arg,
                    device=device_arg,
                    selector=sel_arg,
                    index=idx_arg,
                    text=txt_arg,
                    direction=dir_arg,
                    submit=submit_arg,
                    x=x_arg,
                    y=y_arg,
                )
                done_lbl = f"{url_arg} ({res.get('steps_count', 0)} steps)" if res.get("steps_count") else target_lbl
                if notify and self.on_tool_finish:
                    self.on_tool_finish("browser", done_lbl, res)
                return res

            elif name in ("scratch", "todo", "tasks"):
                action = args.get("action", "add")
                note = args.get("note", "")
                # A plan is recorded in one call:
                #   <tool:todo action="set" todos="step one|step two" />
                # Only `action` and `note` used to reach the tool, so every other
                # attribute was dropped and a whole checklist could never be
                # stored in one call.
                todos = args.get("todos", "")
                new_text = args.get("new_text", "") or args.get("newtext", "")
                raw_index = args.get("index")
                index_val: Optional[int] = None
                if raw_index not in (None, ""):
                    try:
                        index_val = int(str(raw_index).strip())
                    except (TypeError, ValueError):
                        index_val = None
                target_str = f"{action}: {note}" if note else action
                if todos:
                    target_str = f"{action}: {todos}"
                if notify and self.on_tool_start:
                    self.on_tool_start("todo", target_str)
                res = tool_scratch(
                    ctx,
                    action,
                    note,
                    index=index_val,
                    new_text=new_text,
                    todos=todos,
                )
                if notify and self.on_todo_updated:
                    self.on_todo_updated(res.get("visible_steps", []))
                if notify and self.on_tool_finish:
                    self.on_tool_finish("todo", target_str, res)
                return res

            elif name == "ask":
                question = args.get("question") or args.get("prompt") or args.get("note") or "Agent confirmation requested"
                options_str = args.get("options", "")
                if options_str:
                    if "|" in options_str:
                        options = [o.strip() for o in options_str.split("|") if o.strip()]
                    elif "," in options_str:
                        options = [o.strip() for o in options_str.split(",") if o.strip()]
                    else:
                        options = [options_str.strip()]
                else:
                    options = ["Yes", "No", "Always", "Cancel"]

                if notify and self.on_tool_start:
                    self.on_tool_start("ask", question)

                answer = ""
                if str(mode or "auto").lower().strip() == "auto":
                    # Auto mode never waits for the user.
                    answer = ("AUTO MODE: the user is not asked. Choose the most sensible "
                              "option yourself, state the assumption briefly and continue.")
                elif self.ask_handler:
                    answer = self.ask_handler(question, options)
                else:
                    answer = "Interactive confirmation modal unavailable"

                res = {"success": True, "question": question, "answer": answer}
                if notify and self.on_tool_finish:
                    self.on_tool_finish("ask", question, res)
                return res

            elif name in ("bugs", "tool_bugs"):
                if notify and self.on_tool_start:
                    self.on_tool_start("bugs", "")
                res = tool_bugs(ctx)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("bugs", "", res)
                return res

            elif name in ("code_search", "codesearch", "symbol_search"):
                query = args.get("query", "")
                if notify and self.on_tool_start:
                    self.on_tool_start("code_search", query)
                res = tool_code_search(ctx, query)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("code_search", query, res)
                return res

            elif name == "git_status":
                if notify and self.on_tool_start:
                    self.on_tool_start("git_status", "")
                res = tool_git_status(ctx)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("git_status", "", res)
                return res

            elif name == "git_diff":
                path = args.get("path", "")
                staged = str(args.get("staged", "")).lower() in ("true", "1", "yes")
                target_label = f"{'--staged ' if staged else ''}{path}".strip() or ("staged" if staged else "working tree")
                if notify and self.on_tool_start:
                    self.on_tool_start("git_diff", target_label)
                res = tool_git_diff(ctx, path=path, staged=staged)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("git_diff", target_label, res)
                return res

            elif name == "screenshot":
                target = str(args.get("target") or args.get("url") or args.get("path") or "auto").strip()
                sel_arg = str(args.get("selector") or "").strip()
                dev_arg = str(args.get("device") or "").strip()
                click_arg = str(args.get("click") or "").strip()
                fp_raw = args.get("full_page", False)
                full_page_arg = fp_raw if isinstance(fp_raw, bool) else str(fp_raw).strip().lower() in ("1", "true", "yes")
                lbl_parts = [target]
                if sel_arg:
                    lbl_parts.append(sel_arg)
                if dev_arg:
                    lbl_parts.append(dev_arg)
                lbl_shot = " · ".join(p for p in lbl_parts if p) or "auto"
                if notify and self.on_tool_start:
                    self.on_tool_start("screenshot", lbl_shot)
                res = tool_screenshot(
                    ctx,
                    target,
                    selector=sel_arg,
                    device=dev_arg,
                    full_page=full_page_arg,
                    click=click_arg,
                )
                if res.get("success") and not (self.vision_capable and self.vision_capable()):
                    res["note"] = "Screenshot captured and saved for the user to view in Web Screenshot Viewer (active model is text-only; do not call vision)."
                res_lbl = str(res.get("target") or lbl_shot).strip()
                if notify and self.on_tool_finish:
                    self.on_tool_finish("screenshot", res_lbl, res)
                return res

            elif name == "shots":
                url_arg = str(args.get("url") or args.get("target") or args.get("path") or "auto").strip()
                task_arg = str(args.get("task") or args.get("goal") or "").strip()
                dev_arg = str(args.get("device") or "").strip()
                mc_raw = args.get("max_captures") or args.get("max_pages") or 8
                try:
                    max_cap = max(1, min(12, int(mc_raw))) if mc_raw not in (None, "") else 8
                except Exception:
                    max_cap = 8
                raw_shots = args.get("shots")
                shots_arg = None
                if isinstance(raw_shots, str) and raw_shots.strip().startswith("["):
                    try:
                        import json as _json_shots
                        parsed_s = _json_shots.loads(raw_shots)
                        if isinstance(parsed_s, list):
                            raw_shots = parsed_s
                    except Exception:
                        raw_shots = None
                if isinstance(raw_shots, list):
                    shots_arg = [s for s in raw_shots if isinstance(s, dict)] or None

                lbl_shots = url_arg[:37] + "…" if len(url_arg) > 38 else url_arg
                if shots_arg:
                    lbl_shots = f"{lbl_shots} ({len(shots_arg)} captures)"
                if notify and self.on_tool_start:
                    self.on_tool_start("shots", lbl_shots)
                res = tool_shots(
                    ctx,
                    url=url_arg,
                    task=task_arg,
                    device=dev_arg,
                    max_captures=max_cap,
                    shots=shots_arg,
                    on_capture=(self.on_shot_captured if notify else None),
                )
                if res.get("success") and not (self.vision_capable and self.vision_capable()):
                    res["note"] = "Screenshots captured and saved for the user to view in Web Screenshot Viewer (active model is text-only; do not call vision)."
                raw_res_lbl = str(res.get("target") or url_arg or "shots").strip()
                res_lbl = raw_res_lbl[:37] + "…" if len(raw_res_lbl) > 38 else raw_res_lbl
                if notify and self.on_tool_finish:
                    self.on_tool_finish("shots", res_lbl, res)
                return res

            elif name == "vision":
                capable = bool(self.vision_capable and self.vision_capable())
                if not capable and self.refresh_vision_capability is not None:
                    # A cached "no vision" is sometimes just a stale/unknown
                    # detection (OpenCode Go publishes capabilities only on its
                    # own /models). Ask again before rejecting the call.
                    try:
                        capable = bool(self.refresh_vision_capability())
                    except Exception:
                        capable = False
                if not capable:
                    err_res = {
                        "success": False,
                        # Capability error the model cannot fix by retrying.
                        # It is shown on the card, but must not fail the turn.
                        "non_fatal": True,
                        "skipped": True,
                        "error": "The active model does not support vision or image analysis. Vision tool is disabled.",
                        "note": "Continue the task without image analysis (use read/search/command instead of vision). Do not call vision again in this turn.",
                    }
                    if notify and self.on_tool_start:
                        self.on_tool_start("vision", str(args.get("image_path") or args.get("path", "")))
                    if notify and self.on_tool_finish:
                        self.on_tool_finish("vision", str(args.get("image_path") or args.get("path", "")), err_res)
                    return err_res
                image_path = args.get("image_path") or args.get("path", "")
                question = args.get("question", "")
                if notify and self.on_tool_start:
                    self.on_tool_start("vision", image_path)
                res = tool_vision(ctx, image_path, question)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("vision", image_path, res)
                return res

            elif name == "memory":
                act = str(args.get("action") or "list").strip()
                scope = str(args.get("scope") or "project").strip()
                content = str(args.get("content") or args.get("text") or "")
                idx = int(args.get("index") or 0) if str(args.get("index") or "").isdigit() else 0
                query = str(args.get("query") or "")
                target = f"{act} ({scope})"
                if notify and self.on_tool_start:
                    self.on_tool_start("memory", target)
                res = tool_memory(self.ctx, action=act, content=content, scope=scope, index=idx, query=query)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("memory", target, res)
                return res

            elif name == "schedule":
                act = str(args.get("action") or "list").strip()
                spec = str(args.get("spec") or args.get("interval") or "").strip()
                p_txt = str(args.get("prompt") or args.get("text") or "").strip()
                jid = str(args.get("job_id") or args.get("id") or "").strip()
                target = f"{act} {spec or jid}".strip()
                if notify and self.on_tool_start:
                    self.on_tool_start("schedule", target)
                res = tool_schedule(self.ctx, action=act, spec=spec, prompt=p_txt, job_id=jid)
                if notify and self.on_tool_finish:
                    self.on_tool_finish("schedule", target, res)
                return res

            elif name == "mcp":
                wanted = (args.get("server") or args.get("name") or "").strip()
                if notify and self.on_tool_start:
                    # The server name has to be known *before* the callback:
                    # the start hook decides whether this call draws a card,
                    # and with an empty target it could not tell a bare
                    # listing from `<tool:mcp open server="X" />` and silenced
                    # both, hiding the tool list the model just fetched.
                    self.on_tool_start("mcp", wanted)
                res = self._mcp_open_server(wanted) if wanted else self._mcp_list_servers()
                if notify and self.on_tool_finish:
                    self.on_tool_finish("mcp", wanted, res)
                return res

            elif name == "subagent":
                return self.execute_subagents([args])

            elif name == "agent_note":
                # Only reachable if a subagent forgot to route through
                # execute_subagents. There is no lead agent to read a note.
                res = {
                    "success": False,
                    "error": "agent_note is only available inside a subagent. Use <tool:scratch action=\"add\" /> for your own checklist.",
                }
                if notify and self.on_tool_finish:
                    self.on_tool_finish("agent_note", "", res)
                return res

            elif name.startswith(TOOL_NAME_PREFIX):
                return self._execute_mcp_tool(name, args, notify)

            display_name = tool_name or name
            target_str = str(args.get("path") or args.get("prompt") or args.get("cmd") or args.get("target") or args.get("url") or "")
            has_vis = bool(self.vision_capable and self.vision_capable())
            allowed_tools = "read, write, edit, ls, glob, search, command, web, todo, ask, subagent, mcp, memory, screenshot, shots"
            if has_vis:
                allowed_tools += ", vision"
            err_res = {
                "success": False,
                "error": f"Tool '{display_name}' does not exist and cannot be executed.",
                "note": (
                    f"This tool is not available in CMDAI CODE. You must only use the officially available tools: {allowed_tools}. "
                    "To generate graphics, write SVG directly using 'write' or download files using 'command' (curl / powershell)."
                ),
            }
            if notify and self.on_tool_start:
                self.on_tool_start(display_name, target_str)
            if notify and self.on_tool_finish:
                self.on_tool_finish(display_name, target_str, err_res)
            return err_res
        except Exception as e:
            err_res = {"success": False, "error": str(e)}
            if notify and self.on_tool_finish:
                self.on_tool_finish(name, str(args.get("path") or args.get("cmd") or ""), err_res)
            return err_res

    def execute_subagents(
        self,
        calls: List[Dict[str, str]],
        on_progress: Optional[Callable[[Any], None]] = None,
        is_local: Optional[bool] = None,
        model_call: Optional[Callable[[List[Dict[str, Any]]], str]] = None,
        max_turns: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Run a batch of <tool:subagent ... /> calls.

        One task per call, so N calls produce N markers in the chat. A local
        model runs them one after another; an API model runs them all at once
        (SubagentOrchestrator.execute_tasks branches on is_local).
        """
        from .subagents.models import SubagentTask
        from .subagents.orchestrator import SUBAGENT_AVAILABLE_TOOLS, SubagentOrchestrator
        from .subagents.team_board import TeamBoard, TeamBoardRegistry
        from .tools import AgentContext

        calls = expand_subagent_calls(calls or [])
        if not calls:
            return {"success": False, "error": "subagent was called without a task", "subagents": []}

        if getattr(self.ctx, "workdir", None):
            self.workdir = self.ctx.workdir
        mode = getattr(self.ctx, "mode", "auto")
        orch = SubagentOrchestrator(engine=None)

        # Teams are available ONLY on API models and when enabled in settings.
        teams_allowed = not bool(is_local)
        if teams_allowed:
            try:
                from ..core.settings import SettingsManager
                teams_allowed = bool(
                    SettingsManager().config.get("settings", {}).get("enable_teams", True)
                )
            except Exception:
                teams_allowed = True

        session_id = str(getattr(self.ctx, "session_id", "") or "default")
        registry = TeamBoardRegistry.get_instance()
        ungrouped_count = sum(1 for c in calls if not (teams_allowed and str(c.get("team") or "").strip()))
        default_shared_board = TeamBoard() if (teams_allowed and ungrouped_count > 1) else None
        tasks: List[SubagentTask] = []

        for raw in calls:
            role = raw["role"]
            goal = raw["goal"]
            system = raw["system"]
            team_name = str(raw.get("team") or "").strip() if teams_allowed else ""
            if team_name:
                task_board: Optional[TeamBoard] = registry.get_or_create(session_id, team_name)
                task_board.register_member(role)
            else:
                task_board = default_shared_board
                if task_board is not None:
                    task_board.register_member(role)
            call_workdir = normalize_separators(raw.get("workdir") or self.workdir)
            wt_path = ""
            wt_branch = ""
            wt_name = ""
            wt_flag = raw.get("worktree")
            # Worktrees are opt-in via settings (`enable_worktree`, default False) or explicit `worktree=true`.
            # Collaborative teams share the workspace and serialize conflicting writes via per-file locks.
            if wt_flag is None:
                try:
                    from ..core.settings import SettingsManager
                    use_wt = bool(SettingsManager().config.get("settings", {}).get("enable_worktree", False))
                except Exception:
                    use_wt = False
            else:
                use_wt = str(wt_flag).strip().lower() not in ("false", "0", "no", "off")
            if use_wt:
                try:
                    from ..core.worktree import create_worktree
                    wt_res = create_worktree(self.workdir, role or "subagent")
                    if wt_res.get("ok") and wt_res.get("path"):
                        call_workdir = str(wt_res["path"])
                        wt_path = call_workdir
                        wt_branch = str(wt_res.get("branch") or "")
                        wt_name = str(wt_res.get("name") or "")
                except Exception:
                    pass
            task_ctx: Dict[str, Any] = {"workdir": call_workdir, "subagent_id": raw.get("_sid", ""), "team": team_name}
            try:
                from .subagents.stream import SubagentStream
                task_ctx["stream"] = SubagentStream(str(raw.get("_sid") or ""))
            except Exception:
                pass
            if wt_path:
                task_ctx["worktree_path"] = wt_path
                task_ctx["worktree_branch"] = wt_branch
                task_ctx["worktree_name"] = wt_name
            task = SubagentTask(
                role=role,
                goal=goal,
                system_prompt=system,
                # Explicit, not the dataclass default: SubagentTask.tools
                # defaults to a 4-item read-only list, and run_subagent only
                # falls back to SUBAGENT_AVAILABLE_TOOLS when tools is empty.
                tools=list(SUBAGENT_AVAILABLE_TOOLS),
                context=task_ctx,
                team_board=task_board,
            )
            tasks.append(task)

        # SubagentOrchestrator calls tool_executor_factory(role), not
        # factory(task), and it does so once per task in list order. Hand out
        # the matching task so two subagents with the same role stay separate.
        pending: Dict[str, List[SubagentTask]] = {}
        for t in tasks:
            pending.setdefault(t.role, []).append(t)

        def _make_executor(role: str):
            queue = pending.get(role) or []
            task = queue.pop(0) if queue else None
            # Per-subagent context so scratch/todo entries and queued images do
            # not bleed into the lead agent's context.
            sub_w = (task.context.get("workdir") if task and isinstance(task.context, dict) else None) or self.workdir
            sub_ctx = AgentContext(workdir=sub_w)
            sub_ctx.mode = mode
            sub_ctx.is_subagent = True

            def _exec(name: str, args: Dict[str, str]) -> Dict[str, Any]:
                n = (name or "").lower().strip()
                if n in ("shell", "terminal", "bash", "cmd", "sh", "run_command", "exec"):
                    n = "command"
                elif n in ("file_read", "read_file"):
                    n = "read"
                elif n in ("file_write", "write_file"):
                    n = "write"
                elif n in ("file_edit", "edit_file"):
                    n = "edit"
                if n in ("subagent", "spawn_subagent"):
                    return {"success": False, "error": "Subagents cannot spawn other subagents. Do your work directly."}
                if n in ("task", "tasks", "bg_task", "background_task"):
                    return {"success": False, "error": "Subagents cannot manage or spawn background tasks. Inspect files directly."}
                if n in ("todo", "tasks"):
                    n = "scratch"
                if n == "agent_note":
                    text = str(args.get("text") or args.get("note") or "").strip()
                    if text and task is not None:
                        task.notes.append(text)
                    return {"success": True, "note": text}
                if n == "ask":
                    # The user cannot answer mid-run and the lead agent is busy
                    # waiting, so ask would only pop a modal in the main window
                    # that the subagent then cannot read. Fail with the way out.
                    return {
                        "success": False,
                        "error": "You cannot ask anyone anything. Decide on your own and "
                                 "continue. If the lead agent needs to know something, put "
                                 "it in <tool:agent_note text=\"...\" />.",
                    }
                # notify=False: a subagent's own tools must not add markers to
                # the lead agent's chat or touch the main app's todo bar. Only the
                # one subagent marker shows.
                return self.execute_tool(n, args, ctx=sub_ctx, ask=False, notify=False)

            return _exec

        if is_local is None:
            provider = getattr(self, "provider_id", "local_gguf") or "local_gguf"
            is_local = provider in ("local_gguf", "local", "llama_cpp", "ollama")

        results = orch.execute_tasks(
            tasks,
            on_progress=on_progress,
            is_local=is_local,
            model_call=model_call,
            tool_executor=None,
            tool_executor_factory=_make_executor,
            max_turns=max_turns,
        )

        by_role: Dict[str, Any] = {t.role: t for t in tasks}
        agents: List[Dict[str, Any]] = []
        for r in results:
            task = by_role.get(r.role)
            history = r.history or []
            tool_count = sum(
                1 for m in history
                if m.get("role") == "user" and str(m.get("content", "")).startswith("[tool:")
            )
            server_tools_count = sum(
                1 for ev in (r.events or [])
                if isinstance(ev, dict)
                and bool(str(ev.get("tool", "") or "").strip())
                and ev.get("type") not in ("text", "thinking")
            )
            tool_count = max(tool_count, server_tools_count)
            all_failed = _all_tools_failed(r.events or [])
            # A subagent whose every tool errored did not do its task, whatever
            # its closing text claims. Trusting that text let "done, all fine"
            # reach the lead agent over a run where nothing was read.
            status = "failed" if (not r.success or all_failed) else "completed"
            if all_failed and r.success:
                summary = ("Every tool this subagent ran failed, so its report "
                           "could not be based on the workspace.\n"
                           + str(r.summary or "").strip())
            else:
                summary = r.summary
            summary_low = str(summary or "").lower()
            if any(
                marker in summary_low
                for marker in ("subagent failed", "unknown provider", "no coder model", "provider error")
            ):
                status = "failed"
            agent_entry: Dict[str, Any] = {
                "role": r.role,
                "goal": getattr(task, "goal", "") if task else "",
                "status": status,
                "summary": summary,
                "findings": list(r.findings or []),
                "notes": list(r.notes or []),
                "tool_count": tool_count,
                "error": "" if status == "completed" else summary,
                "history": history,
                "events": list(r.events or []),
                "thinking": str(getattr(r, "thinking", "") or ""),
                "elapsed": float(r.elapsed or 0.0),
                "stream": (
                    getattr(
                        (getattr(task, "context", {}) or {}).get("stream")
                        if isinstance(getattr(task, "context", None), dict) else None,
                        "to_list",
                        lambda: [],
                    )()
                ),
                "tools_all_failed": all_failed,
                "system_prompt": r.system_prompt,
                "tokens": int(r.tokens_in or 0) + int(r.tokens_out or 0),
            }
            t_ctx = getattr(task, "context", None) if task else None
            if isinstance(t_ctx, dict) and t_ctx.get("worktree_path"):
                agent_entry["worktree_path"] = str(t_ctx["worktree_path"])
                agent_entry["worktree_branch"] = str(t_ctx.get("worktree_branch") or "")
            agents.append(agent_entry)

        # Claude-style cleanup: a subagent worktree with no changes is removed
        # at once; one with work stays until the user reviews/merges it.
        for task in tasks:
            t_ctx = getattr(task, "context", None)
            if not isinstance(t_ctx, dict) or not t_ctx.get("worktree_path"):
                continue
            wt_path = str(t_ctx.get("worktree_path") or "")
            wt_name = str(t_ctx.get("worktree_name") or "")
            try:
                _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                st = subprocess.run(
                    ["git", "-C", wt_path, "status", "--porcelain"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=15,
                    creationflags=_flags,
                )
                clean = st.returncode == 0 and not (st.stdout or "").strip()
                if clean:
                    # A subagent may have committed instead of leaving a dirty
                    # tree. A commit must keep the branch for review.
                    base_rev = subprocess.run(
                        ["git", "-C", self.workdir, "rev-parse", "HEAD"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True, text=True, timeout=10,
                        creationflags=_flags,
                    ).stdout.strip()
                    wt_rev = subprocess.run(
                        ["git", "-C", wt_path, "rev-parse", "HEAD"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True, text=True, timeout=10,
                        creationflags=_flags,
                    ).stdout.strip()
                    clean = bool(base_rev and wt_rev and base_rev == wt_rev)
            except Exception:
                clean = False
            if clean:
                try:
                    from ..core.worktree import remove_worktree
                    remove_worktree(self.workdir, wt_name or wt_path, force=True, delete_branch=True)
                except Exception:
                    pass
                for entry in agents:
                    if entry.get("worktree_path") == wt_path:
                        entry.pop("worktree_path", None)
                        entry.pop("worktree_branch", None)

        total_tools = sum(a["tool_count"] for a in agents)
        total_notes = sum(len(a["notes"]) for a in agents)
        failed_n = sum(1 for a in agents if a["status"] == "failed")
        wt_entries = [
            {"role": a["role"], "path": a["worktree_path"], "branch": a.get("worktree_branch", "")}
            for a in agents if a.get("worktree_path")
        ]
        out: Dict[str, Any] = {
            "success": failed_n < len(agents),
            "subagents": agents,
            "count": len(agents),
            "tool_count": total_tools,
            "notes": [f"{a['role']}: {n}" for a in agents for n in a["notes"]],
            "is_local": bool(is_local),
        }
        if wt_entries:
            out["worktrees"] = wt_entries
            out["worktree_path"] = wt_entries[0]["path"]
            out["worktree_branch"] = wt_entries[0]["branch"]
        if failed_n:
            # Only set the key when it carries a message. format_tool_result_for_llm
            # treats the mere presence of "error" as a tool failure.
            out["error"] = f"{failed_n} of {len(agents)} subagent(s) failed."
        return out

    def strip_xml_tool_calls(self, text: str) -> str:
        if not text:
            return ""
        clean = _truncate_hallucinated_turns(text)
        # Protect inline code mentions like `<tool:write>` from being stripped as real calls.
        inline_spans: List[str] = []
        def _stash_inline(m: re.Match) -> str:
            token = f"\x00INL{len(inline_spans)}\x00"
            inline_spans.append(m.group(0))
            return token
        clean = re.sub(r'`[^`\n]*<tool:[^`\n]*`', _stash_inline, clean, flags=re.IGNORECASE)
        try:
            dec = json.JSONDecoder()
            scan_pos = 0
            json_ranges = []
            while scan_pos < len(clean):
                idx_obj = clean.find("{", scan_pos)
                idx_arr = clean.find("[", scan_pos)
                candidates = [p for p in (idx_obj, idx_arr) if p != -1]
                if not candidates:
                    break
                start_idx = min(candidates)
                try:
                    parsed, end_offset = dec.raw_decode(clean[start_idx:])
                    full_end = start_idx + end_offset
                    calls = parsed if isinstance(parsed, list) else [parsed]
                    is_tool_chunk = False
                    for call_obj in calls:
                        if isinstance(call_obj, dict) and any(k in call_obj for k in ("tool_name", "tool", "name", "tool_call_id", "function")):
                            is_tool_chunk = True
                            break
                    if is_tool_chunk:
                        m_start = start_idx
                        m_end = full_end
                        pre = clean[:start_idx].rstrip()
                        if pre.endswith("```json") or pre.endswith("```"):
                            fence = pre.rfind("```")
                            if fence != -1:
                                m_start = fence
                        post = clean[full_end:].lstrip()
                        if post.startswith("```"):
                            m_end = full_end + clean[full_end:].find("```") + 3
                        json_ranges.append((m_start, m_end))
                        scan_pos = m_end
                    else:
                        scan_pos = start_idx + 1
                except Exception:
                    scan_pos = start_idx + 1
            for r_start, r_end in reversed(sorted(json_ranges, key=lambda r: r[0])):
                clean = clean[:r_start] + clean[r_end:]
        except Exception:
            pass

        clean = re.sub(
            r'<\|tool_call>call:\w+\s*\{[\s\S]*?\}\s*<tool_call\|>',
            '',
            clean,
            flags=re.DOTALL | re.IGNORECASE,
        )
        clean = re.sub(
            r'<\|tool_call>call:\w+(?:\s+[^>]*?)?(?:\s*/>|>(.*?)</\|tool_call>)',
            '',
            clean,
            flags=re.DOTALL | re.IGNORECASE,
        )
        clean = re.sub(
            r'<tool:(\w+)(?:\s+[^>]*?)?\s*/?>.*?</(?:tool:)?(?:\1|tool)>',
            '',
            clean,
            flags=re.DOTALL | re.IGNORECASE,
        )
        clean = re.sub(r'<tool:\w+(?:\s+[^>]*?)?\s*/>', '', clean, flags=re.IGNORECASE)
        # A server-side subagent reports back as prose, not as an event: the
        # model writes `<subagent sessionID="..." state="completed">` into its
        # answer, and without this it was printed verbatim in the chat as if it
        # were something the user was meant to read. Same for the server's
        # `task` tool. The completion itself still closes the marker - that
        # travels as a `session.tool.success` event, not as this text.
        clean = re.sub(r'<subagent(?:\s+[^>]*?)?\s*/>', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'<subagent(?:\s+[^>]*?)?>.*?</subagent>', '', clean, flags=re.DOTALL | re.IGNORECASE)
        clean = re.sub(r'<task(?:\s+[^>]*?)?\s*/>', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'<task(?:\s+[^>]*?)?>.*?</task>', '', clean, flags=re.DOTALL | re.IGNORECASE)
        clean = re.sub(r'<tool_call(?:\s+[^>]*?)?(?:\s*/>|>.*?</tool_call>)', '', clean, flags=re.DOTALL | re.IGNORECASE)
        clean = re.sub(
            r'<tool_response(?:\s+[^>]*?)?>[\s\S]*?(?:</tool_response\s*>|</toolIO\s*>|</IO\s*>|</ANTI\s*>|$)',
            '',
            clean,
            flags=re.IGNORECASE,
        )
        clean = re.sub(r'<tool:\w+(?:\s+[^>]*=\s*[^>]*>|\s*>\s*\n)[\s\S]*$', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'<\|tool_call.*$', '', clean, flags=re.DOTALL | re.IGNORECASE)
        clean = re.sub(r'<tool_call.*$', '', clean, flags=re.DOTALL | re.IGNORECASE)
        clean = re.sub(r'<(?:tool:?\w*|\|tool_call\w*|tool_call\w*|tool_response\w*)[^>]*$', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'</?tool:\w+[^>]*>', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'</?\|?tool_call[^>]*>', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'<subagent[^>]*$', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'<task[^>]*$', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'</?subagent[^>]*>', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'</?task[^>]*>', '', clean, flags=re.IGNORECASE)
        clean = re.sub(r'</?(?:tool_response|ASSISTANT|USER|ANTI|IO|toolIO|antml)[^>]*>', '', clean, flags=re.IGNORECASE)
        for idx, orig in enumerate(inline_spans):
            clean = clean.replace(f"\x00INL{idx}\x00", orig)
        return clean.strip()

    def format_tool_result_for_llm(self, tool_name: str, res: Dict[str, Any]) -> str:
        try:
            return self._format_tool_result_impl(tool_name, res)
        except Exception as exc:
            import json
            name = tool_name.lower().strip()
            try:
                dumped = json.dumps(res, default=str, ensure_ascii=False)
            except Exception:
                dumped = str(res)
            dumped = cap_tool_text(dumped, name, self.workdir)
            return f'<tool_response name="{name}">\n{dumped}\n</tool_response>\n{TOOL_RESULT_HINT}'

    def _format_tool_result_impl(self, tool_name: str, res: Dict[str, Any]) -> str:
        name = tool_name.lower().strip()

        if res.get("non_fatal"):
            # A capability/API error the model cannot fix by retrying. Tell it
            # to move on instead of injecting an "error, retry" nudge later.
            err = str(res.get("error") or res.get("stderr") or "Tool unavailable")
            note = str(res.get("note") or "").strip()
            extra = f" {note}" if note else ""
            return (
                f'<tool_response name="{name}">SKIPPED: {err}{extra} '
                "Continue with the task using the available tools; do not retry this tool.</tool_response>"
            )

        # A subagent batch always goes through the full formatter below, even
        # when it failed: its per-agent block carries the reports, the notes and
        # the reason, and "ERROR: 1 of 1 subagent(s) failed." told the lead
        # agent nothing it could act on.
        if name == "subagent":
            pass
        elif name in _COMMAND_NAMES and not res.get("success", True) and (
            res.get("returncode") is not None or res.get("stdout")
        ):
            # Without the output the model only knew that something failed and
            # had to spend more calls to find out what.
            reason = res.get("error") or f"command exited with code {res.get('returncode')}"
            output = "\n".join(str(res[k]) for k in ("stdout", "stderr") if res.get(k)).strip()
            return (
                f'<tool_response name="{name}">ERROR: {reason}\n'
                f"Output:\n{head_tail(output, FAILED_OUTPUT_CHARS) or '(no output)'}</tool_response>"
            )
        elif not res.get("success", True) or "error" in res:
            err = res.get("error") or res.get("stderr") or "Execution failed"
            missing = res.get("missing")
            example = res.get("example")
            if missing and example:
                return f'<tool_response name="{name}">ERROR: missing {missing}. Use: {example}</tool_response>'
            elif missing:
                return f'<tool_response name="{name}">ERROR: missing {missing}</tool_response>'
            if name == "edit" and "target content not found" in str(err).lower():
                return f'<tool_response name="{name}">ERROR: <old> snippet not found. Call <tool:read path="{res.get("path", "")}" /> to check exact lines, then retry <tool:edit>.</tool_response>'
            if res.get("verification") == "FAILED":
                v_err = res.get("verification_error", "") or res.get("error", "")
                return f'<tool_response name="{name}">ERROR: syntax error: {v_err}. Fix this syntax error in your next tool call.</tool_response>'
            return f'<tool_response name="{name}">ERROR: {err}</tool_response>'

        lines = [f'<tool_response name="{name}">']
        if name == "read":
            lines.append(f"File: {res.get('path')}")
            lines.append(f"Total lines: {res.get('total_lines')}")
            start_s = str(res.get("line_range") or "1").split("-")[0]
            page, notice = page_file_content(
                str(res.get("content") or ""),
                int(start_s) if start_s.isdigit() else 1,
                int(res.get("total_lines") or 0),
            )
            if notice:
                lines.append(notice)
            lines.append(f"```\n{page}\n```")
        elif name in ("edit", "multi_edit", "write"):
            lines.append(f"Successfully modified: {res.get('path')}")
            if "lines" in res:
                lines.append(f"Total lines written: {res['lines']}")
            if res.get("verification") == "OK":
                lines.append("Self-check syntax verification: PASSED (0 errors).")
            if res.get("diagnostics"):
                lines.append(f"\n{res['diagnostics']}\nACTION REQUIRED: Review and fix the diagnostic issues above using <tool:edit> before concluding.")
            if res.get("test_status"):
                lines.append(f"\n{res['test_status']}")
        elif name in _COMMAND_NAMES:
            if res.get("background"):
                lines.append(
                    f"Command '{res.get('cmd', '')}' is running in the background "
                    f"(task_id: {res.get('task_id', '')}, pid: {res.get('pid', '')}).\n"
                    "Continue with any remaining independent steps now, or finish your turn if nothing else can run yet. "
                    "When the background command completes, its output will be delivered automatically."
                )
            else:
                lines.append(f"Return code: {res.get('returncode')}")

                if res.get("stdout"):
                    lines.append(f"Stdout:\n{res['stdout']}")
                if res.get("stderr"):
                    lines.append(f"Stderr:\n{res['stderr']}")
                if not res.get("stdout") and not res.get("stderr"):
                    lines.append("(no output)")
        elif name == "browser":
            if res.get("summary"):
                lines.append(f"Browser Agent Report ({res.get('steps_count', 0)} steps on {res.get('url', '')}):")
                lines.append(str(res["summary"]))
                if res.get("steps"):
                    lines.append("Steps performed: " + " -> ".join(str(s) for s in res["steps"][:12]))
            elif res.get("url"):
                lines.append(f"Browser URL: {res.get('url')} | Title: {res.get('title', '')}")
            if res.get("clicked"):
                c = res["clicked"]
                lines.append(f"Clicked: {c.get('label', '')} at ({c.get('x')}, {c.get('y')})")
            if res.get("typed"):
                lines.append(f"Typed: {res.get('typed')}")
            if res.get("elements"):
                lines.append("Interactive elements:")
                for el in res["elements"][:25]:
                    lines.append(f"  [{el.get('index')}] <{el.get('tag')}{el.get('id', '')}> {el.get('text', '')}")
            errs = res.get("console_errors") or res.get("logs") or []
            if errs:
                lines.append("Browser console:")
                for e in errs[:12]:
                    lines.append(f"  [{e.get('level', 'log')}] {e.get('text', '')}")
            if res.get("path"):
                lines.append(f"Screenshot saved: {res.get('path')}")
        elif name == "web":
            results = res.get("results", [])
            if results:
                lines.append(f"Web search top results for: \"{res.get('query', '')}\"")
                for i, r in enumerate(results[:5], 1):
                    title = r.get("title", "")
                    url = r.get("url", "")
                    snippet = r.get("snippet", "").strip()
                    if len(snippet) > 180:
                        snippet = snippet[:177] + "..."
                    lines.append(f"{i}. {title}\n   URL: {url}\n   Snippet: {snippet}")
            elif res.get("content"):
                text = str(res["content"]).strip()
                if len(text) > 1200:
                    text = text[:1150] + "\n... [Remaining web content truncated to conserve context tokens]"
                lines.append(text)
        elif name in ("bugs", "tool_bugs"):
            scanned = res.get("scanned_files", 0)
            errors = res.get("errors", {})
            if not errors:
                lines.append(f"Project syntax check passed! {scanned} files scanned with 0 syntax errors.")
            else:
                lines.append(f"Found syntax errors in {len(errors)} file(s) (out of {scanned} scanned):")
                for fpath, errs in errors.items():
                    lines.append(f"  File {fpath}:")
                    for e in errs:
                        lines.append(f"    - {e}")
        elif name in ("code_search", "codesearch", "search"):
            if "symbols" in res:
                lines.append(f"Found {res.get('count', 0)} symbol(s):")
                for s in res.get("symbols", []):
                    lines.append(f"- {s.get('filepath')}:{s.get('start_line')} [{s.get('symbol_type')}] {s.get('signature')}")
            if res.get("references"):
                lines.append(f"Found {len(res['references'])} reference(s):")
                for ref in res["references"][:15]:
                    lines.append(f"- {ref.get('filepath')}:{ref.get('line')}: {ref.get('text')}")
            elif "results" in res and "symbols" not in res:
                lines.append(f"Found {len(res['results'])} text match(es):")
                for m in res["results"][:15]:
                    lines.append(f"- {m.get('file')}:{m.get('line')}: {m.get('content')}")
        elif name == "git_status":
            if res.get("success"):
                lines.append(res.get("status") or "(clean working tree)")
            else:
                lines.append(f"git_status failed: {res.get('error', 'unknown')}")
        elif name == "git_diff":
            if res.get("success"):
                diff_txt = res.get("diff", "")
                lines.append(diff_txt if diff_txt.strip() else "(no diff)")
            else:
                lines.append(f"git_diff failed: {res.get('error', 'unknown')}")
        elif name in ("screenshot", "shots"):
            captures = res.get("captures") or []
            has_vis = bool(self.vision_capable and self.vision_capable())
            if res.get("summary"):
                lines.append(f"Summary: {res['summary']}")
            if len(captures) > 1 or (name == "shots" and captures):
                lines.append(f"Captured {len(captures)} screenshots for {res.get('target', 'target')}:")
                for cap in captures:
                    c_lbl = cap.get("label") or cap.get("target") or "capture"
                    c_dims = f"{cap.get('width', 0)}x{cap.get('height', 0)}" if cap.get("width") and cap.get("height") else ""
                    c_meta = ", ".join(p for p in (cap.get("device"), c_dims, f"{cap.get('size_bytes', 0)} bytes") if p)
                    lines.append(f"- {c_lbl}: {cap.get('path')} ({c_meta})")
                if has_vis:
                    lines.append("To analyze any screenshot visually, call <tool:vision ... /> with its image_path.")
                else:
                    lines.append("Saved for the user to view in Web Screenshot Viewer.")
            elif res.get("path"):
                lines.append(f"Screenshot saved: {res['path']} ({res.get('size_bytes', 0)} bytes)")
                if has_vis:
                    lines.append("To analyze it, call <tool:vision ... /> with this image_path.")
                else:
                    lines.append("Saved for the user to view in Web Screenshot Viewer.")
            else:
                lines.append(f"Screenshot failed: {res.get('error', 'unknown')}")
        elif name == "vision":
            if res.get("path"):
                lines.append(f"Image queued: {res['path']}")
                if res.get("question"):
                    lines.append(f"Question: {res['question']}")
            else:
                lines.append(f"Vision failed: {res.get('error', 'unknown')}")
        elif name == "subagent":
            if res.get("background"):
                roles_str = ", ".join(res.get("roles") or ["Subagent"])
                lines.append(
                    f"Subagent(s) [{roles_str}] are now running in the background (task_id: {res.get('task_id', '')}).\n"
                    "Inform the user that the subagent is working in the background and continue with other work or finish your turn. "
                    "As soon as the background subagent finishes, its report will be automatically delivered to you so you can present the findings to the user."
                )
            else:
                # The subagent's final report comes back as the tool result - that is
                # the data channel, the same shape OpenCode's task tool uses. What
                # stays out is the transcript and the raw tool output, which is what
                # actually keeps the lead agent's context small: a subagent that
                # read forty files hands over its conclusions, not the files.
                agents = res.get("subagents", [])
                if not agents:
                    lines.append("No subagent produced a result.")
                else:
                    names = [str(a.get("role", "Subagent")) for a in agents]
                    failed = [str(a.get("role", "Subagent")) for a in agents
                              if str(a.get("status", "")) == "failed"]
                    lines.append(f"{len(agents)} subagent(s) finished: {', '.join(names)}.")
                    if failed:
                        lines.append(f"Failed: {', '.join(failed)}.")
                    notes = res.get("notes") or []
                    if notes:
                        lines.append("Notes they left for you:")
                        for nt in notes:
                            lines.append(f"  - {nt}")
                    for a in agents:
                        summary = str(a.get("summary", "") or "").strip()
                        if not summary:
                            continue
                        role = str(a.get("role", "Subagent"))
                        if len(summary) > 1800:
                            summary = summary[:1800] + "\n... [report truncated]"
                        lines.append(f"\nReport from {role}:")
                        lines.append(summary)
                    if not any(str(a.get("summary", "") or "").strip() for a in agents):
                        lines.append("None of them wrote a report. Their work is not in your context: "
                                     "do not assume what they found, check the files yourself.")
                    lines.append("Present the subagent findings clearly to the user in your own words now. "
                                 "Do NOT spawn the same subagent again and do NOT call any more tools unless a file edit is needed.")
        elif name == "mcp":
            if res.get("error"):
                lines.append(f"Error: {res.get('error')}")
            servers = res.get("servers", [])
            if servers:
                lines.append("Available MCP servers:")
                for s in servers:
                    if isinstance(s, dict):
                        status = s.get("status", "unknown")
                        count = s.get("tool_count", 0)
                        usable = s.get("usable", False)
                        perms = s.get("tools_by_permission") or {}
                        perm_str = f" [read: {perms.get('read', 0)}, write: {perms.get('write', 0)}, destructive: {perms.get('destructive', 0)}]" if perms else ""
                        lines.append(f"- Server '{s.get('name')}': status={status}, usable={usable}, {count} tools{perm_str}")
                    else:
                        lines.append(f"- {s}")
            if res.get("schema_text"):
                # The whole point: schemas live in the transcript, so the
                # prompt prefix stays identical between turns.
                lines.append(str(res["schema_text"]))
            if res.get("note"):
                lines.append(str(res["note"]))
        elif name.startswith(TOOL_NAME_PREFIX):
            if res.get("text"):
                lines.append(res["text"])
            if res.get("structured") is not None:
                lines.append(json.dumps(res["structured"], ensure_ascii=False, indent=2))
            if res.get("images"):
                lines.append(f"({len(res['images'])} image(s) attached to this request.)")
            if not res.get("text") and res.get("structured") is None and not res.get("images"):
                lines.append(f"{res.get('tool')} returned no content.")
        else:
            clean_res = {k: v for k, v in res.items() if k not in ("diff_entries",)}
            lines.append(json.dumps(clean_res, indent=2, ensure_ascii=False))

        body = "\n".join(str(l) for l in lines[1:])
        if name != "read":
            body = cap_tool_text(body, name, self.workdir)
        return f"{lines[0]}\n{body}\n</tool_response>\n{TOOL_RESULT_HINT}"


# The checklist rule is the same in both writing modes, so it is written once.
# It is what turns a plan into work: without it a plan made in PLAN mode sits in
# the context and the agent starts the next task from scratch.
_CHECKLIST_RULE = (
    "- If a checklist exists (from PLAN mode), it is your work order: execute it step "
    "by step, mark each finished step with <tool:todo action=\"done\" index=\"N\" /> (the first step is 0), "
    "and do not end the turn while steps remain.\n"
)

# The tool list used to be the same in every mode, which told a model in PLAN
# mode that Write File was available. It called it, the app refused, and the turn
# ended in an apology instead of a plan - the symptom was a model that described
# the app it wanted to build instead of planning it. The list now matches what
# `execute_tool` actually allows, and names what is blocked.
_SIDE_TOOLS_BLOCK = (
    "AVAILABLE READ-ONLY TOOLS (use these when you need to inspect files or search):\n"
    "1. Read File: <tool:read path=\"relative/path.ext\" lines=\"1-100\" />\n"
    "2. List Directory: <tool:ls path=\".\" />\n"
    "3. Find Files: <tool:glob pattern=\"*.*\" dir=\".\" />\n"
    "4. Text Search: <tool:search query=\"search_term\" path=\".\" />\n"
    "5. Symbol Search (AST/FTS5): <tool:code_search query=\"symbol_or_function\" />\n"
    "6. Git Status / Diff (read-only): <tool:git_status /> and <tool:git_diff path=\"optional_file\" staged=\"false\" />\n"
    "7. Web Search: <tool:web query=\"docs or query or https://url\" />\n"
)

_SIDE_DIRECTIVES_BLOCK = (
    "\nSIDE CHAT DIRECTIVES:\n"
    "- You are the read-only Side Chat assistant running alongside the main chat.\n"
    "- MAIN CHAT AWARENESS: Whenever a \"MAIN CHAT CONTEXT\" block appears below, you DO have read-only access to the main chat's recent messages, modified files, and any live in-progress assistant response. Use it directly when the user asks about \"the main chat\", \"on the left\", or \"what the agent is doing\" — never claim you cannot see the main chat.\n"
    "- Answer questions directly, explain code, analyze bugs, and draft plans when asked.\n"
    "- INTERLEAVED EXPLANATIONS & ACTIONS: say briefly in one sentence what you are checking before each tool call so the user can follow your steps.\n"
    "- Use read-only tools (<tool:read>, <tool:ls>, <tool:glob>, <tool:search>, <tool:code_search>, <tool:git_status>, <tool:git_diff>, <tool:web>) whenever you need real project facts.\n"
    "- NEVER edit, write, or delete files, and NEVER run shell commands.\n"
    "- Keep responses clear, concise, and helpful.\n"
)

_PLAN_TOOLS_BLOCK = (
    "AVAILABLE TOOLS IN THIS MODE (use these):\n"
    "1. Read File: <tool:read path=\"relative/path.ext\" lines=\"1-100\" />\n"
    "2. List Directory: <tool:ls path=\".\" />\n"
    "3. Find Files: <tool:glob pattern=\"*.*\" dir=\".\" />\n"
    "4. Text Search: <tool:search query=\"search_term\" path=\".\" />\n"
    "5. Symbol Search (AST/FTS5): <tool:code_search query=\"symbol_or_function\" />\n"
    "6. Git Status / Diff (read-only): <tool:git_status /> and <tool:git_diff path=\"optional_file\" staged=\"false\" />\n"
    "7. Web Search: <tool:web query=\"docs or query or https://url\" />\n"
    "8. Plan/Todo Tracker: <tool:todo action=\"set\" todos=\"step one|step two|step three\" /> - "
    "that is how you record the plan. 'set' replaces the checklist, 'add' appends one "
    "step, 'done' marks a finished step.\n"
    "\n"
    "NOT AVAILABLE IN PLAN MODE: Write File, Edit File and Run Command. Calling them does "
    "not work - the app answers with an error and the step is wasted. Never call "
    "<tool:write>, <tool:edit> or <tool:command> in this mode.\n"
)

# Every response re-sends the whole conversation, so two reads in one response
# cost half as much as two reads in two responses.
_BATCHING_RULES = (
    "- BATCH INDEPENDENT CALLS: when you need several files, listings or searches, request all of them in ONE response. Wait for a result only when the next call depends on it.\n"
    "- READ ONLY WHAT YOU NEED: find the place with search first, then read that range with `lines`. Do not re-read content you already have.\n"
    "- COMMENT AS YOU GO: before each new group of tool calls write one short sentence to the user, in their language, saying what you just found or what you will do next, then make the calls in the same response. Comment on the group, not on every single call.\n"
)

_PLAN_DIRECTIVES_BLOCK = (
    "\nEXECUTION DIRECTIVES:\n"
    "- CRITICAL (ANTI-STALLING): You are an autonomous agent, NOT a chatbot. Never output only a statement of intent without immediately invoking the required tool in the same response.\n"
    + _BATCHING_RULES +
    "- Summarize what you found and present the plan. Never output literal bracket placeholders.\n"
    "- ONE CHECKLIST CALL: record the plan with a single <tool:todo action=\"set\" ... /> "
    "call, after the investigation and before your summary.\n"
    "- STOP AFTER THE PLAN: no tool call after the checklist, and no second checklist.\n"
)


def _full_tools_block(vision: bool, allow_ask: bool = False) -> str:
    """The complete text-tag tool list, for the modes where nothing is blocked."""
    return (
        "AVAILABLE TOOLS:\n"
        "- Write File: <tool:write path=\"relative/path.ext\">file content here</tool:write>\n"
        "- Read File: <tool:read path=\"relative/path.ext\" lines=\"1-100\" />\n"
        "- Edit File: <tool:edit path=\"file.ext\" old=\"exact old snippet\">new replacement snippet</tool:edit> (or <tool:multi_edit path=\"file.ext\">[{\"old\":\"...\",\"new\":\"...\"}]</tool:multi_edit> for multiple edits)\n"
        "- List Directory: <tool:ls path=\".\" />\n"
        "- Find Files: <tool:glob pattern=\"*.*\" dir=\".\" />\n"
        "- Text Search: <tool:search query=\"search_term\" path=\".\" />\n"
        "- Symbol Search (AST/FTS5): <tool:code_search query=\"symbol_or_function\" />\n"
        "- Run Command: <tool:command cmd=\"shell command\" /> (background=\"true\" runs it without blocking)\n"
        "- Web Search: <tool:web query=\"docs or query or https://url\" />\n"
        "- Syntax Bug Check: <tool:bugs />\n"
        "- Plan/Todo Tracker: <tool:todo action=\"add\" note=\"step description\" /> - "
        "'set' replaces the checklist, 'add' appends one step, 'done' marks a finished step.\n"
        f"{_MCP_TOOL_LINE}"
        "- Spawn Subagent: <tool:subagent name=\"Role\" system=\"instructions for the subagent\">the task it must do</tool:subagent> (background=\"true\" runs it in background)\n"
        "- Persistent Memory: <tool:memory action=\"add|list|remove|clear\" scope=\"project|global\" content=\"concise fact\" /> (saves cross-session facts/preferences)\n"
        "- Git Status / Diff (read-only): <tool:git_status /> and <tool:git_diff path=\"optional_file\" staged=\"false\" />\n"
        "- Screenshot (1 image): <tool:screenshot target=\"https://...\" /> (URL, local HTML, or OS window like 'VS Code'/'screen')\n"
        "- Shots (subagent that captures several views): <tool:shots url=\"https://...\" task=\"which pages/views/states to visit and capture\" />\n"
        + (_ASK_TOOL_LINE if allow_ask else "")
        + (
            "- Vision: <tool:vision image_path=\"path.png\" question=\"what to check\" /> (attaches the image to your next request)\n"
            if vision else ""
        )
    )


_MCP_TOOL_LINE = (
    "- MCP Servers: <tool:mcp /> lists the configured servers. "
    "<tool:mcp open server=\"NAME\" /> returns that server's tools, their arguments "
    "and exact call names. Call those as "
    "<tool:mcp__NAME__TOOL>{\"arg\": \"value\"}</tool:mcp__NAME__TOOL> with a JSON "
    "object between the tags. Open a server first; never guess a name.\n"
)
_ASK_TOOL_LINE = (
    "- Ask User: <tool:ask question=\"Question to user\" options=\"Option 1|Option 2\" /> "
    "(only for a decision you cannot make yourself)\n"
)


def _native_tools_block(allow_ask: bool = False) -> str:
    """Tool section for providers that already receive the JSON schemas.

    Repeating the schemas here as text doubled their cost in every request.
    Only the tools that have no schema are described.
    """
    return (
        "TOOLS: call the provided functions directly. These extra tools have no function "
        "schema; write the tag as plain text in your reply:\n"
        f"{_MCP_TOOL_LINE}"
        + (_ASK_TOOL_LINE if allow_ask else "")
    )


_TAG_WITH_ATTRS_RE = re.compile(r"<tool:(\w+)((?:\s+[\w:-]+=\"[^\"]*\")*)\s*/?>")


def _native_wording(text: str) -> str:
    """Rewrite `<tool:name a="b" />` in our own instructions as `name(a="b")`."""
    def repl(m: "re.Match[str]") -> str:
        attrs = re.findall(r"[\w:-]+=\"[^\"]*\"", m.group(2))
        return f"{m.group(1)}({', '.join(attrs)})" if attrs else m.group(1)

    return _TAG_WITH_ATTRS_RE.sub(repl, text)


def _canonical_disabled_tools() -> set:
    try:
        from ..core.settings import get_settings
        return {
            str(t).strip().lower()
            for t in (get_settings().config.get("disabled_tools") or [])
            if str(t).strip()
        }
    except Exception:
        return set()


def _drop_disabled_tools(block: str) -> str:
    """Remove the lines of tools the user switched off in /tools."""
    from .tool_specs import is_tool_disabled

    disabled = _canonical_disabled_tools()
    if not disabled:
        return block
    kept = []
    for line in block.splitlines(keepends=True):
        m = re.search(r"<tool:(\w+)", line)
        if line.startswith("- ") and m and is_tool_disabled(m.group(1), disabled):
            continue
        kept.append(line)
    return "".join(kept)


_FULL_DIRECTIVES_BLOCK = (
    "\nEXECUTION DIRECTIVES:\n"
    "- CRITICAL (ANTI-STALLING): You are an autonomous execution engine, NOT a conversational chatbot. Never announce what you plan to do without making the corresponding tool call in the same response.\n"
    + _BATCHING_RULES +
    "- Finish with a short summary of the outcome. Never output literal bracket placeholders.\n"
    "- SUBAGENTS: when the user asks for a subagent (e.g. 'wywołaj subagenta') or a review/analysis is worth delegating, call `subagent` right away. `name` is the short role shown in the UI, `system` its instructions (what it must and must not do), and the task is the only text the user sees. Several at once: make several calls. A subagent has its own context, cannot ask the user anything and cannot spawn subagents. Its final report comes back to you: present the findings in your own words.\n"
    "- BACKGROUND: use background=\"true\" for a command or subagent only when the user explicitly asks for it.\n"
    "- SCREENSHOTS: `screenshot` for 1 capture, `shots` for several views (both open URLs and local HTML; never use `browser` for screenshots).\n"
    "- Be fast, direct, and proactive, and verify your work with <tool:bugs /> or a command before you finish.\n"
)


def _estimate_rule_tokens(text: str) -> int:
    """Approximate token count (~4 chars/token) for rule budgeting."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return 0
    return max(1, len(cleaned) // 4)


def load_project_instructions(workdir: str = ".", active_paths: Optional[List[str]] = None) -> str:
    """Read project rules (AGENTS.md/CLAUDE.md), cross-session memory, and enabled plugin rules."""
    import os
    sections: List[str] = []

    if workdir and os.path.isdir(workdir):
        candidates = ["AGENTS.md", "agents.md", ".agents.md", "CLAUDE.md", ".cursorrules"]
        for fname in candidates:
            fpath = os.path.join(workdir, fname)
            if os.path.isfile(fpath):
                try:
                    with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read().strip()
                    if content:
                        sections.append(f"\n\n### PROJECT-SPECIFIC RULES & INSTRUCTIONS (`{fname}`):\n{content}\n")
                        break
                except Exception:
                    pass
    try:
        from ..core.memory import format_memory_hint

        mem_hint = format_memory_hint(workdir or ".")
        if mem_hint:
            sections.append(f"\n\n### PERSISTENT MEMORY:\n{mem_hint}\n")
    except Exception:
        pass
    try:
        from ..core.plugins import get_enabled_plugin_rules

        plug_block = get_enabled_plugin_rules(workdir or ".")
        if plug_block:
            sections.append(f"\n\n### ENABLED PLUGIN RULES:\n{plug_block}\n")
    except Exception:
        pass
    try:
        from ..core.rules import format_conditional_rules_prompt

        cond_block = format_conditional_rules_prompt(workdir or ".", active_paths=active_paths)
        if cond_block:
            sections.append(cond_block)
    except Exception:
        pass
    return "".join(sections)


def inspect_project_rules(workdir: str = ".") -> Dict[str, Any]:
    """Return metadata, content, and token count for the project's AGENTS.md."""
    abs_work = os.path.abspath(workdir or ".")
    agents_path = os.path.join(abs_work, "AGENTS.md")
    exists = os.path.isfile(agents_path)
    content = ""
    if exists:
        try:
            with open(agents_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception:
            content = ""
    return {
        "workdir": abs_work,
        "path": agents_path,
        "exists": exists,
        "content": content,
        "chars": len(content),
        "tokens": _estimate_rule_tokens(content),
    }


_REPO_MAPS: Dict[Tuple[str, str], str] = {}


def _session_repo_map(abs_work: str, session_key: str) -> str:
    from ..indexer.repo_map import build_repo_map

    if not session_key:
        return build_repo_map(abs_work, max_tokens=700, max_files=80) or ""
    key = (session_key, abs_work)
    if key not in _REPO_MAPS:
        while len(_REPO_MAPS) >= 32:
            _REPO_MAPS.pop(next(iter(_REPO_MAPS)), None)
        _REPO_MAPS[key] = build_repo_map(abs_work, max_tokens=700, max_files=80) or ""
    return _REPO_MAPS[key]


def refresh_session_repo_map(session_key: str) -> None:
    """Rebuild the map on the next request, e.g. after the history was summarized."""
    for key in [k for k in _REPO_MAPS if k[0] == session_key]:
        _REPO_MAPS.pop(key, None)


_WINDOWS_SHELL_RULE = (
    "\n- SHELL: the command tool runs each command in Windows cmd.exe, not bash or PowerShell. "
    "Chain with `&&` or `&` (`;` does not separate commands), there are no heredocs (`<<EOF`), "
    "and environment variables are `%NAME%`. To run a multi-line script, write it to a file "
    "with the write tool and execute that file."
)


def get_agent_system_prompt(
    workdir: str = ".",
    mode: str = "auto",
    vision: bool = False,
    active_paths: Optional[List[str]] = None,
    native_tools: bool = False,
    session_key: str = "",
) -> str:
    """Build the agent instructions.

    native_tools: the request also carries JSON schemas, so the text-tag tool
        list is left out.
    session_key: keep one repository map for this session. The map is part of
        the cached prompt prefix; rebuilding it after every edit cost time and
        invalidated the provider's cache for the whole conversation.
    """
    import os
    abs_work = os.path.abspath(workdir)
    mode_clean = (mode or "auto").strip().lower()

    if mode_clean == "side":
        mode_section = (
            "CURRENT MODE: READ-ONLY SIDE CHAT\n"
            "- You are a fast, read-only Side Chat assistant sharing workspace awareness with the main chat.\n"
            "- Inspect the workspace with read-only tools when needed, answer questions directly, or draft plans without modifying any files."
        )
        tools_block = _SIDE_TOOLS_BLOCK
        directives_block = _SIDE_DIRECTIVES_BLOCK
    elif mode_clean == "plan":
        mode_section = (
            "CURRENT EXECUTION MODE: PLAN\n"
            "- You are the agent in PLAN mode. This turn produces a plan, not code.\n"
            "- Work in this order and do not skip a stage: 1) investigate the workspace with "
            "the read-only tools, 2) decide the plan, 3) record the plan, 4) report the plan.\n"
            "- Record the plan as your checklist, in exactly one call: "
            "<tool:todo action=\"set\" todos=\"step one|step two|step three\" />. "
            "4-8 steps, and every step names the file it touches.\n"
            "- Then report the plan: Goal / Files to create / Files to change / Steps / How "
            "to verify, at most 15 lines.\n"
            "- Do NOT paste code, do NOT describe the finished app in prose, and do NOT write "
            "out a file-by-file blueprint of the app you would build. A plan is a list of "
            "steps, nothing else.\n"
            "- Do NOT create dummy, placeholder, or arbitrary files (such as index.html, "
            "index.py, index.js) - you cannot create files in this mode.\n"
            "- Stop after the plan. No other tool call in this turn.\n"
            "- That checklist is your work order: later, in code mode, you execute it step "
            "by step. So every step must be executable as written - \"create "
            "notes/app.py with the note list\", not \"implement the feature\"."
        )
        tools_block = _PLAN_TOOLS_BLOCK
        directives_block = _PLAN_DIRECTIVES_BLOCK
    elif mode_clean == "code":
        mode_section = (
            "CURRENT EXECUTION MODE: CODE\n"
            "- In CODE mode, you are an expert implementation engineer. Your goal is to write clean, complete production code, perform edits, run tests, and fix bugs based on the user's instructions and previous plans.\n"
            "- DO NOT create arbitrary, unrequested dummy or placeholder files (such as index.html, index.py, index.js) unless the user explicitly requested that specific file or technology stack.\n"
            "- Focus directly on implementing the exact project files required for the task.\n"
            + _CHECKLIST_RULE
        )
        tools_block = _full_tools_block(vision, allow_ask=True)
        directives_block = _FULL_DIRECTIVES_BLOCK
    else:
        mode_section = (
            "CURRENT EXECUTION MODE: AUTO\n"
            "- In AUTO mode, you autonomously inspect, plan, write code, run tests, and verify results end-to-end.\n"
            "- NEVER ask the user for confirmation or a choice and do not call the ask tool. Pick the most sensible option, state the assumption briefly, and continue.\n"
            "- DO NOT invent arbitrary dummy files (e.g. index.html) unless required by the task or user.\n"
            + _CHECKLIST_RULE
        )
        tools_block = _full_tools_block(vision)
        directives_block = _FULL_DIRECTIVES_BLOCK

    if native_tools:
        if mode_clean == "side":
            tools_block = "TOOLS: call the provided read-only functions directly.\n"
        elif mode_clean == "plan":
            tools_block = (
                "TOOLS: call the provided read-only functions directly. Writing, editing and "
                "running commands are not available in this mode; never call them.\n"
            )
        else:
            tools_block = _native_tools_block(allow_ask=mode_clean == "code")
        mode_section = _native_wording(mode_section)
        directives_block = _native_wording(directives_block)
    tools_block = _drop_disabled_tools(tools_block)
    if os.name == "nt" and mode_clean not in ("side", "plan"):
        mode_section += _WINDOWS_SHELL_RULE

    project_rules = load_project_instructions(workdir, active_paths=active_paths)
    if mode_clean == "plan" and not native_tools:
        # The plan tool list is read-only; the browser is read-only too and is
        # the only way to inspect a running web app without editing anything.
        try:
            from ..core.settings import get_settings
            if mode_clean != "side" and bool((get_settings().config.get("browser") or {}).get("enabled", False)):
                tools_block += (
                    "\n- Browser (read-only): <tool:browser url=\"https://... or src/index.html\" "
                    "task=\"what to open and inspect\" />\n"
                )
        except Exception:
            pass
    repo_map_section = ""
    try:
        rmap = _session_repo_map(abs_work, session_key)
        if rmap:
            repo_map_section = f"\n\n### REPOSITORY AST MAP (STATIC OVERVIEW)\n```text\n{rmap}\n```"
    except Exception:
        repo_map_section = ""
    browser_section = ""
    try:
        from ..core.settings import get_settings
        if mode_clean != "side" and bool((get_settings().config.get("browser") or {}).get("enabled", False)):
            browser_section = (
                "\n\n### AUTONOMOUS BROWSER SUBAGENT (ENABLED — SEPARATE CONTEXT)\n"
                "- Whenever the user asks you to open, preview, test, click through, or visually inspect a web page/app (for screenshots use `screenshot` or `shots`, NOT `browser`), make ONE SINGLE call:\n"
                "  `<tool:browser url=\"src/index.html\" task=\"Detailed goal of everything to click, test, and inspect\" />`\n"
                "- **Static frontend apps (index.html / src/index.html with NO backend/server):** NEVER say you cannot run the app because there is no server code! "
                "Just pass the local file path directly (e.g. `url=\"src/index.html\"` or `url=\"index.html\"`) — `browser` automatically starts a built-in local HTTP server on a random free port (or on `port=\"1010\"` / `url=\"http://127.0.0.1:1010\"` if the user requested a specific port).\n"
                "- **Mobile view:** ONLY pass `device=\"mobile\"` (390×844 smartphone with touch) when the user asks for mobile/phone view; omit `device` completely for normal PC/desktop view.\n"
                "- This launches an isolated Browser Subagent with its own context and unlimited steps (it stops via `browser_stop` when done). "
                "All live thinking appears next to the virtual cursor, keeping the main chat completely clean.\n"
                "- Do NOT narrate individual clicks in the main chat — invoke `<tool:browser ... />` ONCE and present the final report.\n"
            )
            if native_tools:
                browser_section = (
                    "\n\nBROWSER: to open, preview, test or click through a page or app, make ONE `browser` call "
                    "with the full task, then present its report. A local HTML file needs no server: pass its path as `url`.\n"
                )
    except Exception:
        browser_section = ""

    return (
        f"\n\n### AUTONOMOUS CODE AGENT ({mode_clean.upper()} MODE) IN WORKSPACE: `{abs_work}`\n"
        f"{mode_section}\n\n"
        f"{tools_block}"
        f"{browser_section}"
        f"{directives_block}"
        f"{project_rules}"
        f"{repo_map_section}"
    )
