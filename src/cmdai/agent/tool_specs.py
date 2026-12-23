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
        "description": "Create a new file or completely overwrite an existing file with the provided content.",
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
        "description": "Surgically edit a file by replacing an exact snippet of existing text with new replacement text.",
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
        "description": "Atomically apply multiple {old, new} edits to a single file in one step.",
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
        "description": "Search code symbols, functions, or classes using AST / indexing.",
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
        "description": "Execute a shell or terminal command in the workspace directory. Set background=true to run long commands asynchronously in the background.",
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "Command line string to execute"},
                "background": {"type": "boolean", "description": "Optional: set true to run in background without blocking"},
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
        "description": "Run static analysis diagnostics, syntax verifications, and linter checks on workspace files.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "todo",
        "description": "Manage autonomous task checklist: 'set' replaces checklist, 'add' appends, 'done' marks complete.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "done", "set"], "description": "Action type"},
                "note": {"type": "string", "description": "Checklist step description"},
                "todos": {"type": "string", "description": "Pipe-separated steps for 'set' action, e.g. 'step1|step2'"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "subagent",
        "description": (
            "Spawn one or more autonomous subagents for parallel or isolated task delegation. "
            "Pass 'name' and 'task' for a single subagent, OR pass 'subagents' (an array of subagent objects) "
            "to launch multiple subagents at once in a single tool call."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Short role for a single subagent (e.g. 'Tester')"},
                "system": {"type": "string", "description": "System instructions for a single subagent"},
                "task": {"type": "string", "description": "Task description to execute for a single subagent"},
                "background": {"type": "boolean", "description": "Optional: set true to run the subagent(s) in the background"},
                "worktree": {"type": "boolean", "description": "Optional: run the subagent(s) in an isolated git worktree branch under .cmdaicode/worktrees/"},
                "team": {"type": "string", "description": "Optional (API models only): named team/group (e.g. 'Backend', 'UI') so these subagents collaborate via #general, private DMs, and reactive wakeup."},
                "subagents": {
                    "type": "array",
                    "description": "Optional: list of subagents to spawn in parallel in a single tool call.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Short role for the subagent (e.g. 'Core', 'Adapters', 'UI')"},
                            "system": {"type": "string", "description": "Optional system instructions for the subagent"},
                            "task": {"type": "string", "description": "Task description to execute"},
                            "background": {"type": "boolean", "description": "Optional: set true to run this subagent in the background"},
                            "worktree": {"type": "boolean", "description": "Optional: run this subagent in an isolated git worktree"},
                            "team": {"type": "string", "description": "Optional: override team/group name for this subagent"},
                        },
                        "required": ["name", "task"],
                    },
                },
            },
        },
    },
    {
        "name": "memory",
        "description": "Save, list, remove, or clear persistent cross-session project memory entries (.cmdaicode/memory.md).",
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
            "Quick 1-image screenshot (opens in Web Screenshot Viewer). Loads ANY external https:// URL, local HTML file ('index.html', 'src/index.html'), specific UI section ('selector'), or Windows OS window ('VS Code', 'list_windows', 'screen') directly—never needs 'browser'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "What to capture: URL ('https://...'), local HTML file ('index.html', 'src/index.html'), 'auto', 'browser', OS window title ('VS Code', 'Chrome', 'Antigravity'), 'list_windows', or 'screen'.",
                },
                "selector": {
                    "type": "string",
                    "description": "Optional CSS selector ('#pomodoro-card', 'form') OR section/feature name ('Transactions') to crop to that container.",
                },
                "click": {
                    "type": "string",
                    "description": "Optional CSS selector or button/tab label to click before capturing (e.g. '#tab-settings' or 'Settings').",
                },
                "device": {
                    "type": "string",
                    "enum": ["desktop", "mobile", "tablet"],
                    "description": "Optional web viewport ('mobile'=390x844, 'tablet'=768x1024, 'desktop'=1280x800).",
                },
                "full_page": {
                    "type": "boolean",
                    "description": "Optional: capture the entire scrollable height of the page (default false).",
                },
            },
        },
    },
    {
        "name": "shots",
        "description": (
            "Launch the isolated autonomous Shots Subagent (works like 'browser' in a separate context, but specialized in capturing and saving crisp 2x PNG screenshots). Opens any https:// URL OR local HTML file (e.g. 'src/index.html', auto-served on a random free local port), navigates/clicks/switches viewports to fulfill the task, and saves every requested screenshot into ONE grouped 'Shots' card."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Target URL (e.g. https://spbb.pl, http://127.0.0.1:1010) OR local file path inside workspace (e.g. src/index.html, index.html)",
                },
                "task": {
                    "type": "string",
                    "description": "Complete instructions for the Shots Subagent (which pages, tabs, modals, sections, or mobile/desktop views to visit and capture)",
                },
                "device": {
                    "type": "string",
                    "enum": ["mobile", "tablet"],
                    "description": "Optional starting viewport ('mobile'=390x844, 'tablet'=768x1024); omit for desktop.",
                },
                "max_captures": {
                    "type": "integer",
                    "description": "Optional maximum number of screenshots to save (default 8, max 12).",
                },
            },
            "required": ["url", "task"],
        },
    },
    {
        "name": "vision",
        "description": "Analyze an image file or screenshot using the active vision-capable model.",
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
        "description": "Show concise read-only git branch and working tree status without using shell.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "git_diff",
        "description": "Show read-only git diff for unstaged or staged changes, optionally scoped to a file path.",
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
        "description": "Launch the isolated autonomous Browser Subagent (separate context, unlimited steps until browser_stop) to open a URL OR a local static HTML file path (e.g. 'src/index.html' — auto-served on a random free local port, no backend needed!), click through every requested section, check JS console errors, visually inspect screenshots, and return ONE complete report.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Target URL (e.g. http://127.0.0.1:1010) OR local file path inside workspace (e.g. src/index.html, index.html)"},
                "task": {"type": "string", "description": "Complete instructions for the Browser Subagent (everything to click, test, and evaluate)"},
                "port": {"type": "integer", "description": "Optional preferred local port when serving a static HTML file (omit to automatically pick a random unused local port)"},
                "device": {"type": "string", "enum": ["mobile", "tablet"], "description": "ONLY set this when testing a mobile/tablet view ('mobile' = 390x844 smartphone with touch, 'tablet' = 768x1024). Omit completely for normal PC/desktop view."},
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
        "name": "exit_plan_mode",
        "description": "Hand off the completed implementation plan from Planner to the Coder model for execution.",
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
        "description": "Hand control back from Coder to the Planner model when blocked, a verification failed twice, or a design decision is needed.",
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
})


