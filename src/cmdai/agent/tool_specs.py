"""Centralized Tool Specifications and JSON Schemas for CMDAI.

Single source of truth for tool calling:
- Generates JSON Schema tool definitions for native tool-calling APIs (OpenAI, Anthropic, Gemini, OpenRouter)
- Generates XML prompts for local/GGUF models
- Provides unified parsing and conversion between native tool calls and XML representations.
"""

import json
import re
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape as _xml_escape


TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "read",
        "description": "Read contents of a file in the workspace, with optional line range.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path to the file"},
                "lines": {"type": "string", "description": "Optional line range, e.g. '1-100'"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write",
        "description": "Write a whole file: a new one, or one you are replacing completely. Missing folders are created.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path to the file to create or overwrite"},
                "content": {"type": "string", "description": "Complete file content to write"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit",
        "description": "Change part of an existing file by replacing an exact piece of its text.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path to the file to modify"},
                "old": {"type": "string", "description": "Exact existing text block to be replaced"},
                "new": {"type": "string", "description": "New replacement text block"},
            },
            "required": ["path", "old", "new"],
        },
    },
    {
        "name": "multi_edit",
        "description": "Make several replacements in one file at once; if one does not match, none is made.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path to the file to modify"},
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "old": {"type": "string"},
                            "new": {"type": "string"},
                        },
                        "required": ["old", "new"],
                    },
                    "description": "Ordered list of {old, new} replacements",
                },
            },
            "required": ["path", "edits"],
        },
    },
    {
        "name": "ls",
        "description": "List directory contents including files and subdirectories.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path (defaults to '.')"},
            },
        },
    },
    {
        "name": "glob",
        "description": "Find files matching a glob pattern.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "File search pattern (e.g. '*.py')"},
                "dir": {"type": "string", "description": "Directory to search within (defaults to '.')"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "search",
        "description": "Search for a text pattern or regular expression across workspace files.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query text or regex"},
                "path": {"type": "string", "description": "Directory or file to search within (defaults to '.')"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "code_search",
        "description": "Find where a function, class or other symbol is defined, using the code index.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Symbol, function, or class name to find"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "command",
        "description": "Run a Bash command or script in the workspace. Throwaway scripts can go inline with a heredoc.",
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "Bash command or multi-line script to execute"},
                "background": {"type": "boolean", "description": "Run without blocking; only when the user asks for it"},
            },
            "required": ["cmd"],
        },
    },
    {
        "name": "web",
        "description": "Search the web or retrieve documentation from a URL.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query or URL"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "bugs",
        "description": "Check the whole project for syntax and linter errors.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "todo",
        "description": "Keep the task checklist the user sees: 'set' replaces it, 'add' appends a step, 'done' marks one finished.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "done", "set"], "description": "Action type"},
                "note": {"type": "string", "description": "Checklist step description"},
                "index": {"type": "integer", "description": "Step number for 'done', counted from 0"},
                "todos": {"type": "string", "description": "Pipe-separated steps for 'set' action, e.g. 'step1|step2'"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "subagent",
        "description": (
            "Delegate a task to a subagent with its own context. Pass 'name' and 'task', "
            "or 'subagents' to launch several at once. It cannot ask the user or start subagents, "
            "and only you see its report."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Short role, e.g. 'Tester'"},
                "system": {"type": "string", "description": "Instructions for the subagent"},
                "task": {"type": "string", "description": "The task"},
                "background": {"type": "boolean", "description": "Run in the background"},
                "worktree": {"type": "boolean", "description": "Run in an isolated git worktree"},
                "team": {"type": "string", "description": "Team name; subagents of one team can message each other"},
                "subagents": {
                    "type": "array",
                    "description": "Several subagents to run in parallel",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "system": {"type": "string"},
                            "task": {"type": "string"},
                            "background": {"type": "boolean"},
                            "worktree": {"type": "boolean"},
                            "team": {"type": "string"},
                        },
                        "required": ["name", "task"],
                    },
                },
            },
        },
    },
    {
        "name": "memory",
        "description": "Facts about this project kept between sessions (.cmdaicode/memory.md): add, list, remove or clear them.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["add", "list", "remove", "clear"],
                    "description": "Memory operation to perform.",
                },
                "content": {"type": "string", "description": "Fact or preference to remember (for 'add')."},
                "scope": {
                    "type": "string",
                    "enum": ["project"],
                    "description": "Memory scope: 'project' (.cmdaicode/memory.md).",
                },
                "index": {"type": "integer", "description": "1-based entry index to remove."},
                "query": {"type": "string", "description": "Substring match to remove."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "screenshot",
        "description": (
            "Take one screenshot of a URL, a local HTML file, a page section or an OS window. Use 'shots' for several views; neither needs 'browser'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "URL, local HTML path, OS window title, 'screen', 'list_windows', 'browser' or 'auto'",
                },
                "selector": {
                    "type": "string",
                    "description": "CSS selector or section name to crop to",
                },
                "click": {
                    "type": "string",
                    "description": "CSS selector or button label to click first",
                },
                "device": {
                    "type": "string",
                    "enum": ["desktop", "mobile", "tablet"],
                    "description": "Viewport",
                },
                "full_page": {
                    "type": "boolean",
                    "description": "Capture the whole scrollable page",
                },
            },
        },
    },
    {
        "name": "shots",
        "description": (
            "Launch a subagent that opens a URL or local HTML file, clicks through it and saves several screenshots."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "URL or local HTML path",
                },
                "task": {
                    "type": "string",
                    "description": "Which pages, tabs, sections and views to capture",
                },
                "device": {
                    "type": "string",
                    "enum": ["mobile", "tablet"],
                    "description": "Starting viewport; omit for desktop",
                },
                "max_captures": {
                    "type": "integer",
                    "description": "Default 8, max 12",
                },
            },
            "required": ["url", "task"],
        },
    },
    {
        "name": "vision",
        "description": "Look at an image file; it is attached to your next request.",
        "parameters": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "Path to the image file"},
                "question": {"type": "string", "description": "Question or instruction for analyzing the image"},
            },
            "required": ["image_path"],
        },
    },
    {
        "name": "git_status",
        "description": "Show the git branch and changed files.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "git_diff",
        "description": "Show the git diff of unstaged or staged changes.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional relative file or directory path"},
                "staged": {"type": "boolean", "description": "Optional: set true to inspect staged (--cached) changes"},
            },
        },
    },
    {
        "name": "browser",
        "description": "Launch a subagent that opens a URL or a local HTML file (served automatically), clicks through it, checks console errors and returns one report. A local file needs no server: pass its path as `url`.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL or local HTML path"},
                "task": {"type": "string", "description": "Everything to click, test and evaluate"},
                "port": {"type": "integer", "description": "Preferred local port for a static HTML file"},
                "device": {"type": "string", "enum": ["mobile", "tablet"], "description": "Only for a mobile/tablet view; omit for desktop"},
            },
            "required": ["url", "task"],
        },
    },
    {
        "name": "schedule",
        "description": "Manage recurring or delayed prompts in `.cmdaicode/schedules.json` (`add`, `list`, `remove`).",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "list", "remove"], "description": "Schedule operation"},
                "spec": {"type": "string", "description": "Interval ('5m', '30s'), one-shot ('in 10m'), or 5-field cron ('*/5 * * * *')"},
                "prompt": {"type": "string", "description": "Prompt to execute when due"},
                "job_id": {"type": "string", "description": "Job ID to remove"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "ask",
        "description": "Ask the user a question and wait for the answer. Pass `options` when there are clear choices.",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "The question"},
                "options": {"type": "string", "description": "Choices separated by |, e.g. 'SQLite|PostgreSQL'; the user can also type another answer"},
            },
            "required": ["question"],
        },
    },
    {
        "name": "exit_plan_mode",
        "description": "Hand the finished plan to the Coder model, which carries it out.",
        "parameters": {
            "type": "object",
            "properties": {
                "plan": {"type": "string", "description": "Concrete step-by-step plan including files, changes, verification, and re-plan triggers."},
            },
            "required": ["plan"],
        },
    },
    {
        "name": "enter_plan_mode",
        "description": "Hand the work back to the Planner model when you are blocked, a check failed twice, or a design decision is needed.",
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "What needs Planner review or re-planning."},
                "summary": {"type": "string", "description": "Optional status summary of what was completed and what failed."},
            },
            "required": ["reason"],
        },
    },
]


