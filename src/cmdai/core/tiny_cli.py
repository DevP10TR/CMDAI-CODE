"""Inline lightweight terminal coding mode (`cmdai code --tiny`)."""

from __future__ import annotations

import itertools
import ast
import asyncio
import json
import os
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from prompt_toolkit.application import Application, run_in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout.containers import ConditionalContainer, HSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.layout import Layout
from prompt_toolkit.layout.processors import AfterInput, BeforeInput, ConditionalProcessor
from prompt_toolkit.styles import Style
from rich.console import Console, Group, RenderableType
from rich.markup import escape as escape_markup
from rich.padding import Padding
from rich.text import Text

from ..agent.render import render_command_output, render_edit_diff_opencode, render_tool_header
from ..agent.runner import INTRO, AgentRunner, _strip_xml_tool_calls_clean, get_agent_system_prompt
from ..agent.tool_specs import get_native_tool_schemas
from ..agent.tools import AgentContext
from ..agent.verifier import detect_verify_commands, run_verify_command
from . import shell
from .nudges import (
    EMPTY_AFTER_THINKING,
    EMPTY_AFTER_TOOLS,
    ONLY_ANNOUNCED,
    REPEATED_CALL_STOP,
)
from .auto_tests import AutoTests
from .headless import _STALL_NUDGE, _STALL_STOP, _turn_signature
from .agent_loop import append_tool_turn_messages, call_model_step, execute_tool_batch, is_premature_intent_stop
from .capabilities import clean_model_name, cycle_order, get_model_capability, normalize_level
from .checkpoints import CheckpointManager
from .path_utils import normalize_separators
from .project_scope import is_unsafe_global_dir
from .environment import environment_block
from .providers import PROVIDERS_CATALOG
from .releases import get_display_version
from .resource_limits import (
    build_summarization_payload,
    detect_conversation_language,
    format_compacted_handoff,
    is_summarization_error_text,
)
from .sessions import SessionManager, clean_title_from_prompt
from .settings import get_settings
from .tiny_pickers import (
    _provider_display_name,
    pick_checkpoint_inline,
    pick_drop_inline,
    pick_file_inline,
    pick_mode_inline,
    pick_model_inline,
    pick_thinking_inline,
    pick_verify_inline,
    view_diff_inline,
    view_help_inline,
)
from .usage_stats import record_turn_usage


_SKIP_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cmdai_code_project",
    ".cmdaicode",
    ".cmdai",
    "dist",
    "build",
    "models",
    "appdata",
})

TINY_COMMANDS: List[Tuple[str, str]] = [
    ("/models", "Select provider, model, or Orchestrator preset"),
    ("/mode", "Switch agent mode (auto / plan / code)"),
    ("/thinking", "Set reasoning effort & token budget"),
    ("/add", "Pin a workspace file to agent context"),
    ("/drop", "Unpin a file or all files from context"),
    ("/cd", "Change current working directory (/cd <path>)"),
    ("/summarize", "Summarize conversation history (/summarize [what to focus on])"),
    ("/diff", "Inspect uncommitted workspace changes & diffs"),
    ("/revert", "Revert workspace files to a saved checkpoint"),
    ("/verify", "Run project verification or custom test command"),
    ("/full", "Open full-screen CMDAI CODE TUI with this session"),
    ("/exit", "Exit CMDAI CODE tiny"),
]

_THINKING_LEVELS = ("low", "medium", "high", "max")

_INLINE_STYLE = Style.from_dict({
    "prompt": "#58a6ff bold",
    "placeholder": "#6e7681",
    "dd-sel-cmd": "bg:#1c2430 #79c0ff bold",
    "dd-sel-desc": "bg:#1c2430 #c9d1d9",
    "dd-cmd": "#e6edf3",
    "dd-desc": "#6e7681",
    "mode-auto": "#3fb950 bold",
    "mode-plan": "#d29922 bold",
    "mode-code": "#58a6ff bold",
    "meta-model": "#e6edf3 bold",
    "meta-think": "#79c0ff",
    "meta-dim": "#6e7681",
    "appr-bar": "#d29922",
    "appr-title": "#e6edf3 bold",
    "appr-sub": "#8b949e",
    "appr-btn-yes": "bg:#1f4d2e #3fb950 bold",
    "appr-btn-always": "bg:#1c2d42 #79c0ff bold",
    "appr-btn-no": "bg:#4a1e22 #ff7b72 bold",
    "appr-btn-dim": "bg:#21262d #8b949e",
})