def get_native_tool_schemas(mode: str = "auto", profile: str = "full", vision: Optional[bool] = None) -> List[Dict[str, Any]]:
    """Return list of standard JSON Schema tool objects formatted for OpenAI/OpenRouter/Anthropic API calls.

    ``vision=False`` removes the vision tool from the list: advertising it to a
    text-only model only makes it call a tool that answers with an error.
    """
    mode_l = str(mode or "auto").strip().lower()
    prof_l = str(profile or "full").strip().lower()
    is_plan = mode_l in ("plan", "orchestrator_plan")
    browser_on = False
    try:
        from ..core.settings import get_settings
        browser_on = bool((get_settings().config.get("browser") or {}).get("enabled", False))
    except Exception:
        pass
    schemas = []
    for tool in TOOL_DEFINITIONS:
        tname = str(tool.get("name") or "")
        if prof_l == "tiny" and tname not in _TINY_CORE_TOOLS:
            continue
        if tname == "vision" and vision is False:
            continue
        if tname == "exit_plan_mode" and mode_l != "orchestrator_plan":
            continue
        if tname == "enter_plan_mode" and mode_l != "orchestrator_exec":
            continue
        if is_plan and tname in _PLAN_DISABLED_TOOLS:
            continue
        if tname == "browser" and not browser_on:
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


def format_tool_call_as_xml(tool_name: str, args: Dict[str, Any]) -> str:
    """Format tool call arguments into standard CMDAI XML tag for unified handling."""
    name = tool_name.lower().strip()
    if name == "write":
        path = _esc_attr(args.get("path", ""))
        content = args.get("content", "")
        return f'<tool:write path="{path}">{content}</tool:write>'
    elif name == "edit":
        path = _esc_attr(args.get("path", ""))
        old = _esc_attr(args.get("old", ""))
        new = args.get("new", "")
        return f'<tool:edit path="{path}" old="{old}">{new}</tool:edit>'
    elif name == "multi_edit":
        path = _esc_attr(args.get("path", ""))
        edits_json = json.dumps(args.get("edits") or [], ensure_ascii=False)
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
            return f'<tool:todo action="done" note="{note}" />'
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