_PLAN_DISABLED_TOOLS = frozenset({"write", "edit", "multi_edit", "command", "subagent", "spawn_subagent", "task"})
_ORCHESTRATOR_ONLY_TOOLS = frozenset({"exit_plan_mode", "enter_plan_mode"})
_TINY_CORE_TOOLS = frozenset({
    "read",
    "write",
    "edit",
    "multi_edit",
    "ls",
    "glob",
    "search",
    "command",
    "git_status",
    "git_diff",
    "ask",
})


_DISABLED_ALIASES = {
    "web": "fetch",
    "multi_edit": "edit",
    "code_search": "search",
    "scratch": "todo",
}


def is_tool_disabled(name: str, disabled: Any) -> bool:
    """True when `name`, or the /tools entry it belongs to, is switched off."""
    return name in disabled or _DISABLED_ALIASES.get(name, name) in disabled


def text_tool_instructions(tools: List[Dict[str, Any]]) -> str:
    """Describe native tool schemas as text tags.

    Used when a provider rejects the `tools` field: the prompt written for native
    tools has no tag list, so without this the model would have no tools at all.
    """
    lines = [
        "Native function calling is unavailable. To use a tool, write its tag in your reply "
        "exactly as shown; the result comes back in the next message:"
    ]
    for tool in tools or []:
        fn = (tool.get("function") if isinstance(tool, dict) else None) or {}
        name = str(fn.get("name") or "")
        if not name:
            continue
        if name == "multi_edit":
            lines.append('- <tool:multi_edit path="...">[{"old": "...", "new": "..."}]</tool:multi_edit>')
            continue
        if name == "todo":
            lines.append('- <tool:todo action="set" todos="step one|step two" /> (or action="add|done" note="step")')
            continue
        props = (fn.get("parameters") or {}).get("properties") or {}
        args = {key: "..." for key in props if key not in ("subagents", "background", "worktree", "team")}
        lines.append("- " + format_tool_call_as_xml(name, args))
    return "\n".join(lines)