def _parse_tool_args_dict(args_str: str) -> Dict[str, Any]:
    """Safely parse a stringified tool args dict."""
    raw = str(args_str or "").strip()
    if not raw or not raw.startswith("{"):
        return {}
    try:
        parsed = ast.literal_eval(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {}


def _format_tool_target_summary(name: str, args_dict: Dict[str, Any], res: Any = None) -> str:
    """Format a clean human-readable target summary for render_tool_header (never raw JSON)."""
    tl = str(name or "").lower()
    if tl.startswith("tool:"):
        tl = tl[5:]
    res_d = res if isinstance(res, dict) else {}

    def _pick(*keys: str) -> str:
        for k in keys:
            v = args_dict.get(k) or res_d.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        return ""

    if tl == "read":
        p = _pick("path", "file", "target_file")
        lr = _pick("lines", "line_range")
        return f"{p} (lines {lr})" if (p and lr) else p
    if tl in ("edit", "multi_edit"):
        p = _pick("path", "file", "target_file")
        diffs = res_d.get("diff_entries")
        if isinstance(diffs, list) and diffs:
            adds = sum(1 for e in diffs if len(e) >= 2 and e[1] == "add")
            dels = sum(1 for e in diffs if len(e) >= 2 and e[1] == "del")
            return f"{p}  +{adds} -{dels}" if p else f"+{adds} -{dels}"
        return p
    if tl == "write":
        p = _pick("path", "file", "target_file")
        lines_n = res_d.get("lines")
        if p and isinstance(lines_n, int) and lines_n > 0:
            return f"{p} · {lines_n} lines"
        return p
    if tl == "ls":
        return _pick("path", "dir") or "."
    if tl == "glob":
        pat = _pick("pattern")
        cnt = res_d.get("count")
        if pat and isinstance(cnt, int):
            return f"{pat} · {cnt} files"
        return pat
    if tl in ("search", "code_search", "grep"):
        q = _pick("query", "pattern")
        matches = res_d.get("results") or res_d.get("matches")
        if q and isinstance(matches, list):
            return f'"{q}" · {len(matches)} matches'
        return f'"{q}"' if q else ""
    if tl in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh"):
        return _pick("cmd", "command", "command_line")
    if tl in ("web", "fetch_url", "webfetch", "web_fetch", "web_search"):
        return _pick("url", "query")
    if tl in ("todo", "scratch", "tasks"):
        return ""
    return _pick("path", "file", "target", "cmd", "command", "pattern", "query", "url")


def _format_tool_expanded_body(name: str, args_dict: Dict[str, Any], res: Any) -> str:
    """Build clean expanded body text for a finished tool block."""
    res_d = res if isinstance(res, dict) else {}
    ok = bool(res_d.get("success", res_d.get("ok", True))) if isinstance(res, dict) else True
    if not ok and res_d.get("error"):
        return str(res_d["error"]).strip()

    tl = str(name or "").lower()
    if tl.startswith("tool:"):
        tl = tl[5:]

    if tl in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh"):
        out = str(res_d.get("output") or res_d.get("stdout") or "").strip()
        err = str(res_d.get("stderr") or "").strip()
        return "\n".join(p for p in (out, err) if p)

    if tl in ("edit", "multi_edit") and isinstance(res_d.get("diff_entries"), list):
        lines = []
        for ent in res_d["diff_entries"][:60]:
            if len(ent) >= 3:
                ln, kind, txt = ent[0], ent[1], ent[2]
                pfx = "+" if kind == "add" else ("-" if kind == "del" else " ")
                lines.append(f"{ln:>4} {pfx} {txt}")
        return "\n".join(lines)

    for key in ("content", "output", "stdout", "diff", "summary", "message"):
        val = res_d.get(key)
        if isinstance(val, str) and val.strip():
            lines = val.strip().splitlines()
            if len(lines) > 35:
                return "\n".join(lines[:35] + [f"… ({len(lines) - 35} more lines)"])
            return "\n".join(lines)

    for key in ("files", "results", "matches", "entries"):
        val = res_d.get(key)
        if isinstance(val, list) and val:
            lines = [str(x) for x in val[:35]]
            if len(val) > 35:
                lines.append(f"… ({len(val) - 35} more items)")
            return "\n".join(lines)

    return ""


def _build_thinking_renderable(
    elapsed_s: float, thought_text: str = "", *, is_expanded: bool = False
) -> RenderableType:
    """Build collapsed or expanded thinking block renderable matching CMDAI CODE TUI."""
    glyph = "✻" if is_expanded else "⌬"
    hdr = Text.from_markup(f"  [dim #8b949e]{glyph}  Thought for {elapsed_s:.1f}s[/]")
    body = str(thought_text or "").strip()
    if not is_expanded or not body:
        return hdr
    lines = body.splitlines()
    shown = lines[:30]
    if len(lines) > 30:
        shown.append(f"… ({len(lines) - 30} more lines)")
    return Group(hdr, Padding(Text("\n".join(shown), style="dim #8b949e"), (0, 0, 0, 5)))


def _build_finished_tool_renderable(
    name: str,
    args_str: str,
    res: Any,
    elapsed_s: float,
    *,
    is_expanded: bool = False,
) -> RenderableType:
    """Build Opcja B Rich renderable matching CMDAI CODE TUI (render_tool_header + compact/expanded body)."""
    args_dict = _parse_tool_args_dict(args_str)
    ok = bool(res.get("success", res.get("ok", True))) if isinstance(res, dict) else True
    _soft = bool(isinstance(res, dict) and (res.get("non_fatal") or res.get("skipped")))
    summary = _format_tool_target_summary(name, args_dict, res)
    hdr = render_tool_header(
        name,
        summary,
        is_expanded=is_expanded,
        is_running=False,
        is_error=(not ok) and not _soft,
        is_warning=_soft,
        elapsed_s=elapsed_s,
    )
    row = Text("  ")
    row.append_text(hdr)
    parts: List[RenderableType] = [row]

    res_d = res if isinstance(res, dict) else {}
    tl = str(name or "").lower()
    if tl.startswith("tool:"):
        tl = tl[5:]

    if not ok and res_d.get("error"):
        err_str = str(res_d["error"]).strip()
        if is_expanded:
            for ln in err_str.splitlines()[:25]:
                parts.append(Text(f"     {ln}", style="#ff7b72"))
        else:
            err_first = err_str.splitlines()[0]
            parts.append(Text(f"     {err_first}", style="#ff7b72"))
    elif tl in ("edit", "multi_edit") and isinstance(res_d.get("diff_entries"), list) and res_d["diff_entries"]:
        all_entries = list(res_d["diff_entries"])
        limit = 60 if is_expanded else 10
        diff_txt = render_edit_diff_opencode(all_entries[:limit], target_file="")
        if diff_txt.plain.strip():
            raw_plain = diff_txt.plain.rstrip("\n")
            if len(raw_plain) < len(diff_txt.plain):
                diff_txt = diff_txt[: len(raw_plain)]
            parts.append(Padding(diff_txt, (0, 0, 0, 2)))
        if len(all_entries) > limit:
            parts.append(Text(f"     … +{len(all_entries) - limit} more diff lines", style="dim #6e7681"))
    elif tl in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh"):
        out = str(res_d.get("output") or res_d.get("stdout") or "").strip()
        err = str(res_d.get("stderr") or "").strip()
        if is_expanded:
            cmd_str = str(args_dict.get("cmd") or args_dict.get("command") or args_dict.get("command_line") or "")
            cmd_txt = render_command_output(out, err, cmd=cmd_str)
            raw_plain = cmd_txt.plain.rstrip("\n")
            if len(raw_plain) < len(cmd_txt.plain):
                cmd_txt = cmd_txt[: len(raw_plain)]
            parts.append(Padding(cmd_txt, (0, 0, 0, 3)))
        elif out:
            lines = out.splitlines()
            shown = lines[-6:]
            if len(lines) > 6:
                parts.append(Text(f"     … ({len(lines) - 6} earlier lines)", style="dim #6e7681"))
            for ln in shown:
                parts.append(Text(f"     {ln}", style="#8b949e"))
    elif is_expanded:
        exp_body = _format_tool_expanded_body(name, args_dict, res)
        if exp_body:
            for ln in exp_body.splitlines()[:35]:
                parts.append(Text(f"     {ln}", style="#8b949e"))

    return parts[0] if len(parts) == 1 else Group(*parts)


def _extract_live_tool_from_buffer(joined: str) -> Optional[Tuple[str, str]]:
    """Extract (tool_name, target_hint) from an in-flight <tool:name ...> or Gemma <|tool_call> stream."""
    matches = list(re.finditer(r"<tool:([a-zA-Z0-9_:-]+)\b([^>]*)", joined))
    if matches:
        m = matches[-1]
        t_name = m.group(1)
        attrs = m.group(2) or ""
        tgt_m = re.search(
            r'(?:path|file|target|cmd|command|pattern|query|url)\s*=\s*["\']([^"\'\r\n]+)',
            attrs,
            flags=re.IGNORECASE,
        )
        target = tgt_m.group(1).strip() if tgt_m else ""
        return t_name, target

    g_matches = list(re.finditer(r"<\|?tool_call>\s*(?:call:)?([a-zA-Z0-9_:-]+)\s*(\{[^\r\n]*)?", joined))
    if g_matches:
        gm = g_matches[-1]
        t_name = gm.group(1)
        attrs = gm.group(2) or ""
        tgt_m = re.search(
            r'(?:path|file|target|cmd|command|pattern|query|url)\s*:\s*["\']([^"\'\r\n]+)',
            attrs,
            flags=re.IGNORECASE,
        )
        target = tgt_m.group(1).strip() if tgt_m else ""
        return t_name, target
    return None


def _format_short_dir(workdir: str) -> str:
    """Shorten home directory to ~ for compact inline display."""
    abs_wd = os.path.abspath(workdir or ".")
    home = os.path.expanduser("~")
    if abs_wd.lower() == home.lower():
        return "~"
    if abs_wd.lower().startswith(home.lower() + os.sep):
        rel = abs_wd[len(home) + 1 :].replace("\\", "/")
        parts = rel.split("/")
        if len(parts) > 2:
            return "~/" + "/".join(parts[-2:])
        return "~/" + rel
    return os.path.basename(abs_wd) or abs_wd


def _list_workspace_files(workdir: str, limit: int = 250) -> List[str]:
    """Collect relative workspace file paths for @mention autocomplete."""
    files: List[str] = []
    if is_unsafe_global_dir(workdir):
        try:
            with os.scandir(workdir) as it:
                for entry in sorted(it, key=lambda e: e.name.lower()):
                    if not entry.name.startswith(".") and entry.is_file(follow_symlinks=False):
                        files.append(entry.name)
                        if len(files) >= limit:
                            break
        except Exception:
            pass
        return files
    for root, dirs, fns in os.walk(workdir):
        dirs[:] = sorted(d for d in dirs if d.lower() not in _SKIP_DIRS)
        for fn in sorted(fns):
            abs_p = os.path.join(root, fn)
            rel = os.path.relpath(abs_p, workdir).replace("\\", "/")
            files.append(rel)
            if len(files) >= limit:
                return files
    return files


def _get_inline_matches(
    text_before_cursor: str, workspace_files: List[str]
) -> Tuple[str, int, List[Tuple[str, str]]]:
    """Return (kind, replace_len, [(label, desc), ...]) for `/` commands or `@` files."""
    if text_before_cursor.startswith("/") and " " not in text_before_cursor:
        q = text_before_cursor.lower()
        hits = [(cmd, desc) for cmd, desc in TINY_COMMANDS if cmd.startswith(q)]
        return ("cmd", len(text_before_cursor), hits)

    m = re.search(r"@([a-zA-Z0-9_\-./\\]*)$", text_before_cursor)
    if m:
        prefix = m.group(1).lower().replace("\\", "/")
        token = m.group(0)
        hits = [(f"@{rel}", "file") for rel in workspace_files if prefix in rel.lower()][:18]
        return ("file", len(token), hits)

    return ("", 0, [])


class TinySession:
    """Stateful inline agent session backing `cmdai code --tiny`."""

    def __init__(
        self,
        workdir: str = ".",
        provider: str = "",
        model: str = "",
        continue_session: bool = False,
        console: Optional[Console] = None,
    ):
        self.workdir = os.path.abspath(workdir or ".")
        self.settings = get_settings()
        self.console = console or Console(highlight=False)
        self.session_manager = SessionManager(project_dir=self.workdir)
        self.checkpoint_manager = CheckpointManager(self.workdir)
        self._last_checkpoint_id: str = ""

        self.provider = str(provider or self.settings.config.get("default_provider") or "openrouter").strip()
        if self.provider in ("opencode_local", "local_opencode"):
            self.provider = "local_gguf"
        self.model = str(model or self.settings.config.get("default_model") or "").strip()
        if not self.model:
            info = PROVIDERS_CATALOG.get(self.provider)
            self.model = info.default_models[0] if info and info.default_models else "default"

        cfg_mode = str(self.settings.config.get("agent", {}).get("mode") or "auto").lower()
        self.mode = cfg_mode if cfg_mode in ("auto", "plan", "code") else "auto"
        self.thinking_level = str(self.settings.config.get("generation", {}).get("reasoning_level") or "").lower()
        self.pinned_files: Dict[str, str] = {}
        self.session_id = f"tiny_{uuid.uuid4().hex[:10]}"
        self.messages: List[Dict[str, Any]] = []
        self.abort_requested = False
        self._notice_text: str = ""
        self._notice_until: float = 0.0
        self._cached_base_prompt: Tuple[str, str] = ("", "")
        self.tools_expanded: bool = False
        self.tool_log: List[Dict[str, Any]] = []
        self.transcript_events: List[Dict[str, Any]] = []

        self.ctx = AgentContext(workdir=self.workdir)
        self.ctx.mode = self.mode
        self.ctx.session_id = self.session_id
        self.ctx.is_aborted = lambda: self.abort_requested

        self.mcp_client = None
        try:
            from ..mcp.client import MCPClient
            self.mcp_client = MCPClient()
            self.mcp_client.connect_autostart(self.workdir)
        except Exception:
            self.mcp_client = None

        self.runner = AgentRunner(ctx=self.ctx, mcp_client=self.mcp_client)

        if continue_session:
            self._resume_latest()
        self._ensure_system_prompt()

    def toggle_all_tools(self) -> bool:
        """Toggle expand/collapse for all tool & thinking blocks (matching CMDAI CODE TUI)."""
        any_expanded = any(bool(e.get("expanded")) for e in self.tool_log)
        new_state = not any_expanded if self.tool_log else (not self.tools_expanded)
        self.tools_expanded = new_state
        for entry in self.tool_log:
            entry["expanded"] = new_state
        return new_state

    def replay_transcript(self) -> None:
        """Clear terminal and re-render the session transcript with current expand states."""
        self.console.clear()
        _print_header(self.console, self.workdir)
        for ev in self.transcript_events:
            kind = ev.get("kind")
            if kind == "user":
                self.console.print(f"  [bold #58a6ff]›[/] [bold white]{escape_markup(str(ev.get('text') or ''))}[/]")
            elif kind == "blank":
                self.console.print()
            elif kind == "thinking":
                entry = ev["entry"]
                if ev.get("leading_nl"):
                    self.console.print()
                self.console.print(
                    _build_thinking_renderable(
                        float(entry.get("elapsed_s") or 0.1),
                        str(entry.get("body") or ""),
                        is_expanded=bool(entry.get("expanded")),
                    )
                )
            elif kind == "tool":
                entry = ev["entry"]
                self.console.print(
                    _build_finished_tool_renderable(
                        str(entry.get("name") or ""),
                        str(entry.get("args_str") or ""),
                        entry.get("res"),
                        float(entry.get("elapsed_s") or 0.0),
                        is_expanded=bool(entry.get("expanded")),
                    )
                )
            elif kind == "prose":
                pad = tuple(ev.get("pad") or (1, 0, 0, 2))
                self.console.print(Padding(Text(str(ev.get("text") or "")), pad))
            elif kind == "error":
                self.console.print(
                    Text.from_markup(f"\n  [bold #f85149]●  {escape_markup(str(ev.get('text') or ''))}[/]\n")
                )
            elif kind == "footer":
                disp_mod = escape_markup(str(ev.get("disp_mod") or ""))
                mode = str(ev.get("mode") or "")
                elapsed = float(ev.get("elapsed") or 0.1)
                self.console.print(f"\n  [dim]{disp_mod} · {mode} · {elapsed:.1f}s[/]\n")

    def _ensure_system_prompt(self) -> None:
        native = self.resolve_effective_model()[0] not in ("local_gguf", "localllmapi")
        cache_key = f"{self.mode}|{native}|{self.workdir}"
        if self._cached_base_prompt[0] == cache_key and self._cached_base_prompt[1]:
            sys_prompt = self._cached_base_prompt[1]
        else:
            mode_note = (
                "read-only: look at the files and write a plan; writing, editing and commands are not available."
                if self.mode == "plan"
                else "you can read, write, edit and run commands."
            )
            read_only_tools_doc = (
                '  - <tool:ls path="." />\n'
                '  - <tool:glob pattern="*.py" dir="." />\n'
                '  - <tool:search query="text" path="." />\n'
                '  - <tool:read path="relative/file.py" lines="1-120" />\n'
                '  - <tool:git_status />\n'
                '  - <tool:git_diff path="file.py" />\n'
                '  - <tool:ask question="Question to user" options="Option 1|Option 2" />'
            )
            write_tools_doc = (
                '\n  - <tool:write path="file.py">full content</tool:write>\n'
                '  - <tool:edit path="file.py" old="exact old text">new text</tool:edit>\n'
                '  - <tool:multi_edit path="file.py">[{"old": "...", "new": "..."}]</tool:multi_edit>\n'
                '  - <tool:command cmd="pytest -q" />'
                if self.mode != "plan"
                else ""
            )
            tools_doc = (
                "Call the provided functions directly.\n\n"
                if native
                else "Invoke tools directly using these exact XML tags (not JSON tool calls):\n"
                f"{read_only_tools_doc}{write_tools_doc}\n\n"
            )
            sys_prompt = (
                f"{INTRO}\n\n"
                f"{environment_block(self.workdir, self.session_id)}\n\n"
                f"Mode: {self.mode} — {mode_note}\n\n"
                f"{tools_doc}"
                "Rules:\n"
                "- Independent tool calls go in one response.\n"
                "- Follow the style of the surrounding code. Add no comments to code unless the user asks for them.\n"
                "- Changes you did not make may be the user's work: look before you delete or overwrite them.\n"
                "- Use `ask` when a decision belongs to the user."
            )
            self._cached_base_prompt = (cache_key, sys_prompt)
        if self.pinned_files:
            pinned_blocks = [
                f"### Pinned file: {rel}\n```\n{content}\n```"
                for rel, content in self.pinned_files.items()
            ]
            sys_prompt = sys_prompt + "\n\n## Pinned Context Files\n" + "\n\n".join(pinned_blocks)
        if not self.messages or self.messages[0].get("role") != "system":
            self.messages.insert(0, {"role": "system", "content": sys_prompt})
        else:
            self.messages[0] = {"role": "system", "content": sys_prompt}

    def _resume_latest(self) -> bool:
        try:
            sessions = self.session_manager.list_sessions(current_dir=self.workdir)
        except Exception:
            sessions = []
        if not sessions:
            return False
        latest = self.session_manager.load_session(sessions[0]["id"])
        if latest and isinstance(latest.get("messages"), list):
            self.session_id = latest["id"]
            self.ctx.session_id = self.session_id
            self.messages = [
                m for m in latest["messages"]
                if isinstance(m, dict) and m.get("role") in ("system", "user", "assistant", "tool")
            ]
            return True
        return False

    def resolve_effective_model(self) -> Tuple[str, str, str]:
        """Return (effective_provider, effective_model, display_label)."""
        if self.provider == "orchestrator":
            preset = self.settings.get_orchestrator_preset(self.model)
            if preset:
                p_prov = str(preset.get("planner_provider") or "openrouter")
                p_mod = str(preset.get("planner_model") or "")
                p_name = str(preset.get("name") or "Orchestrator")
                return p_prov, p_mod, p_name
        info = PROVIDERS_CATALOG.get(self.provider)
        prov_name = info.name if info else self.provider
        disp = clean_model_name(self.model) if self.model else prov_name
        return self.provider, self.model, disp

    def cycle_mode(self) -> str:
        order = ["auto", "plan", "code"]
        nxt = order[(order.index(self.mode) + 1) % len(order)] if self.mode in order else "auto"
        self.set_mode(nxt)
        return nxt

    def set_mode(self, mode: str) -> None:
        m = str(mode or "auto").lower()
        if m not in ("auto", "plan", "code"):
            return
        self.mode = m
        self.ctx.mode = m
        self.settings.config.setdefault("agent", {})["mode"] = m
        self.settings.save_config()
        self._ensure_system_prompt()

    def change_workdir(self, raw_path: str) -> Tuple[bool, str]:
        """Change active working directory (matching CMDAI CODE TUI /cd)."""
        target = str(raw_path or "").strip()
        if not target:
            return False, f"{_format_short_dir(self.workdir)} (usage: /cd <path>)"
        if (target.startswith('"') and target.endswith('"')) or (target.startswith("'") and target.endswith("'")):
            target = target[1:-1].strip()
        target = normalize_separators(target)
        target = os.path.expandvars(os.path.expanduser(target))
        new_path = os.path.abspath(target if os.path.isabs(target) else os.path.join(self.workdir, target))
        if not os.path.exists(new_path):
            return False, f"no such directory: {target}"
        if not os.path.isdir(new_path):
            return False, f"not a directory: {target}"

        self.workdir = new_path
        try:
            os.chdir(new_path)
        except Exception:
            pass
        self.session_manager = SessionManager(project_dir=self.workdir)
        self.checkpoint_manager = CheckpointManager(self.workdir)
        self.ctx.workdir = self.workdir
        self.ctx.current_cwd = self.workdir
        if hasattr(self.runner, "workdir"):
            self.runner.workdir = self.workdir
        self._cached_base_prompt = ("", "")
        self._ensure_system_prompt()
        return True, f"cd → {_format_short_dir(self.workdir)}"

    def apply_selected_model(self, provider_id: str, model_id: str) -> None:
        """Apply model selection and persist default_provider/default_model + recent list."""
        pid = str(provider_id or "").strip()
        mid = str(model_id or "").strip()
        if not pid or not mid:
            return
        self.provider = pid
        self.model = mid
        self.settings.config["default_provider"] = pid
        self.settings.config["default_model"] = mid

        prefs = self.settings.config.setdefault("model_selector", {})
        if isinstance(prefs, dict):
            recent = prefs.get("recent")
            recent_list = list(recent) if isinstance(recent, list) else []
            key = f"{pid}::{mid}"
            recent_list = [key] + [x for x in recent_list if str(x).strip() != key]
            prefs["recent"] = recent_list[:10]

        self.settings.save_config()

        eff_prov, eff_mod, _ = self.resolve_effective_model()
        cap = get_model_capability(eff_mod, eff_prov)
        levels = cycle_order(cap.levels) if (cap and cap.thinking) else []
        if not levels:
            self.thinking_level = ""
        elif self.thinking_level and normalize_level(self.thinking_level) not in levels:
            self.thinking_level = cap.default_level if cap and cap.default_level in levels else levels[0]

    def set_thinking_level(self, level: str) -> str:
        raw = str(level or "").strip().lower()
        if raw in ("off", "none"):
            lvl = ""
        else:
            lvl = normalize_level(raw)
            if not lvl:
                return self.thinking_level
        self.thinking_level = lvl
        self.settings.config.setdefault("generation", {})["reasoning_level"] = lvl
        self.settings.save_config()
        return self.thinking_level

    def cycle_thinking_level(self) -> str:
        eff_prov, eff_mod, _ = self.resolve_effective_model()
        cap = get_model_capability(eff_mod, eff_prov)
        levels = cycle_order(cap.levels) if (cap and cap.thinking) else []
        if not levels:
            self.thinking_level = ""
            return ""
        cur = normalize_level(self.thinking_level)
        if cur not in levels:
            nxt = levels[0]
        else:
            idx = levels.index(cur)
            nxt = levels[(idx + 1) % len(levels)]
        return self.set_thinking_level(nxt)

    def pin_file(self, path: str) -> Tuple[bool, str]:
        """Pin a workspace file into agent context."""
        rel_clean = str(path or "").strip()
        if not rel_clean:
            return False, "Usage: /add <file>"
        try:
            full = self.ctx.resolve_path(rel_clean)
        except ValueError as exc:
            return False, str(exc)
        if not os.path.isfile(full):
            return False, f"File not found: {rel_clean}"
        if os.path.getsize(full) > 120_000:
            return False, f"File too large (>120 KB): {rel_clean}"
        rel = os.path.relpath(full, self.workdir).replace("\\", "/")
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            self.pinned_files[rel] = f.read()
        self._ensure_system_prompt()
        return True, rel

    def drop_file(self, target: str = "") -> str:
        """Unpin one file or all pinned files."""
        t = str(target or "").strip()
        if not self.pinned_files:
            return "No pinned files."
        if not t or t.lower() == "all":
            cnt = len(self.pinned_files)
            self.pinned_files.clear()
            self._ensure_system_prompt()
            return f"Unpinned {cnt} file(s)."
        norm = t.replace("\\", "/")
        if norm in self.pinned_files:
            del self.pinned_files[norm]
            self._ensure_system_prompt()
            return f"Unpinned: {norm}"
        return f"Not pinned: {t}"

    def save_current_session(self, title: str = "") -> None:
        """Persist current tiny session messages to SessionManager."""
        if len(self.messages) <= 1:
            return
        last_user = ""
        for m in reversed(self.messages):
            if m.get("role") == "user":
                last_user = str(m.get("content") or "")
                break
        eff_prov, eff_mod, _ = self.resolve_effective_model()
        self.session_manager.save_session(
            session_id=self.session_id,
            messages=self.messages,
            model_id=eff_mod or eff_prov,
            title=title or clean_title_from_prompt(last_user or "Tiny session"),
            workdir=self.workdir,
            agent_mode=self.mode,
        )

    def summarize_history(
        self,
        *,
        completion_fn: Optional[Callable[[str, str, List[Dict[str, Any]]], Tuple[str, str]]] = None,
        focus: str = "",
    ) -> Tuple[int, int, bool]:
        """Summarize older conversation turns using TUI's compaction pipeline."""
        sys_msg = self.messages[0] if self.messages and self.messages[0].get("role") == "system" else None
        body = self.messages[1:] if sys_msg else list(self.messages)
        before_cnt = len(body)
        if before_cnt <= 4:
            return before_cnt, before_cnt, False

        lang = detect_conversation_language(body)
        raw_summary = ""
        used_llm = False
        eff_prov, eff_mod, _ = self.resolve_effective_model()
        api_key = self.settings.get_api_key(eff_prov) or ""

        if completion_fn is not None or api_key or eff_prov in ("local_gguf", "localllmapi", "ollama", "lmstudio", "vllm", "openrouter"):
            try:
                payload = build_summarization_payload(body, max_budget_tokens=2500, focus=focus)
                resp_text, _think, _usage = call_model_step(
                    eff_prov,
                    eff_mod,
                    payload,
                    api_key=api_key,
                    gen_params={"max_tokens": 768, "temperature": 0.2},
                    completion_fn=completion_fn,
                )
                if resp_text and not is_summarization_error_text(resp_text):
                    raw_summary = resp_text.strip()
                    used_llm = True
            except Exception:
                raw_summary = ""

        if not raw_summary:
            snippets: List[str] = []
            for m in body[:-2]:
                role = str(m.get("role") or "")
                if role not in ("user", "assistant"):
                    continue
                txt = " ".join(str(m.get("content") or "").split())
                if txt:
                    snippets.append(f"- {role}: {txt[:140]}")
            raw_summary = "\n".join(snippets[-10:])

        handoff = format_compacted_handoff(raw_summary=raw_summary, lang=lang)
        keep_tail = body[-2:]
        rebuilt: List[Dict[str, Any]] = []
        if sys_msg:
            rebuilt.append(sys_msg)
        rebuilt.append({"role": "user", "content": handoff})
        rebuilt.extend(keep_tail)
        self.messages = rebuilt
        self.save_current_session()
        after_cnt = len(rebuilt) - (1 if sys_msg else 0)
        return before_cnt, after_cnt, used_llm

    def compact_history(self) -> Tuple[int, int]:
        """Backward-compatible wrapper returning (before_cnt, after_cnt)."""
        b, a, _ = self.summarize_history()
        return b, a

    def _expand_at_mentions(self, prompt: str) -> str:
        mentions = re.findall(r"@([a-zA-Z0-9_\-./\\]+)", prompt)
        if not mentions:
            return prompt
        blocks: List[str] = []
        seen = set()
        for rel in mentions[:6]:
            if rel in seen:
                continue
            seen.add(rel)
            try:
                full = self.ctx.resolve_path(rel)
                if os.path.isfile(full) and os.path.getsize(full) <= 120_000:
                    with open(full, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    blocks.append(f"[Attached file: {rel}]\n```\n{content}\n```")
            except Exception:
                continue
        if not blocks:
            return prompt
        return prompt + "\n\n" + "\n\n".join(blocks)

    def set_notice(self, text: str, duration: float = 3.5) -> None:
        """Store a transient notice for the bottom status bar (never printed to scrollback)."""
        self._notice_text = str(text or "").strip()
        self._notice_until = time.time() + max(0.5, float(duration)) if self._notice_text else 0.0

    def get_active_notice(self) -> str:
        """Return active transient notice if not expired, else clear and return empty."""
        if not self._notice_text:
            return ""
        if time.time() >= self._notice_until:
            self._notice_text = ""
            self._notice_until = 0.0
            return ""
        return self._notice_text

    def run_turn(
        self,
        user_prompt: str,
        *,
        max_turns: int = 0,
        completion_fn: Optional[Callable[[str, str, List[Dict[str, Any]]], Tuple[str, str]]] = None,
        on_live_stream: Optional[Callable[[str], None]] = None,
        on_live_tool: Optional[Callable[[Optional[Tuple[str, str, float]]], None]] = None,
        on_live_thinking: Optional[Callable[[bool], None]] = None,
        on_approve_tool: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
        emit_scrollback: Optional[Callable[[Any], None]] = None,
    ) -> str:
        """Run a complete agent turn with streaming output, checkpointing, and tool execution.

        ``max_turns=0`` means no limit.
        """
        self.abort_requested = False
        self._ensure_system_prompt()
        if self.mode != "plan" and not is_unsafe_global_dir(self.workdir):
            try:
                cp = self.checkpoint_manager.create_checkpoint(user_prompt[:120])
                if cp.id:
                    self._last_checkpoint_id = cp.id
            except Exception:
                pass

        expanded = self._expand_at_mentions(user_prompt)
        self.messages.append({"role": "user", "content": expanded})

        eff_prov, eff_mod, disp_mod = self.resolve_effective_model()
        api_key = self.settings.get_api_key(eff_prov) or ""
        gen_params = dict(self.settings.config.get("generation") or {})
        gen_params["session_id"] = self.session_id
        if self.thinking_level:
            gen_params["reasoning_level"] = self.thinking_level
        native_tools = (
            get_native_tool_schemas(mode=self.mode, profile="tiny")
            if eff_prov not in ("local_gguf", "localllmapi")
            else None
        )

        final_text = ""
        started_at = time.time()
        step_records: List[Dict[str, Any]] = []
        tools_run = 0
        consecutive_intent_nudges = 0
        empty_recovery_nudges = 0
        live_mode = on_live_stream is not None and emit_scrollback is not None
        final_committed = False
        turn_scrollback_emitted = False
        api_error_aborted = False
        auto_tests = AutoTests(
            self.workdir, self.settings.config, lambda: self.abort_requested,
            on_start=lambda cmd: _on_tool_start("command", str({"cmd": cmd})),
            on_finish=lambda cmd, res: _on_tool_finish("command", str({"cmd": cmd}), res),
            may_run=lambda cmd: self.runner.may_run_command(cmd, ask=False) and (
                self.mode != "code" or on_approve_tool is None or on_approve_tool("command", {"cmd": cmd})),
        )
        step_limit = max_turns
        last_step_mark, same_steps = "", 0

        for _step in itertools.count():
            if self.abort_requested:
                break
            if step_limit and _step >= max_turns:
                # Failing tests are always handed back, so they lift the step limit.
                feedback = auto_tests.finish()
                if not feedback:
                    break
                self.messages.append({"role": "user", "content": feedback})
                max_turns += step_limit

            buf: List[str] = []
            emitted_len = 0
            in_tool = False
            printed_header = False
            pre_tool_emitted = False
            thinking_active = False
            thinking_started_at: Optional[float] = None
            thinking_emitted = False
            think_chunks: List[str] = []
            stream_tool_start: Optional[float] = None
            tool_start_times: Dict[str, float] = {}
            streamed_lines_committed = 0
            prose_block_started = False

            def _commit_completed_lines(visible: str, *, flush_all: bool = False) -> None:
                nonlocal streamed_lines_committed, prose_block_started, turn_scrollback_emitted
                if not live_mode:
                    return
                if not prose_block_started and visible.strip():
                    prose_block_started = True
                    emit_scrollback("")  # type: ignore[misc]
                    turn_scrollback_emitted = True
                while True:
                    nl_pos = visible.find("\n", streamed_lines_committed)
                    if nl_pos == -1:
                        break
                    ln = visible[streamed_lines_committed:nl_pos]
                    if prose_block_started:
                        emit_scrollback(Padding(Text(ln), (0, 0, 0, 2)))  # type: ignore[misc]
                    streamed_lines_committed = nl_pos + 1
                if flush_all:
                    rem = visible[streamed_lines_committed:]
                    if rem and prose_block_started:
                        emit_scrollback(Padding(Text(rem), (0, 0, 0, 2)))  # type: ignore[misc]
                    streamed_lines_committed = len(visible)
                    on_live_stream("")  # type: ignore[misc]
                else:
                    on_live_stream(visible[streamed_lines_committed:])  # type: ignore[misc]

            def _finish_thinking_block() -> None:
                nonlocal thinking_active, thinking_started_at, thinking_emitted, turn_scrollback_emitted
                if not thinking_active and thinking_started_at is None:
                    return
                elapsed_think = max(0.1, time.time() - (thinking_started_at or time.time()))
                thinking_active = False
                thinking_started_at = None
                if live_mode and on_live_thinking is not None:
                    on_live_thinking(False)
                if live_mode and not thinking_emitted:
                    thinking_emitted = True
                    need_nl = not turn_scrollback_emitted
                    entry: Dict[str, Any] = {
                        "kind": "thinking",
                        "name": "Thinking",
                        "display_name": "Thinking",
                        "summary": f"Thought for {elapsed_think:.1f}s",
                        "elapsed_s": elapsed_think,
                        "ok": True,
                        "body": "".join(think_chunks).strip(),
                        "expanded": self.tools_expanded,
                    }
                    self.tool_log.append(entry)
                    self.transcript_events.append({
                        "kind": "thinking",
                        "entry": entry,
                        "leading_nl": need_nl,
                    })
                    if need_nl:
                        emit_scrollback("")  # type: ignore[misc]
                    emit_scrollback(
                        _build_thinking_renderable(
                            elapsed_think,
                            entry["body"],
                            is_expanded=bool(entry["expanded"]),
                        )
                    )  # type: ignore[misc]
                    turn_scrollback_emitted = True

            def _on_thinking(t_tok: str) -> None:
                nonlocal thinking_active, thinking_started_at
                if t_tok:
                    think_chunks.append(t_tok)
                if live_mode and on_live_thinking is not None and t_tok and not thinking_active:
                    thinking_active = True
                    if thinking_started_at is None:
                        thinking_started_at = time.time()
                    on_live_thinking(True)

            def _on_token(tok: str) -> None:
                nonlocal emitted_len, in_tool, printed_header, stream_tool_start, pre_tool_emitted
                buf.append(tok)
                joined = "".join(buf)
                if in_tool:
                    if live_mode and on_live_tool is not None:
                        info = _extract_live_tool_from_buffer(joined)
                        if info:
                            if stream_tool_start is None:
                                stream_tool_start = time.time()
                            on_live_tool((info[0], info[1], stream_tool_start))
                    return
                tool_markers = ("<tool:", "<|tool_call", "<tool_call")
                idx = -1
                for tm in tool_markers:
                    pos = joined.find(tm, emitted_len)
                    if pos != -1 and (idx == -1 or pos < idx):
                        idx = pos
                if idx != -1:
                    _finish_thinking_block()
                    in_tool = True
                    stream_tool_start = time.time()
                    if live_mode:
                        _commit_completed_lines(joined[:idx], flush_all=True)
                        if prose_block_started and not pre_tool_emitted:
                            pre_txt_done = _strip_xml_tool_calls_clean(joined[:idx]).strip()
                            if pre_txt_done:
                                self.transcript_events.append({"kind": "prose", "text": pre_txt_done, "pad": (1, 0, 1, 2)})
                                emit_scrollback("")  # type: ignore[misc]
                            pre_tool_emitted = True
                        if on_live_tool is not None:
                            info = _extract_live_tool_from_buffer(joined)
                            if info:
                                on_live_tool((info[0], info[1], stream_tool_start))
                        emitted_len = idx
                    else:
                        safe = joined[emitted_len:idx]
                        if safe:
                            if not printed_header:
                                self.console.print()
                                printed_header = True
                            self.console.file.write(safe)
                            self.console.file.flush()
                            emitted_len = idx
                    return
                hold = 0
                for tm in tool_markers:
                    for k in range(min(len(tm) - 1, len(joined) - emitted_len), hold, -1):
                        if tm.startswith(joined[-k:]):
                            hold = k
                            break
                safe_end = len(joined) - hold
                if safe_end > emitted_len:
                    _finish_thinking_block()
                    if live_mode:
                        _commit_completed_lines(joined[:safe_end])
                        emitted_len = safe_end
                    else:
                        if not printed_header:
                            self.console.print()
                            printed_header = True
                        self.console.file.write(joined[emitted_len:safe_end])
                        self.console.file.flush()
                        emitted_len = safe_end

            def _on_tool_start(name: str, args_str: str) -> None:
                t0 = time.time()
                tool_start_times[name] = t0
                if live_mode and on_live_tool is not None:
                    args_d = _parse_tool_args_dict(args_str)
                    tgt = _format_tool_target_summary(name, args_d)
                    on_live_tool((name, tgt, t0))

            def _on_tool_finish(name: str, args_str: str, res: Any) -> None:
                nonlocal tools_run, pre_tool_emitted, turn_scrollback_emitted
                tools_run += 1
                elapsed_s = max(0.0, time.time() - tool_start_times.pop(name, stream_tool_start or time.time()))
                if live_mode and on_live_tool is not None:
                    on_live_tool(None)
                renderable = _build_finished_tool_renderable(
                    name, args_str, res, elapsed_s, is_expanded=self.tools_expanded
                )
                if live_mode:
                    if not pre_tool_emitted:
                        pre_txt = _strip_xml_tool_calls_clean("".join(buf)).strip()
                        if pre_txt:
                            self.transcript_events.append({"kind": "prose", "text": pre_txt, "pad": (1, 0, 1, 2)})
                            emit_scrollback(Padding(Text(pre_txt), (1, 0, 1, 2)))  # type: ignore[misc]
                            turn_scrollback_emitted = True
                        pre_tool_emitted = True
                    if not turn_scrollback_emitted:
                        self.transcript_events.append({"kind": "blank"})
                        emit_scrollback("")  # type: ignore[misc]
                        turn_scrollback_emitted = True
                    args_dict = _parse_tool_args_dict(args_str)
                    ok_tool = bool(res.get("success", res.get("ok", True))) if isinstance(res, dict) else True
                    entry: Dict[str, Any] = {
                        "kind": "tool",
                        "name": name,
                        "display_name": "Command" if str(name).lower() in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh") else str(name or "Tool").capitalize(),
                        "args_str": args_str,
                        "summary": _format_tool_target_summary(name, args_dict, res),
                        "elapsed_s": elapsed_s,
                        "ok": ok_tool,
                        "res": res,
                        "body": _format_tool_expanded_body(name, args_dict, res),
                        "expanded": self.tools_expanded,
                    }
                    self.tool_log.append(entry)
                    self.transcript_events.append({"kind": "tool", "entry": entry})
                    on_live_stream("")  # type: ignore[misc]
                    emit_scrollback(renderable)  # type: ignore[misc]
                else:
                    self.console.print(renderable)

            resp_text, _think, step_usage = call_model_step(
                eff_prov,
                eff_mod,
                self.messages,
                api_key=api_key,
                gen_params=gen_params,
                native_tools=native_tools,
                on_token=_on_token,
                on_thinking=_on_thinking,
                is_aborted=lambda: self.abort_requested,
                completion_fn=completion_fn,
                on_tool_call=self.runner.early_tools(),
            )
            _finish_thinking_block()
            if live_mode and on_live_tool is not None:
                on_live_tool(None)
            if not live_mode and printed_header:
                self.console.print()

            if step_usage:
                step_records.append({
                    "provider": eff_prov,
                    "model": eff_mod,
                    "tokens_in": int(step_usage.get("prompt_tokens") or 0),
                    "tokens_out": int(step_usage.get("completion_tokens") or 0),
                    "tokens_cached": int(step_usage.get("cached_tokens") or 0),
                    "tokens_reasoning": int(step_usage.get("reasoning_tokens") or 0),
                })

            tool_calls = self.runner.parse_xml_tool_calls(resp_text)
            clean_text = _strip_xml_tool_calls_clean(resp_text).strip()

            if not tool_calls and not clean_text and not self.abort_requested:
                if _think and self.runner:
                    think_tcs = self.runner.parse_xml_tool_calls(_think)
                    if think_tcs:
                        tool_calls = think_tcs
                        resp_text = _think

            if not tool_calls and not clean_text and not self.abort_requested:
                if (
                    empty_recovery_nudges < 2
                    and (not step_limit or _step < max_turns - 1)
                    and (tools_run > 0 or (_think and str(_think).strip()))
                ):
                    empty_recovery_nudges += 1
                    if _think and str(_think).strip():
                        self.messages.append({
                            "role": "assistant",
                            "content": f"<think>\n{str(_think).strip()}\n</think>",
                        })
                    self.messages.append({
                        "role": "user",
                        "content": (
                            EMPTY_AFTER_TOOLS if tools_run > 0 else EMPTY_AFTER_THINKING
                        ),
                    })
                    continue

            if tool_calls or clean_text:
                empty_recovery_nudges = 0

            if not tool_calls and clean_text.startswith(("⚠ API Error", "Error:", "Provider error:", "Unknown provider:")):
                api_error_aborted = True
                if self.messages and self.messages[-1].get("role") == "user":
                    self.messages.pop()
                err_body = clean_text.lstrip("⚠").strip()
                err_line = Text.from_markup(f"\n  [bold #f85149]●  {escape_markup(err_body)}[/]\n")
                if live_mode:
                    self.transcript_events.append({"kind": "error", "text": err_body})
                    emit_scrollback(err_line)  # type: ignore[misc]
                else:
                    self.console.print(err_line)
                return ""

            if clean_text:
                final_text = clean_text
                if not live_mode and not printed_header and not tool_calls:
                    self.console.print(f"\n  {clean_text}")

            if not tool_calls:
                if (
                    not self.abort_requested
                    and consecutive_intent_nudges < 2
                    and (not step_limit or _step < max_turns - 1)
                    and is_premature_intent_stop(
                        clean_text,
                        user_prompt,
                        turn=_step + 1,
                        tools_ran_this_turn=tools_run,
                    )
                ):
                    consecutive_intent_nudges += 1
                    self.messages.append({"role": "assistant", "content": resp_text})
                    self.messages.append({
                        "role": "user",
                        "content": (
                            ONLY_ANNOUNCED
                        ),
                    })
                    continue
                self.messages.append({"role": "assistant", "content": resp_text})
                if live_mode and clean_text:
                    if prose_block_started:
                        clean_full = _strip_xml_tool_calls_clean("".join(buf))
                        _commit_completed_lines(clean_full, flush_all=True)
                        self.transcript_events.append({"kind": "prose", "text": clean_text, "pad": (1, 0, 0, 2)})
                        final_committed = True
                    elif not pre_tool_emitted:
                        self.transcript_events.append({"kind": "prose", "text": clean_text, "pad": (1, 0, 0, 2)})
                        emit_scrollback(Padding(Text(clean_text), (1, 0, 0, 2)))  # type: ignore[misc]
                        final_committed = True
                feedback = auto_tests.finish()
                if feedback:
                    self.messages.append({"role": "user", "content": feedback})
                    max_turns = _step + 1 + step_limit
                    final_committed = False
                    continue
                break
            consecutive_intent_nudges = 0
            auto_tests.before_tools(tool_calls)

            tool_results = execute_tool_batch(
                self.runner,
                tool_calls,
                ctx=self.ctx,
                on_tool_start=_on_tool_start,
                on_tool_finish=_on_tool_finish,
                ask=False,
                is_aborted=lambda: self.abort_requested,
                approve_fn=(on_approve_tool if self.mode == "code" else None),
            )
            append_tool_turn_messages(
                self.messages,
                resp_text,
                step_usage.get("native_tool_calls"),
                tool_results,
                strip_fn=_strip_xml_tool_calls_clean,
                format_fn=self.runner.format_tool_result_for_llm,
            )
            # The same calls with the same results: nothing moves any more.
            step_mark = _turn_signature(tool_results)
            same_steps = same_steps + 1 if step_mark == last_step_mark else 1
            last_step_mark = step_mark
            if same_steps == _STALL_NUDGE:
                self.messages.append({"role": "user", "content": f"[System: {REPEATED_CALL_STOP}]"})
            elif same_steps >= _STALL_STOP:
                self.console.print("\n  [dim]Stopped: the agent kept repeating the same step.[/]")
                break

        if api_error_aborted:
            return ""

        elapsed = max(0.1, time.time() - started_at)
        footer_line = f"\n  [dim]{escape_markup(disp_mod)} · {self.mode} · {elapsed:.1f}s[/]\n"
        if live_mode:
            if final_text and not final_committed:
                self.transcript_events.append({"kind": "prose", "text": final_text, "pad": (1, 0, 0, 2)})
                emit_scrollback(Padding(Text(final_text), (1, 0, 0, 2)))  # type: ignore[misc]
            if auto_tests.summary:
                self.transcript_events.append({"kind": "prose", "text": auto_tests.summary, "pad": (1, 0, 0, 2)})
                emit_scrollback(Padding(Text(auto_tests.summary), (1, 0, 0, 2)))  # type: ignore[misc]
            self.transcript_events.append({
                "kind": "footer",
                "disp_mod": disp_mod,
                "mode": self.mode,
                "elapsed": elapsed,
            })
            emit_scrollback(footer_line)  # type: ignore[misc]
        else:
            if auto_tests.summary:
                self.console.print(f"\n  {auto_tests.summary}", markup=False)
            self.console.print(footer_line)

        self.session_manager.save_session(
            session_id=self.session_id,
            messages=self.messages,
            model_id=eff_mod or eff_prov,
            title=clean_title_from_prompt(user_prompt),
            workdir=self.workdir,
            agent_mode=self.mode,
        )
        if step_records:
            try:
                record_turn_usage(
                    sessions_dir=self.session_manager.repo_sessions_dir,
                    session_id=self.session_id,
                    step_records=step_records,
                    tools_run=tools_run,
                    messages_count=2,
                    duration_secs=elapsed,
                    session_title=clean_title_from_prompt(user_prompt),
                )
            except Exception:
                pass

        return final_text


def _print_header(console: Console, workdir: str) -> None:
    ver = get_display_version() or "v1.0.0"
    if not ver.lower().startswith("v"):
        ver = f"v{ver}"
    short_dir = _format_short_dir(workdir)
    console.print()
    console.print(f"  [#58a6ff]⌬[/]  [bold white]CMDAI[/] [bold #8b949e]CODE[/]  [dim]{ver} · {short_dir}[/]")
    console.print()


def _handle_slash_command(
    raw: str,
    sess: TinySession,
    console: Console,
    *,
    workspace_files_fn: Optional[Callable[[], List[str]]] = None,
    defer_async: bool = False,
    pt_input: Any = None,
    pt_output: Any = None,
) -> str:
    """Execute inline agent slash command. Returns 'continue', 'exit', 'full', or 'verify::<cmd>'."""
    parts = raw.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/exit", "/quit", "/q"):
        return "exit"
    if cmd == "/full":
        sess.save_current_session()
        return "full"
    if cmd == "/clear":
        sess.transcript_events.clear()
        sess.tool_log.clear()
        console.clear()
        _print_header(console, sess.workdir)
        return "continue"
    if cmd == "/cd":
        ok, msg = sess.change_workdir(arg)
        sess.set_notice(msg)
        return "continue"
    if cmd == "/help":
        view_help_inline(TINY_COMMANDS, pt_input=pt_input, pt_output=pt_output)
        return "continue"

    if cmd == "/mode":
        chosen = arg.lower()
        if chosen in ("auto", "plan", "code"):
            sess.set_mode(chosen)
        else:
            picked = pick_mode_inline(sess, pt_input=pt_input, pt_output=pt_output)
            if picked:
                sess.set_mode(picked)
        return "continue"

    if cmd == "/thinking":
        if arg:
            low_arg = arg.lower()
            if low_arg in ("off", "none") or normalize_level(low_arg):
                sess.set_thinking_level(low_arg)
            else:
                sess.set_notice(f"unknown thinking level '{arg}'")
            return "continue"
        picked, non_reason_name = pick_thinking_inline(sess, pt_input=pt_input, pt_output=pt_output)
        if non_reason_name:
            sess.set_notice(f"{non_reason_name} does not reason")
        elif picked:
            sess.set_thinking_level(picked)
        return "continue"

    if cmd in ("/models", "/model"):
        if "::" in arg or ":" in arg:
            sep = "::" if "::" in arg else ":"
            p_id, m_id = arg.split(sep, 1)
            sess.apply_selected_model(p_id.strip(), m_id.strip())
            return "continue"
        picked = pick_model_inline(sess, pt_input=pt_input, pt_output=pt_output)
        if picked:
            sess.apply_selected_model(picked["provider_id"], picked["model_id"])
        return "continue"

    if cmd == "/add":
        target = arg
        if not target:
            ws_files = workspace_files_fn() if workspace_files_fn else _list_workspace_files(sess.workdir, limit=2500)
            if not ws_files:
                sess.set_notice("no workspace files found")
                return "continue"
            picked = pick_file_inline(sess, ws_files, pt_input=pt_input, pt_output=pt_output)
            if not picked:
                return "continue"
            target = picked
        ok, msg = sess.pin_file(target)
        if not ok:
            sess.set_notice(msg)
        return "continue"

    if cmd == "/drop":
        if not sess.pinned_files:
            sess.set_notice("no pinned files")
            return "continue"
        target = arg
        if not target:
            picked = pick_drop_inline(sess, pt_input=pt_input, pt_output=pt_output)
            if not picked:
                return "continue"
            target = picked
        msg = sess.drop_file(target)
        if msg.startswith("Not pinned:"):
            sess.set_notice(msg)
        return "continue"

    if cmd == "/summarize":
        before_c, after_c, used_llm = sess.summarize_history(focus=arg)
        if before_c == after_c:
            sess.set_notice(f"short session ({before_c} msgs)")
        else:
            kind_lbl = "LLM" if used_llm else "condensed"
            sess.set_notice(f"summarized ({kind_lbl}): {before_c} → {after_c}")
        return "continue"

    if cmd in ("/revert", "/undo", "/checkpoints"):
        if arg:
            target_id = arg
        else:
            cps = sess.checkpoint_manager.list_checkpoints()
            if not cps:
                sess.set_notice("no checkpoints")
                return "continue"
            target_id = pick_checkpoint_inline(sess, pt_input=pt_input, pt_output=pt_output) or ""
            if not target_id:
                return "continue"
        if sess.checkpoint_manager.revert_checkpoint(target_id):
            sess.set_notice("reverted snapshot")
        else:
            sess.set_notice("revert failed")
        return "continue"

    if cmd == "/diff":
        cnt = view_diff_inline(sess, target_file=arg, pt_input=pt_input, pt_output=pt_output)
        if cnt == 0:
            sess.set_notice("working tree clean")
        return "continue"

    if cmd == "/verify":
        target_cmd = arg
        if not target_cmd:
            picked = pick_verify_inline(sess, pt_input=pt_input, pt_output=pt_output)
            if not picked:
                return "continue"
            target_cmd = picked
        if defer_async:
            return f"verify::{target_cmd}"
        disp_cmd = "syntax-scan" if target_cmd == "__syntax_scan__" else target_cmd
        console.print(f"  [#58a6ff]⌬[/] [dim]Running {disp_cmd}...[/]")
        res = run_verify_command(sess.workdir, target_cmd, timeout=60)
        ok = bool(res.get("passed"))
        badge = "[#3fb950]✓ passed[/]" if ok else "[#f85149]✖ failed[/]"
        console.print(f"  {badge} [dim]({disp_cmd})[/]\n")
        if not ok and res.get("output"):
            tail = "\n".join(str(res["output"]).splitlines()[-12:])
            console.print(f"[dim]{tail}[/]\n")
        return "continue"

    sess.set_notice(f"unknown command {cmd}")
    return "continue"


_MODAL_COMMANDS = frozenset({
    "/models",
    "/model",
    "/mode",
    "/thinking",
    "/add",
    "/drop",
    "/diff",
    "/revert",
    "/undo",
    "/checkpoints",
    "/verify",
    "/help",
    "/full",
    "/exit",
    "/quit",
    "/q",
})


def _build_inline_app(
    sess: TinySession,
    history: InMemoryHistory,
    workspace_files_fn: Callable[[], List[str]],
    *,
    initial_task: Optional[Tuple[str, str]] = None,
    completion_fn: Optional[Callable[[str, str, List[Dict[str, Any]]], Tuple[str, str]]] = None,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Application:
    """Create the persistent bottom input & live streaming prompt_toolkit Application."""
    state: Dict[str, Any] = {"sel": 0}
    turn_state: Dict[str, Any] = {
        "busy": False,
        "phase": "",
        "is_thinking": False,
        "thinking_start": 0.0,
        "stream_text": "",
        "active_tool": None,
        "approval": None,
        "question": None,
        "spin_idx": 0,
    }
    buf = Buffer(history=history, multiline=False)
    app_holder: Dict[str, Application] = {}

    def _matches() -> Tuple[str, int, List[Tuple[str, str]]]:
        if turn_state["busy"]:
            return ("", 0, [])
        return _get_inline_matches(buf.document.text_before_cursor, workspace_files_fn())

    def _has_dropdown() -> bool:
        _, _, items = _matches()
        return bool(items)

    def _on_text_changed(_b) -> None:
        state["sel"] = 0

    buf.on_text_changed += _on_text_changed

    def _emit_scrollback(loop: asyncio.AbstractEventLoop, markup: str) -> None:
        app = app_holder.get("app")
        if app is None or not app.is_running:
            return

        def _do() -> None:
            sess.console.print(markup)

        try:
            loop.call_soon_threadsafe(lambda: run_in_terminal(_do, in_executor=False))
        except Exception:
            pass

    def _finish_worker(loop: asyncio.AbstractEventLoop) -> None:
        app = app_holder.get("app")
        if app is None:
            return

        def _done() -> None:
            turn_state["busy"] = False
            turn_state["phase"] = ""
            turn_state["is_thinking"] = False
            turn_state["thinking_start"] = 0.0
            turn_state["stream_text"] = ""
            turn_state["active_tool"] = None
            turn_state["approval"] = None
            if app.is_running:
                app.invalidate()

        try:
            loop.call_soon_threadsafe(_done)
        except Exception:
            pass

    def _start_chat_turn(prompt_text: str) -> None:
        app = app_holder.get("app")
        if app is None or turn_state["busy"]:
            return
        loop = asyncio.get_running_loop()
        turn_state["busy"] = True
        turn_state["phase"] = ""
        turn_state["is_thinking"] = False
        turn_state["thinking_start"] = 0.0
        turn_state["stream_text"] = ""
        turn_state["active_tool"] = None
        turn_state["approval"] = None
        sess.transcript_events.append({"kind": "user", "text": prompt_text})
        _emit_scrollback(loop, f"  [bold #58a6ff]›[/] [bold white]{escape_markup(prompt_text)}[/]")
        app.invalidate()

        def _on_live_stream(txt: str) -> None:
            turn_state["stream_text"] = txt
            if app.is_running:
                try:
                    loop.call_soon_threadsafe(app.invalidate)
                except Exception:
                    pass

        def _on_live_tool(info: Optional[Tuple[str, str, float]]) -> None:
            turn_state["active_tool"] = info
            if app.is_running:
                try:
                    loop.call_soon_threadsafe(app.invalidate)
                except Exception:
                    pass

        def _on_live_thinking(flag: bool) -> None:
            is_t = bool(flag)
            turn_state["is_thinking"] = is_t
            if is_t:
                if not turn_state.get("thinking_start"):
                    turn_state["thinking_start"] = time.time()
            else:
                turn_state["thinking_start"] = 0.0
            if app.is_running:
                try:
                    loop.call_soon_threadsafe(app.invalidate)
                except Exception:
                    pass

        def _on_approve_tool(t_name: str, t_args: Dict[str, Any]) -> bool:
            if sess.mode != "code":
                return True
            tl = str(t_name or "").lower()
            is_cmd = tl in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh")
            disp = "Command" if is_cmd else str(t_name or "Tool").capitalize()
            tgt = _format_tool_target_summary(t_name, t_args)
            detail = ""
            if is_cmd:
                if tgt:
                    detail = f"$ {tgt}"
                    tgt = ""
            elif tl == "edit":
                old_lines = [ln.strip() for ln in str(t_args.get("old") or "").splitlines() if ln.strip()]
                new_lines = [ln.strip() for ln in str(t_args.get("new") or "").splitlines() if ln.strip()]
                o_s = old_lines[0][:42] if old_lines else ""
                n_s = new_lines[0][:42] if new_lines else ""
                if o_s or n_s:
                    detail = f"- {o_s}  →  + {n_s}"
            elif tl == "multi_edit":
                cnt = len(t_args.get("edits") or []) if isinstance(t_args.get("edits"), list) else 0
                if cnt:
                    detail = f"{cnt} surgical edits"
            elif tl == "write":
                lns = len(str(t_args.get("content") or "").splitlines())
                detail = f"write {lns} lines"

            ev = threading.Event()
            turn_state["active_tool"] = None
            turn_state["approval"] = {
                "tool": disp,
                "target": tgt,
                "detail": detail,
                "sel": 0,
                "event": ev,
                "decision": "n",
            }
            if app.is_running:
                try:
                    loop.call_soon_threadsafe(app.invalidate)
                except Exception:
                    pass
            while not ev.wait(0.15):
                if sess.abort_requested or not app.is_running:
                    break
            appr_obj = turn_state.get("approval") or {}
            dec = str(appr_obj.get("decision") or "n")
            turn_state["approval"] = None
            if app.is_running:
                try:
                    loop.call_soon_threadsafe(app.invalidate)
                except Exception:
                    pass
            if dec == "a":
                sess.set_mode("auto")
                sess.set_notice("mode → auto")
                return True
            return dec == "y"

        def _on_ask(question: str, options: List[str]) -> str:
            ev = threading.Event()
            asked = {"text": question, "options": list(options or []), "event": ev, "answer": ""}
            turn_state["active_tool"] = None
            turn_state["question"] = asked
            try:
                loop.call_soon_threadsafe(app.invalidate)
                while not ev.wait(0.15):
                    if sess.abort_requested or not app.is_running:
                        break
            finally:
                turn_state["question"] = None
            _emit_scrollback(loop, f"  [bold]?[/] {escape_markup(question)}\n    [dim]{escape_markup(asked['answer'] or 'no answer')}[/]")
            return str(asked["answer"])

        def _worker() -> None:
            sess.runner.ask_handler = _on_ask
            try:
                sess.run_turn(
                    prompt_text,
                    completion_fn=completion_fn,
                    on_live_stream=_on_live_stream,
                    on_live_tool=_on_live_tool,
                    on_live_thinking=_on_live_thinking,
                    on_approve_tool=_on_approve_tool,
                    emit_scrollback=lambda m: _emit_scrollback(loop, m),
                )
            except Exception as exc:
                _emit_scrollback(loop, f"\n  [bold #f85149]Error:[/] {escape_markup(str(exc))}\n")
            finally:
                _finish_worker(loop)

        threading.Thread(target=_worker, daemon=True).start()

    def _start_verify_task(target_cmd: str) -> None:
        app = app_holder.get("app")
        if app is None or turn_state["busy"]:
            return
        loop = asyncio.get_running_loop()
        disp_cmd = "syntax-scan" if target_cmd == "__syntax_scan__" else target_cmd
        turn_state["busy"] = True
        turn_state["phase"] = f"Running {disp_cmd}…"
        turn_state["stream_text"] = ""
        app.invalidate()

        def _worker() -> None:
            try:
                res = run_verify_command(sess.workdir, target_cmd, timeout=60)
                ok = bool(res.get("passed"))
                badge = "[#3fb950]✓ passed[/]" if ok else "[#f85149]✖ failed[/]"
                _emit_scrollback(loop, f"  {badge} [dim]({escape_markup(disp_cmd)})[/]\n")
                if not ok and res.get("output"):
                    tail = "\n".join(str(res["output"]).splitlines()[-12:])
                    _emit_scrollback(loop, f"[dim]{escape_markup(tail)}[/]\n")
            except Exception as exc:
                _emit_scrollback(loop, f"  [#f85149]✖ failed[/] [dim]({escape_markup(str(exc))})[/]\n")
            finally:
                _finish_worker(loop)

        threading.Thread(target=_worker, daemon=True).start()

    def _start_summarize_task(focus: str = "") -> None:
        app = app_holder.get("app")
        if app is None or turn_state["busy"]:
            return
        loop = asyncio.get_running_loop()
        turn_state["busy"] = True
        turn_state["phase"] = "Summarizing context…"
        turn_state["stream_text"] = ""
        app.invalidate()

        def _worker() -> None:
            try:
                before_c, after_c, used_llm = sess.summarize_history(completion_fn=completion_fn, focus=focus)
                if before_c == after_c:
                    sess.set_notice(f"short session ({before_c} msgs)")
                else:
                    kind_lbl = "LLM" if used_llm else "condensed"
                    sess.set_notice(f"summarized ({kind_lbl}): {before_c} → {after_c}")
            except Exception as exc:
                sess.set_notice(f"summarize error: {exc}")
            finally:
                _finish_worker(loop)

        threading.Thread(target=_worker, daemon=True).start()

    def _has_live_turn() -> bool:
        if not turn_state["busy"]:
            return False
        return bool(
            turn_state.get("approval")
            or turn_state.get("question")
            or turn_state.get("active_tool")
            or str(turn_state.get("stream_text") or "").strip("\r\n")
            or turn_state.get("is_thinking")
            or turn_state.get("phase")
        )

    def _render_live_turn():
        if not turn_state["busy"]:
            return []
        appr = turn_state.get("approval")
        if appr:
            sel = max(0, min(2, int(appr.get("sel", 0))))
            frags_a: List[Tuple[str, str]] = [
                ("class:appr-bar", "  │  "),
                ("class:mode-plan", "Permission  "),
                ("class:appr-title", str(appr.get("tool") or "Tool")),
            ]
            if appr.get("target"):
                frags_a.append(("class:meta-think", f"  {appr['target']}"))
            if appr.get("detail"):
                frags_a.append(("", "\n"))
                frags_a.append(("class:appr-bar", "  │  "))
                frags_a.append(("class:appr-sub", str(appr["detail"])))
            frags_a.append(("", "\n"))
            frags_a.extend([
                ("class:appr-bar", "  │  "),
                ("class:appr-btn-yes" if sel == 0 else "class:appr-btn-dim", " Allow (y) "),
                ("", "  "),
                ("class:appr-btn-always" if sel == 1 else "class:appr-btn-dim", " Always · auto (a) "),
                ("", "  "),
                ("class:appr-btn-no" if sel == 2 else "class:appr-btn-dim", " Deny (n) "),
                ("class:meta-dim", "   ←→ · Enter"),
            ])
            return frags_a
        asked = turn_state.get("question")
        if asked:
            frags_q: List[Tuple[str, str]] = [
                ("class:appr-bar", "  │  "), ("class:mode-plan", "Question  "), ("class:appr-title", asked["text"]),
            ]
            for number, option in enumerate(asked["options"], 1):
                frags_q += [("", "\n"), ("class:appr-bar", "  │  "), ("class:appr-sub", f"{number}. {option}")]
            hint = "Type a number or your own answer · Enter" if asked["options"] else "Type your answer · Enter"
            frags_q += [("", "\n"), ("class:appr-bar", "  │  "), ("class:meta-dim", f"{hint} · Esc skips")]
            return frags_q
        active_tool = turn_state.get("active_tool")
        if active_tool:
            t_name, t_target, t_start = active_tool
            dot = ("●", "○")[turn_state["spin_idx"] % 2]
            tl = str(t_name or "").lower()
            if tl in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh"):
                disp_name = "Command"
            else:
                disp_name = str(t_name or "Tool").capitalize()
            elapsed_s = max(0.0, time.time() - float(t_start))
            frags: List[Tuple[str, str]] = [
                ("class:prompt", f"  {dot}  "),
                ("class:meta-model", disp_name),
            ]
            if elapsed_s >= 0.2:
                frags.append(("class:meta-think", f"  {elapsed_s:.1f}s"))
            if t_target:
                frags.append(("class:meta-dim", f" {t_target}"))
            return frags
        stxt = str(turn_state["stream_text"] or "").strip("\r\n")
        if stxt:
            lines = stxt.splitlines()[-28:]
            frags = []
            for idx, ln in enumerate(lines):
                frags.append(("class:meta-model", f"  {ln}"))
                if idx < len(lines) - 1:
                    frags.append(("", "\n"))
            return frags
        spin = ("⌬", "✻")[turn_state["spin_idx"] % 2]
        if turn_state.get("phase"):
            return [("class:prompt", f"  {spin}  "), ("class:meta-dim", str(turn_state["phase"]))]
        if turn_state.get("is_thinking"):
            t0 = float(turn_state.get("thinking_start") or 0.0)
            elapsed_t = max(0.0, time.time() - t0) if t0 > 0 else 0.0
            frags_t: List[Tuple[str, str]] = [
                ("class:prompt", f"  {spin}  "),
                ("class:meta-dim", "Thinking…"),
            ]
            if elapsed_t >= 0.5:
                frags_t.append(("class:meta-dim", f"  {elapsed_t:.1f}s"))
            return frags_t
        return []

    def _render_dropdown():
        _kind, _rlen, items = _matches()
        if not items:
            return []
        max_rows = 6
        sel = max(0, min(len(items) - 1, int(state["sel"])))
        state["sel"] = sel
        start = max(0, min(len(items) - max_rows, sel - max_rows + 1)) if len(items) > max_rows else 0
        window = items[start : start + max_rows]

        frags: List[Tuple[str, str]] = []
        for idx, (label, desc) in enumerate(window):
            real_idx = start + idx
            is_sel = real_idx == sel
            c_cls = "class:dd-sel-cmd" if is_sel else "class:dd-cmd"
            d_cls = "class:dd-sel-desc" if is_sel else "class:dd-desc"
            frags.append((c_cls, f"    {label:<12}"))
            frags.append((d_cls, f" {desc:<48}"))
            if idx < len(window) - 1:
                frags.append(("", "\n"))
        return frags

    def _render_meta():
        _eff_prov, _, disp_mod = sess.resolve_effective_model()
        m_cls = f"class:mode-{sess.mode}"
        if turn_state["busy"]:
            spin = ("⌬", "✻")[turn_state["spin_idx"] % 2]
            lead = ("class:prompt", f"  {spin}  ")
        else:
            lead = ("class:meta-dim", "  ⌬  ")
        frags: List[Tuple[str, str]] = [
            lead,
            ("class:meta-model", disp_mod),
            ("class:meta-dim", "  ·  "),
            (m_cls, sess.mode),
        ]
        if sess.thinking_level:
            frags.append(("class:meta-dim", "  ·  "))
            frags.append(("class:meta-think", sess.thinking_level))
        if sess.pinned_files:
            frags.append(("class:meta-dim", f"  ·  {len(sess.pinned_files)} pinned"))
        if turn_state["busy"]:
            frags.append(("class:meta-dim", "  ·  "))
            frags.append(("class:meta-think", "esc interrupt"))
        else:
            notice = sess.get_active_notice()
            if notice:
                frags.append(("class:meta-dim", "  ·  "))
                frags.append(("class:meta-think", notice))
            else:
                frags.append(("class:meta-dim", "  ·  shift+tab mode  ·  / commands"))
        return frags

    kb = KeyBindings()
    has_approval = Condition(lambda: bool(turn_state.get("approval")))

    def _resolve_approval(dec: str, event) -> None:
        appr = turn_state.get("approval")
        if not appr:
            return
        appr["decision"] = dec
        ev = appr.get("event")
        if ev is not None:
            ev.set()
        event.app.invalidate()

    @kb.add("y", filter=has_approval)
    @kb.add("Y", filter=has_approval)
    def _appr_yes(event) -> None:
        _resolve_approval("y", event)

    @kb.add("a", filter=has_approval)
    @kb.add("A", filter=has_approval)
    def _appr_always(event) -> None:
        _resolve_approval("a", event)

    @kb.add("n", filter=has_approval)
    @kb.add("N", filter=has_approval)
    def _appr_no(event) -> None:
        _resolve_approval("n", event)

    @kb.add("left", filter=has_approval)
    def _appr_left(event) -> None:
        appr = turn_state.get("approval")
        if appr:
            appr["sel"] = (int(appr.get("sel", 0)) - 1) % 3
            event.app.invalidate()

    @kb.add("right", filter=has_approval)
    @kb.add("tab", filter=has_approval)
    def _appr_right(event) -> None:
        appr = turn_state.get("approval")
        if appr:
            appr["sel"] = (int(appr.get("sel", 0)) + 1) % 3
            event.app.invalidate()

    @kb.add("s-tab")
    def _on_shift_tab(event) -> None:
        sess.cycle_mode()
        event.app.invalidate()

    @kb.add("c-t")
    def _on_ctrl_t(event) -> None:
        sess.cycle_thinking_level()
        event.app.invalidate()

    @kb.add("c-l")
    def _on_ctrl_l(event) -> None:
        if turn_state["busy"]:
            return
        sess.transcript_events.clear()
        sess.tool_log.clear()
        loop = asyncio.get_running_loop()

        def _do_clear() -> None:
            sess.console.clear()
            _print_header(sess.console, sess.workdir)

        loop.call_soon_threadsafe(lambda: run_in_terminal(_do_clear, in_executor=False))

    @kb.add("c-o")
    @kb.add("escape", "t")
    def _on_toggle_tools(event) -> None:
        if turn_state["busy"]:
            return
        new_exp = sess.toggle_all_tools()
        sess.set_notice("tools expanded" if new_exp else "tools collapsed")
        if sess.transcript_events:
            loop = asyncio.get_running_loop()
            loop.call_soon_threadsafe(lambda: run_in_terminal(sess.replay_transcript, in_executor=False))
        event.app.invalidate()

    @kb.add("up")
    def _on_up(event) -> None:
        _kind, _rlen, items = _matches()
        if items:
            state["sel"] = (int(state["sel"]) - 1) % len(items)
            event.app.invalidate()
        else:
            buf.history_backward()

    @kb.add("down")
    def _on_down(event) -> None:
        _kind, _rlen, items = _matches()
        if items:
            state["sel"] = (int(state["sel"]) + 1) % len(items)
            event.app.invalidate()
        else:
            buf.history_forward()

    @kb.add("tab")
    def _on_tab(event) -> None:
        kind, rlen, items = _matches()
        if items:
            sel = max(0, min(len(items) - 1, int(state["sel"])))
            chosen = items[sel][0]
            buf.delete_before_cursor(rlen)
            buf.insert_text(chosen + " ")
            state["sel"] = 0

    @kb.add("enter")
    def _on_enter(event) -> None:
        appr = turn_state.get("approval")
        if appr:
            sel = max(0, min(2, int(appr.get("sel", 0))))
            _resolve_approval(("y", "a", "n")[sel], event)
            return
        asked = turn_state.get("question")
        if asked:
            text = buf.text.strip()
            if not text:
                return
            buf.reset()
            options = asked["options"]
            asked["answer"] = options[int(text) - 1] if text.isdecimal() and 0 < int(text) <= len(options) else text
            asked["event"].set()
            event.app.invalidate()
            return
        if turn_state["busy"]:
            return
        kind, rlen, items = _matches()
        if items:
            sel = max(0, min(len(items) - 1, int(state["sel"])))
            chosen = items[sel][0]
            if kind == "cmd":
                buf.reset()
                if chosen == "/cd":
                    buf.insert_text("/cd ")
                    state["sel"] = 0
                elif chosen == "/summarize":
                    _start_summarize_task()
                else:
                    event.app.exit(result=chosen)
                return
            buf.delete_before_cursor(rlen)
            buf.insert_text(chosen + " ")
            state["sel"] = 0
            return

        text = buf.text.strip()
        if not text:
            return
        buf.append_to_history()
        buf.reset()

        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd_name = parts[0].lower()
            cmd_arg = parts[1].strip() if len(parts) > 1 else ""
            if cmd_name == "/clear":
                _on_ctrl_l(event)
                return
            if cmd_name == "/summarize":
                _start_summarize_task(cmd_arg)
                return
            if cmd_name == "/verify" and cmd_arg:
                _start_verify_task(cmd_arg)
                return
            if cmd_name in _MODAL_COMMANDS and not cmd_arg:
                event.app.exit(result=text)
                return
            if cmd_name in ("/models", "/model", "/diff", "/revert", "/undo", "/checkpoints", "/help", "/full", "/exit", "/quit", "/q"):
                event.app.exit(result=text)
                return
            _handle_slash_command(
                text,
                sess,
                sess.console,
                workspace_files_fn=workspace_files_fn,
                defer_async=True,
                pt_input=pt_input,
                pt_output=pt_output,
            )
            event.app.invalidate()
            return

        _start_chat_turn(text)

    @kb.add("escape")
    def _on_escape(event) -> None:
        if turn_state.get("approval"):
            _resolve_approval("n", event)
            return
        if turn_state.get("question"):
            turn_state["question"]["event"].set()
            event.app.invalidate()
            return
        if turn_state["busy"]:
            sess.abort_requested = True
            turn_state["phase"] = "Interrupting…"
            event.app.invalidate()
            return
        if buf.text:
            buf.reset()
            event.app.invalidate()

    @kb.add("c-c")
    def _on_ctrl_c(event) -> None:
        if turn_state["busy"]:
            sess.abort_requested = True
            turn_state["phase"] = "Interrupting…"
            event.app.invalidate()
            return
        event.app.exit(result=None)

    @kb.add("c-d")
    def _on_ctrl_d(event) -> None:
        if not turn_state["busy"] and not buf.text:
            event.app.exit(result=None)

    busy_top_spacer = ConditionalContainer(
        Window(height=1, char=" "),
        filter=Condition(lambda: bool(turn_state["busy"])),
    )

    live_turn_win = ConditionalContainer(
        HSplit([
            Window(
                content=FormattedTextControl(_render_live_turn),
                height=Dimension(min=1, max=5),
                wrap_lines=True,
                dont_extend_height=True,
            ),
            Window(height=1, char=" "),
        ]),
        filter=Condition(_has_live_turn),
    )

    input_win = Window(
        content=BufferControl(
            buffer=buf,
            input_processors=[
                BeforeInput([("class:prompt", "  › ")]),
                ConditionalProcessor(
                    AfterInput([("class:placeholder", "Type a message, / for commands, @ for files…")]),
                    Condition(lambda: not buf.text),
                ),
            ],
        ),
        height=Dimension(min=1, max=4),
        wrap_lines=True,
        dont_extend_height=True,
    )

    dropdown_win = ConditionalContainer(
        Window(
            content=FormattedTextControl(_render_dropdown),
            height=Dimension(min=1, max=6),
            dont_extend_height=True,
        ),
        filter=Condition(_has_dropdown),
    )

    spacer_win = Window(height=1, char=" ")
    meta_win = Window(content=FormattedTextControl(_render_meta), height=1, dont_extend_height=True)

    app = Application(
        layout=Layout(HSplit([busy_top_spacer, live_turn_win, input_win, dropdown_win, spacer_win, meta_win])),
        key_bindings=kb,
        style=_INLINE_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    app_holder["app"] = app
    setattr(app, "_tiny_turn_state", turn_state)

    async def _ticker() -> None:
        had_notice = False
        while app.is_running:
            await asyncio.sleep(0.25)
            if not app.is_running:
                break
            if turn_state["busy"]:
                turn_state["spin_idx"] = (int(turn_state["spin_idx"]) + 1) % 2
                app.invalidate()
            else:
                has_notice = bool(sess.get_active_notice())
                if had_notice and not has_notice:
                    app.invalidate()
                had_notice = has_notice

    def _on_pre_run() -> None:
        loop = asyncio.get_running_loop()
        loop.create_task(_ticker())
        if initial_task:
            t_kind, t_arg = initial_task
            if t_kind == "verify" and t_arg:
                _start_verify_task(t_arg)
            elif t_kind == "summarize":
                _start_summarize_task()

    app.pre_run_callables.append(_on_pre_run)
    return app


def run_tiny_cli(
    workdir: str = ".",
    provider: str = "",
    model: str = "",
    continue_session: bool = False,
) -> int:
    """Run the interactive inline `cmdai code --tiny` REPL with persistent bottom input."""
    console = Console(highlight=False)
    if not shell.find_bash():
        console.print(shell.MISSING_BASH, style="yellow", markup=False)
    sess = TinySession(
        workdir=workdir,
        provider=provider,
        model=model,
        continue_session=continue_session,
        console=console,
    )
    _print_header(console, sess.workdir)

    history = InMemoryHistory()
    cached_files: Dict[str, Any] = {"workdir": "", "items": [], "ts": 0.0}

    def _get_files() -> List[str]:
        now = time.time()
        if (
            cached_files["workdir"] != sess.workdir
            or not cached_files["items"]
            or (now - cached_files["ts"]) > 5.0
        ):
            cached_files["workdir"] = sess.workdir
            cached_files["items"] = _list_workspace_files(sess.workdir)
            cached_files["ts"] = now
        return cached_files["items"]

    launch_full = False
    pending_task: Optional[Tuple[str, str]] = None
    while True:
        app = _build_inline_app(sess, history, _get_files, initial_task=pending_task)
        pending_task = None
        raw = app.run()
        if raw is None:
            console.print()
            break

        text = str(raw).strip()
        if not text:
            continue

        if text.startswith("/"):
            action = _handle_slash_command(
                text,
                sess,
                console,
                workspace_files_fn=_get_files,
                defer_async=True,
            )
            if action == "exit":
                break
            if action == "full":
                launch_full = True
                break
            if action.startswith("verify::"):
                pending_task = ("verify", action.split("::", 1)[1])
            continue

    if launch_full:
        from ..tui.app import CMDAICodeTUI
        CMDAICodeTUI(workdir=sess.workdir, resume_session=sess.session_id).run()

    return 0