def get_native_tool_schemas(
    mode: str = "auto", profile: str = "full", vision: Optional[bool] = None,
    can_ask: bool = True,
) -> List[Dict[str, Any]]:
    """Return list of standard JSON Schema tool objects formatted for OpenAI/OpenRouter/Anthropic API calls.

    ``vision=False`` removes the vision tool from the list: advertising it to a
    text-only model only makes it call a tool that answers with an error.
    ``can_ask=False`` does the same with `ask` where nobody can answer.
    """
    mode_l = str(mode or "auto").strip().lower()
    prof_l = str(profile or "full").strip().lower()
    is_plan = mode_l in ("plan", "orchestrator_plan")
    browser_on = False
    disabled: set = set()
    try:
        from ..core.settings import get_settings
        cfg = get_settings().config
        browser_on = bool((cfg.get("browser") or {}).get("enabled", False))
        disabled = {str(t).strip().lower() for t in (cfg.get("disabled_tools") or []) if str(t).strip()}
    except Exception:
        pass
    schemas = []
    for tool in TOOL_DEFINITIONS:
        tname = str(tool.get("name") or "")
        if prof_l == "tiny" and tname not in _TINY_CORE_TOOLS:
            continue
        if tname == "vision" and vision is False:
            continue
        if tname == "ask" and not can_ask:
            continue
        if tname == "exit_plan_mode" and mode_l != "orchestrator_plan":
            continue
        if tname == "enter_plan_mode" and mode_l != "orchestrator_exec":
            continue
        if is_plan and tname in _PLAN_DISABLED_TOOLS:
            continue
        if tname == "browser" and not browser_on:
            continue
        if disabled and is_tool_disabled(tname, disabled):
            continue
        schemas.append({
            "type": "function",
            "function": {
                "name": tname,
                "description": tool["description"],
                "parameters": tool["parameters"],
            },
        })
    return schemas


def _esc_attr(val: Any) -> str:
    return _xml_escape(str(val or ""), {'"': "&quot;"})


def _wrap_text(text: str) -> str:
    """Tag body that `unwrap_text` turns back into exactly `text`."""
    lead = "\n" if text.startswith(("\n", "\r\n")) else ""
    return f"{lead}{text}\n" if text.endswith("\n") else lead + text


def unwrap_text(body: str) -> str:
    """File text from a tag body: drops the line breaks next to the tags, keeps indentation."""
    return re.sub(r"\A\r?\n|\r?\n\Z", "", body)


def format_tool_call_as_xml(tool_name: str, args: Dict[str, Any]) -> str:
    """Format tool call arguments into standard CMDAI XML tag for unified handling."""
    name = tool_name.lower().strip()
    if name == "write":
        path = _esc_attr(args.get("path", ""))
        content = _wrap_text(str(args.get("content") or ""))
        return f'<tool:write path="{path}">{content}</tool:write>'
    elif name == "edit":
        path = _esc_attr(args.get("path", ""))
        old = _esc_attr(args.get("old", ""))
        new = _wrap_text(str(args.get("new") or ""))
        return f'<tool:edit path="{path}" old="{old}">{new}</tool:edit>'
    elif name == "multi_edit":
        path = _esc_attr(args.get("path", ""))
        edits = args.get("edits") or []
        edits_json = edits if isinstance(edits, str) else json.dumps(edits, ensure_ascii=False)
        return f'<tool:multi_edit path="{path}">{edits_json}</tool:multi_edit>'
    elif name == "read":
        path = _esc_attr(args.get("path", ""))
        lines = args.get("lines")
        if lines:
            return f'<tool:read path="{path}" lines="{_esc_attr(lines)}" />'
        return f'<tool:read path="{path}" />'
    elif name == "command":
        cmd = _esc_attr(args.get("cmd") or args.get("command", ""))
        bg = str(args.get("background", "")).lower() in ("true", "1", "yes")
        bg_attr = ' background="true"' if bg else ""
        return f'<tool:command cmd="{cmd}"{bg_attr} />'
    elif name == "todo":
        action = args.get("action", "add")
        if action == "set":
            todos = _esc_attr(args.get("todos", ""))
            return f'<tool:todo action="set" todos="{todos}" />'
        elif action == "done":
            note = _esc_attr(args.get("note", ""))
            idx = args.get("index")
            idx_attr = f' index="{_esc_attr(str(idx))}"' if idx not in (None, "") else ""
            return f'<tool:todo action="done" note="{note}"{idx_attr} />'
        else:
            note = _esc_attr(args.get("note", ""))
            return f'<tool:todo action="add" note="{note}" />'
    elif name == "subagent":
        def _format_one_subagent(item: Dict[str, Any], default_bg: Any = None, default_wt: Any = None, default_team: Any = None) -> str:
            s_name = _esc_attr(item.get("name") or item.get("role") or "Worker")
            system = _esc_attr(item.get("system") or item.get("system_prompt") or "")
            task = str(item.get("task") or item.get("goal") or item.get("prompt") or "")
            bg_raw = item.get("background", default_bg)
            bg = str(bg_raw if bg_raw is not None else "").strip().lower() in ("true", "1", "yes")
            bg_attr = ' background="true"' if bg else ""
            wt_raw = item.get("worktree", default_wt)
            wt_attr = ""
            if wt_raw is not None and str(wt_raw).strip() != "":
                wt_low = str(wt_raw).strip().lower()
                if wt_low in ("true", "1", "yes"):
                    wt_attr = ' worktree="true"'
                elif wt_low in ("false", "0", "no"):
                    wt_attr = ' worktree="false"'
            team_raw = item.get("team") or item.get("group") or default_team or ""
            team_clean = _esc_attr(str(team_raw).strip()) if str(team_raw).strip() else ""
            team_attr = f' team="{team_clean}"' if team_clean else ""
            if system:
                return f'<tool:subagent name="{s_name}" system="{system}"{bg_attr}{wt_attr}{team_attr}>{task}</tool:subagent>'
            return f'<tool:subagent name="{s_name}"{bg_attr}{wt_attr}{team_attr}>{task}</tool:subagent>'

        sub_list = None
        for list_key in ("subagents", "agents", "tasks"):
            cand = args.get(list_key)
            if isinstance(cand, str) and cand.strip().startswith("["):
                try:
                    cand = json.loads(cand)
                except Exception:
                    cand = None
            if isinstance(cand, list) and cand:
                sub_list = cand
                break

        if isinstance(sub_list, list):
            default_bg = args.get("background")
            default_wt = args.get("worktree")
            default_team = args.get("team") or args.get("group")
            tags = [
                _format_one_subagent(sub if isinstance(sub, dict) else {"task": str(sub)}, default_bg, default_wt, default_team)
                for sub in sub_list
                if sub
            ]
            if tags:
                return "\n".join(tags)

        return _format_one_subagent(args)
    elif name == "exit_plan_mode":
        plan_body = str(args.get("plan") or args.get("content") or args.get("text") or "")
        return f'<tool:exit_plan_mode>{plan_body}</tool:exit_plan_mode>'
    elif name == "enter_plan_mode":
        reason_attr = _esc_attr(args.get("reason", ""))
        summary_body = str(args.get("summary") or args.get("content") or args.get("text") or "")
        return f'<tool:enter_plan_mode reason="{reason_attr}">{summary_body}</tool:enter_plan_mode>'
    else:
        # Generic attribute formatting
        attr_strs = [f'{k}="{_esc_attr(v)}"' for k, v in args.items() if isinstance(v, (str, int, float, bool))]
        attrs = " " + " ".join(attr_strs) if attr_strs else ""
        return f'<tool:{name}{attrs} />'
