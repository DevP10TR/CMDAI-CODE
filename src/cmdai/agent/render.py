import re
from typing import Any, Dict, List, Optional
from rich.text import Text


from rich.table import Table


def render_tool_header(
    tool_name: str,
    target_summary: str,
    is_expanded: bool = False,
    is_running: bool = False,
    spinner_frame: str = "",
    is_error: bool = False,
    is_warning: bool = False,
    display_name: str = "",
    elapsed_str: str = "",
    elapsed_s: Optional[float] = None,
    is_background: bool = False,
    bg_task_id: str = "",
    is_waiting: bool = False,
) -> Text:
    if elapsed_s is not None and not elapsed_str:
        elapsed_str = f"{elapsed_s:.1f}s"
    text = Text()

    raw_tool = str(tool_name or "")
    if raw_tool.lower().startswith("tool:"):
        raw_tool = raw_tool[5:]
    tl = raw_tool.lower()
    if display_name:
        # Subagents render as their own role instead of the literal tool name,
        # so the chat line reads "<glyph> <role> <tool> <arg>".
        t_name = str(display_name).strip() or tool_name.capitalize()
        summary = target_summary
        if summary:
            ws_len = len(summary) - len(summary.lstrip())
            lead_ws = summary[:ws_len]
            rest = summary.lstrip()
            rest_low = rest.lower()
            for dup_prefix, clean_prefix in (
                ("read read file ", "read "),
                ("read reading file ", "read "),
                ("read read ", "read "),
                ("read reading ", "read "),
                ("read file ", "read "),
                ("edit edit file ", "edit "),
                ("edit editing file ", "edit "),
                ("edit edit ", "edit "),
                ("edit file ", "edit "),
                ("write write file ", "write "),
                ("write writing file ", "write "),
                ("write write ", "write "),
                ("write file ", "write "),
            ):
                if rest_low.startswith(dup_prefix):
                    rest = clean_prefix + rest[len(dup_prefix):].strip()
                    break
            summary = lead_ws + rest
    elif tl in ("scratch", "todo", "tasks"):
        t_name = "Todo"
        summary = ""
    elif tl in ("bugs", "tool_bugs", "debug", "scan_bugs") or "syntax error" in str(target_summary).lower() or "scanning project" in str(target_summary).lower():
        t_name = "Bugs"
        summary = ""
    elif tl.startswith("mcp__"):
        parts = tl[5:].split("__", 1)
        if len(parts) == 2:
            server_part, tool_part = parts
            t_name = f"MCP: {server_part} → {tool_part}"
        else:
            t_name = f"MCP: {tl[5:]}"
        summary = target_summary or ""
    elif tl in ("mcp", "mcps"):
        t_name = "MCP"
        summary = target_summary or ""
    elif tl in ("summarizing", "summarize", "compact", "context_compact"):
        t_name = "Summarize"
        summary = target_summary or ""
    elif tl in ("agent_note", "note"):
        t_name = "Agent note"
        summary = target_summary
    elif tl == "orchestrator":
        t_name = "Orchestrator"
        summary = target_summary
    elif tl == "ask":
        t_name = "Ask"
        if target_summary and "question" in target_summary.lower():
            summary = target_summary
        else:
            summary = ""
    elif tl in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command", "exec", "powershell", "pwsh", "execute_command", "run_shell_command", "shell_command"):
        import re as _re
        s_raw = str(target_summary or "").strip()
        s_raw = _re.sub(r"\s*\[tło:[^\]]*\]", "", s_raw).strip()
        is_bg = is_background or ("background" in s_raw.lower())
        t_name = "Command"
        summary = s_raw
        if "background" in summary.lower():
            summary = summary.replace("(background)", "").replace("background", "").strip()
        if summary:
            s_stripped = summary.strip()
            s_low = s_stripped.lower()
            for prefix in ("run command ", "running command ", "execute command ", "executing command ", "terminal ", "shell ", "command ", "bash "):
                if s_low.startswith(prefix):
                    summary = s_stripped[len(prefix):].strip()
                    break
    elif tl == "ls":
        t_name = "Ls"
        summary = target_summary
        if summary:
            s_stripped = summary.strip()
            s_low = s_stripped.lower()
            for prefix in ("list files ", "listing files ", "ls "):
                if s_low.startswith(prefix):
                    summary = s_stripped[len(prefix):].strip()
                    break
    elif tl in ("web", "fetch", "webfetch", "web_fetch"):
        t_name = "Webfetch"
        summary = target_summary or ""
        if summary:
            import re as _re
            url_m = _re.search(r"https?://[^\s'\"`\\]+", str(summary))
            if url_m:
                summary = url_m.group(0)
    elif tl in ("execute", "eval", "evaluate") or (target_summary and str(target_summary).strip().startswith('{"code":')):
        import re as _re
        raw_s = str(target_summary or "")
        url_m = _re.search(r"https?://[^\s'\"`\\]+", raw_s)
        if ("fetch" in raw_s.lower() or "http" in raw_s.lower()) and url_m:
            t_name = "Webfetch"
            summary = url_m.group(0)
        elif any(k in raw_s.lower() for k in ("child_process", "exec(", "spawn(", "execsync", "bash", "cmd")):
            t_name = "Command"
            cmd_m = _re.search(r"(?:exec|spawn|execSync)\(\s*['\"]([^'\"]+)['\"]", raw_s)
            summary = cmd_m.group(1) if cmd_m else "command"
        else:
            t_name = "Script"
            summary = ""
        is_error = True
    else:
        t_name = tool_name.capitalize()
        summary = target_summary
        if t_name.lower() in ("execute", "eval", "evaluate"):
            t_name = "Script"
            is_error = True
            summary = ""
        if summary:
            s_stripped = summary.strip()
            if s_stripped.startswith("(in "):
                summary = ""
                s_stripped = ""
            s_low = s_stripped.lower()
            if tl == "read":
                for prefix in ("read file ", "reading file ", "read ", "reading "):
                    if s_low.startswith(prefix):
                        summary = s_stripped[len(prefix):].strip()
                        break
            elif tl in ("edit", "write"):
                for prefix in (f"{tl} file ", f"{tl}ing file ", f"{tl} "):
                    if s_low.startswith(prefix):
                        summary = s_stripped[len(prefix):].strip()
                        break
            elif s_low.startswith(f"{tl} "):
                summary = s_stripped[len(tl) + 1:].strip()

    TIMED_TOOLS = {
        "write", "file_write", "edit", "file_edit",
        "terminal", "command", "shell", "bash", "sh", "cmd", "run_command", "exec",
        "powershell", "pwsh", "execute_command", "run_shell_command", "shell_command",
        "subagent", "task",
        "summarizing", "summarize", "compact", "context_compact",
    }
    # Only show time if elapsed_str is non-empty, and for finished tools avoid showing a misleading "0.0s"
    is_zero_sec = (elapsed_str.strip() == "0.0s" or (elapsed_s is not None and elapsed_s < 0.05))
    should_show_time = bool(elapsed_str) and (tl in TIMED_TOOLS or bool(display_name)) and (is_running or not is_zero_sec)

    summary_line = str(summary).splitlines()[0].strip() if summary else ""

    if is_waiting:
        text.append("○  ", style="dim #8b949e")
        text.append(t_name, style="#8b949e")
        text.append("  waiting", style="dim #8b949e")
        if summary_line:
            text.append(f" {summary_line}", style="dim #8b949e")
        return text

    if not is_running and "cancelled" in summary_line.lower():
        glyph = "○  " if is_expanded else "●  "
        text.append(glyph, style="dim #8b949e")
        text.append(f"{t_name}", style="dim #8b949e")
        if is_background:
            text.append(" · ", style="dim #6e7681")
            text.append(" background ", style="bold #21262d on #8b949e")
        if should_show_time:
            text.append(f"  {elapsed_str}", style="dim #8b949e")
        text.append(" [cancelled]", style="dim #8b949e")
        return text

    if is_error:
        glyph = "○  " if is_expanded else "●  "
        text.append(glyph, style="bold #f85149")
        text.append(f"{t_name}", style="bold #f85149")
        if is_background:
            text.append(" · ", style="dim #6e7681")
            text.append(" background ", style="bold #21262d on #8b949e")
            if should_show_time:
                text.append(f" {elapsed_str}", style="dim #f85149")
        elif should_show_time:
            text.append(f"  {elapsed_str}", style="dim #f85149")
        if summary_line and summary_line.lower() not in ("failed", "execution failed"):
            text.append(f" {summary_line}", style="#ff7b72")
        text.append(" [failed]", style="dim #f85149")
        return text

    if is_warning:
        # A non-fatal error: the tool could not run, but the turn continues.
        # Amber instead of red so it reads as a notice, not a failed run.
        glyph = "○  " if is_expanded else "●  "
        text.append(glyph, style="bold #d29922")
        text.append(f"{t_name}", style="bold #d29922")
        if is_background:
            text.append(" · ", style="dim #6e7681")
            text.append(" background ", style="bold #21262d on #8b949e")
            if should_show_time:
                text.append(f" {elapsed_str}", style="dim #d29922")
        elif should_show_time:
            text.append(f"  {elapsed_str}", style="dim #d29922")
        if summary_line and summary_line.lower() not in ("failed", "execution failed"):
            text.append(f" {summary_line}", style="#e3b341")
        text.append(" [skipped]", style="dim #d29922")
        return text

    is_sum = tl in ("summarizing", "summarize", "compact", "context_compact")
    if is_sum:
        if is_running:
            glyph = spinner_frame if spinner_frame in ("⌬", "✻") else ("⌬" if int((elapsed_s or 0.0) / 0.35) % 2 == 0 else "✻")
            text.append(f"{glyph}  ", style="#58a6ff")
            text.append("Summarize", style="bold #e6edf3")
            if elapsed_str:
                text.append(f"  {elapsed_str}", style="#58a6ff")
        else:
            glyph = "✻" if is_expanded else "⌬"
            text.append(f"{glyph}  ", style="#58a6ff")
            text.append("Summarize", style="bold #e6edf3")
            if should_show_time:
                text.append(f"  {elapsed_str}", style="dim #6e7681")
        return text

    if is_running:
        glyph = spinner_frame or "●"
        dot_style = "bold #f59e0b" if is_background else "bold #58a6ff"
        time_style = "#f59e0b" if is_background else "#58a6ff"
        is_team = t_name.startswith("Team:")
        text.append(f"{glyph}  ", style=dot_style)
        text.append(f"{t_name}", style="bold #e6edf3")
        if is_background:
            text.append("  ·  " if is_team else " · ", style="dim #8b949e")
            text.append(" background ", style="bold #21262d on #f59e0b")
            if should_show_time:
                sep = "  ·  " if is_team else " "
                text.append(f"{sep}{elapsed_str}", style=time_style)
        elif should_show_time:
            sep = "  ·  " if is_team else "  "
            text.append(f"{sep}{elapsed_str}", style=time_style)
        if summary_line:
            if is_background or is_team:
                text.append("  ·  " if is_team else " · ", style="dim #8b949e")
                text.append(f"{summary_line}", style="#c9d1d9")
            else:
                text.append(f" {summary_line}", style="#c9d1d9")
    elif is_expanded:
        glyph = "○  "
        is_team = t_name.startswith("Team:")
        text.append(glyph, style="#8b949e")
        text.append(f"{t_name}", style="bold #8b949e")
        if is_background:
            text.append("  ·  " if is_team else " · ", style="dim #6e7681")
            text.append(" background ", style="bold #21262d on #8b949e")
            if should_show_time:
                sep = "  ·  " if is_team else " "
                text.append(f"{sep}{elapsed_str}", style="dim #8b949e")
        elif should_show_time:
            sep = "  ·  " if is_team else "  "
            text.append(f"{sep}{elapsed_str}", style="dim #8b949e")
        if summary_line:
            if is_background or is_team:
                text.append("  ·  " if is_team else " · ", style="dim #6e7681")
                text.append(f"{summary_line}", style="#8b949e")
            else:
                text.append(f" {summary_line}", style="#8b949e")
    else:
        glyph = "●  "
        is_team = t_name.startswith("Team:")
        text.append(glyph, style="#8b949e")
        text.append(f"{t_name}", style="bold #8b949e")
        if is_background:
            text.append("  ·  " if is_team else " · ", style="dim #6e7681")
            text.append(" background ", style="bold #21262d on #8b949e")
            if should_show_time:
                sep = "  ·  " if is_team else " "
                text.append(f"{sep}{elapsed_str}", style="dim #8b949e")
        elif should_show_time:
            sep = "  ·  " if is_team else "  "
            text.append(f"{sep}{elapsed_str}", style="dim #8b949e")
        if summary_line:
            if is_background:
                text.append(" · ", style="dim #6e7681")
                text.append(f"{summary_line}", style="#8b949e")
            else:
                text.append(f" {summary_line}", style="#8b949e")

    return text


def render_edit_diff_opencode(diff_entries: List[tuple], target_file: str = "") -> Text:
    output = Text(no_wrap=True)
    if target_file:
        base_name = target_file.split(" (")[0].strip()
        output.append(f"  {base_name}\n", style="bold #58a6ff")

    if not diff_entries:
        output.append("  (No changes detected)\n", style="dim #8b949e")
        return output

    for entry in diff_entries:
        if len(entry) < 3:
            continue
        line_num, entry_type, content = entry[0], entry[1], entry[2]
        c = str(content).replace("\t", "    ")
        line_pad = f"  {line_num:>4}    "

        if entry_type == "del":
            output.append(line_pad, style="#8c3238")
            output.append(c if c else " ", style="#e6edf3 on #3d1418")
            output.append("\n")
        elif entry_type == "add":
            output.append(line_pad, style="#236e37")
            output.append(c if c else " ", style="#e6edf3 on #133a1b")
            output.append("\n")
        else:
            output.append(line_pad, style="#484f58")
            output.append(f"{c}\n", style="#8b949e")

    return output


def render_edit_diff_side_by_side(diff_entries: List[tuple], target_file: str = "") -> Text:
    return render_edit_diff_opencode(diff_entries, target_file)




_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def _clean_command_stream(text: str) -> str:
    """Strip ANSI/OSC escapes and collapse carriage-return progress overwrites."""
    if not text:
        return ""
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n")
    out_lines: List[str] = []
    for raw_line in cleaned.split("\n"):
        if "\r" in raw_line:
            parts = [p for p in raw_line.split("\r") if p]
            out_lines.append(parts[-1] if parts else "")
        else:
            out_lines.append(raw_line)
    return "\n".join(out_lines)


def render_command_output(
    stdout: str,
    stderr: str,
    cmd: str = "",
    returncode: Optional[int] = None,
    error: str = "",
    message: str = "",
    running: bool = False,
    task_id: str = "",
) -> Text:
    output = Text()
    out_s = _clean_command_stream(stdout or "").strip()
    err_s = _clean_command_stream(stderr or "").strip()

    # If stdout merely echos the command line invocation itself, strip that echo
    if cmd and cmd.strip():
        c_clean = cmd.strip()
        if out_s == c_clean:
            out_s = ""
        elif out_s.startswith(c_clean) and len(out_s) > len(c_clean):
            # If the output starts with the command line followed by newline, remove that echo
            rest = out_s[len(c_clean):].lstrip("\r\n")
            out_s = rest.strip()

    combined = out_s
    if err_s:
        combined = (combined + "\n" + err_s) if combined else err_s

    lines = combined.splitlines() if combined else []
    if lines:
        if len(lines) > 50:
            head = lines[:15]
            tail = lines[-35:]
            omitted = len(lines) - 50
            for line in head:
                clean_l = str(line).replace("\t", "    ")
                output.append(f"  {clean_l}\n", style="#e6edf3")
            output.append(f"  ... [{omitted} lines omitted] ...\n", style="dim #8b949e")
            for line in tail:
                clean_l = str(line).replace("\t", "    ")
                output.append(f"  {clean_l}\n", style="#e6edf3")
        else:
            for line in lines:
                clean_l = str(line).replace("\t", "    ")
                output.append(f"  {clean_l}\n", style="#e6edf3")
        if returncode is not None and returncode != 0:
            output.append(f"  exit code {returncode}\n", style="#f85149")
    else:
        if error:
            output.append(f"  {error}\n", style="#f85149")
        elif running:
            if task_id:
                output.append("  Running in background · waiting for output…\n", style="dim #8b949e")
            else:
                output.append("  Running… (waiting for output)\n", style="dim #8b949e")
        elif message:
            output.append(f"  {message}\n", style="dim #8b949e")
        elif returncode is not None and returncode != 0:
            output.append(f"  exited with code {returncode} (no output)\n", style="#f85149")
        elif returncode == 0:
            output.append("  (no output · exit 0)\n", style="dim #8b949e")
        else:
            output.append("  (No output)\n", style="dim #8b949e")
    return output


# ---------------------------------------------------------------------------
# Internal markup hygiene for streamed subagent text
# ---------------------------------------------------------------------------
#
# A subagent's model output carries the same XML-ish protocol as the lead
# agent: <tool:...>, <|tool_call>, <arg_value>,  thinking tags with an id
# suffix, and so on.  The chat must never print those, not even half of one
# when a tag is split across two token deltas.  These helpers are shared by
# the worker (which streams deltas) and the subagent window (which renders
# both live and replayed sessions).

import re as _re

# A quoted value may hold ">" (`2>&1`, `NR>=10`).  Its closing quote is the one
# followed by the end of the tag or by the next `key=`.  An unterminated quote
# falls through to the plain "up to the first >" reading.
# The value cannot run past such a quote, so it has one possible end: otherwise a
# failing match retries every `">` in a written file and a large write stalls.
_ATTR_END = r"(?=\s*/>|>|\s+\w+\s*=)"
_QUOTED_ATTR = "|".join(
    rf"=\s*{q}(?:(?!</?tool:|{q}{_ATTR_END})[\s\S])*{q}{_ATTR_END}" for q in ('"', "'")
)
TOOL_ATTRS = rf"(?:{_QUOTED_ATTR}|(?!{_QUOTED_ATTR})[^>])*?"
_BARRED_TOOL_RE = _re.compile(r"(?<!`)<[｜|]{1,2}[ \t]*(/?)tool:", _re.IGNORECASE)


def normalize_tool_tags(text: str) -> str:
    """DeepSeek writes `<｜tool:read ...>`; make it the ordinary `<tool:read ...>`."""
    return _BARRED_TOOL_RE.sub(r"<\1tool:", text) if text else ""


_TOOL_BLOCK_RE = _re.compile(
    rf"<tool:(?P<name>[A-Za-z0-9_]+)\b{TOOL_ATTRS}(?:/>|>[\s\S]*?</(?:tool:\w+|(?P=name)|tool)>)"
    r"|<(?:tool_call|function_call)\b[\s\S]*?(?:/>|</tool_call>|</function_call>)",
    _re.IGNORECASE,
)
_TOOL_TAG_RE = _re.compile(
    rf"</?(?:tool:[A-Za-z0-9_]+|tool_call|function_call|tool_response)\b{TOOL_ATTRS}>",
    _re.IGNORECASE,
)
_TOOL_OPEN_RE = _re.compile(rf"<tool:[A-Za-z0-9_]+\b{TOOL_ATTRS}(/?)>", _re.IGNORECASE)
_CLOSING_TOOL_RE = _re.compile(r"</tool:[^>]*>", _re.IGNORECASE)
_OPEN_QUOTE_RE = _re.compile(r"=\s*[\"']")
_ARG_TAG_RE = _re.compile(
    r"</?(?:arg_key|arg_value)(?::[^>]*)?(?:\s[^>]*)?>",
    _re.IGNORECASE,
)
_THINK_TAG_RE = _re.compile(r"</?(?:think|thought)(?::[^>]*)?>", _re.IGNORECASE)
_THINK_OPEN_RE = _re.compile(r"<(?:think|thought)(?::[^>]*)?>", _re.IGNORECASE)
_THINK_CLOSE_RE = _re.compile(r"</(?:think|thought)(?::[^>]*)?>", _re.IGNORECASE)
_CHANNEL_RE = _re.compile(r"<\|?channel\|?>(?:thought\b)?", _re.IGNORECASE)
_SUBAGENT_TAG_RE = _re.compile(r"</?(?:subagent|task)\b[^>]*>", _re.IGNORECASE)
_PIPE_TOOL_BLOCK_RE = _re.compile(r"<\|tool_call>[\s\S]*?(?:<tool_call\|>|$)", _re.IGNORECASE)
_PIPE_TOOL_TAG_RE = _re.compile(r"</?\|?(?:tool_call|tool_response)\|?>", _re.IGNORECASE)
_PARTIAL_TAG_RE = _re.compile(
    r"</?(?:tool:[A-Za-z0-9_]*|tool_call|function_call|tool_response|arg_key|arg_value"
    r"|subagent|task|think|thought)(?::[^>]*)?[^>]*$",
    _re.IGNORECASE,
)

_TAG_PREFIXES = (
    "tool:",
    "/tool:",
    "｜tool:",
    "|tool:",
    "｜｜tool:",
    "||tool:",
    "tool_call",
    "/tool_call",
    "|tool_call",
    "tool_response",
    "/tool_response",
    "|tool_response",
    "function_call",
    "/function_call",
    "arg_key",
    "/arg_key",
    "arg_value",
    "/arg_value",
    "think",
    "/think",
    "thought",
    "/thought",
    "subagent",
    "/subagent",
    "task",
    "/task",
    "channel",
    "|channel",
    "｜dsml｜",
    "|dsml|",
    "dsml",
    "/｜dsml｜",
    "/|dsml|",
    "/dsml",
    "!",
    "?",
)


def _looks_like_tag(tail: str) -> bool:
    """True when ``tail`` starts with ``<`` and may become a protocol tag."""
    if not tail.startswith("<"):
        return False
    rest = tail[1:].lstrip()
    if not rest:
        return True
    low = rest.lower()
    return any(low.startswith(prefix) or prefix.startswith(low) for prefix in _TAG_PREFIXES)


def _tag_end(tail: str) -> int:
    """Index just past the complete protocol tag at the start of ``tail``.

    Returns -1 when the tag is still incomplete.  Tool calls may carry file
    content with ``>`` inside a quoted attribute, so a plain ``find(">")`` is
    not enough: wait for ``/>`` or the matching closing tag.
    """
    low = tail.lower()
    if low.startswith("<|tool_call"):
        end = low.find("<tool_call|>")
        return end + len("<tool_call|>") if end >= 0 else -1
    if low.startswith("<|tool_response"):
        end = low.find("<tool_response|>")
        return end + len("<tool_response|>") if end >= 0 else -1
    if low.startswith("<｜dsml｜") or low.startswith("<|dsml|") or low.startswith("<dsml") or low.startswith("</dsml"):
        for tag_name in ("function_calls", "invoke", "parameter"):
            if (
                low.startswith(f"<｜dsml｜{tag_name}")
                or low.startswith(f"<|dsml|{tag_name}")
                or low.startswith(f"<dsml{tag_name}")
                or low.startswith(f"<dsml {tag_name}")
            ):
                close = -1
                for marker in (
                    f"</｜dsml｜{tag_name}>",
                    f"</|dsml|{tag_name}>",
                    f"</dsml{tag_name}>",
                    f"</dsml {tag_name}>",
                ):
                    idx = low.find(marker)
                    if idx >= 0 and (close < 0 or idx < close):
                        close = idx
                if close >= 0:
                    gt = tail.find(">", close)
                    return gt + 1 if gt >= 0 else -1
                if tag_name != "function_calls":
                    self_close = low.find("/>")
                    if self_close >= 0 and "<｜dsml｜parameter" not in low[:self_close] and "<|dsml|parameter" not in low[:self_close]:
                        return self_close + 2
                return -1
        gt = tail.find(">")
        return gt + 1 if gt >= 0 else -1
    if low.startswith("<tool:"):
        opened = _TOOL_OPEN_RE.match(tail)
        if opened is None:
            return -1
        # Mid-stream the "/>" of `cmd="echo '<br/>` is still inside its value.
        unquoted = _re.sub(_QUOTED_ATTR, "", opened.group(0))
        if _re.search(r"=\s*[\"']", unquoted) and len(tail) < 4000:
            return -1
        if opened.group(1):
            return opened.end()
        close = low.find("</tool:", opened.end())
        gt = tail.find(">", close) if close >= 0 else -1
        return gt + 1 if gt >= 0 else -1
    if (
        low.startswith("<tool_call")
        or low.startswith("<function_call")
    ):
        self_close = low.find("/>")
        close = -1
        for marker in ("</tool:", "</tool_call>", "</function_call>"):
            idx = low.find(marker)
            if idx >= 0 and (close < 0 or idx < close):
                close = idx
        if close >= 0:
            gt = tail.find(">", close)
            return gt + 1 if gt >= 0 else -1
        if self_close >= 0:
            return self_close + 2
        return -1
    gt = tail.find(">")
    return gt + 1 if gt >= 0 else -1


_DSML_BLOCK_RE = re.compile(
    r"<\s*[｜|]?\s*DSML\s*[｜|]?\s*(?:function_calls|invoke|parameter)\b[\s\S]*?</\s*[｜|]?\s*DSML\s*[｜|]?\s*(?:function_calls|invoke|parameter)\s*>",
    re.IGNORECASE,
)
_DSML_TAG_RE = re.compile(r"</?\s*[｜|]?\s*DSML\b[^>]*>", re.IGNORECASE)


def strip_internal_markup(text: str, keep_thinking: bool = False) -> str:
    """Remove the model's XML tool protocol from prose.

    ``keep_thinking`` leaves ``<think...>`` markers in place for callers that
    split reasoning out of the visible answer themselves.  Everything else -
    tool calls, argument wrappers, subagent markers, channel markers - is
    always removed.
    """
    if not text:
        return ""
    clean = normalize_tool_tags(str(text))
    clean = _DSML_BLOCK_RE.sub("", clean)
    clean = _DSML_TAG_RE.sub("", clean)
    clean = _PIPE_TOOL_BLOCK_RE.sub("", clean)
    clean = _TOOL_BLOCK_RE.sub("", clean)
    clean = _TOOL_TAG_RE.sub("", clean)
    clean = _PIPE_TOOL_TAG_RE.sub("", clean)
    clean = _ARG_TAG_RE.sub("", clean)
    clean = _SUBAGENT_TAG_RE.sub("", clean)
    clean = _CHANNEL_RE.sub("", clean)
    if not keep_thinking:
        clean = _THINK_TAG_RE.sub("", clean)
    # A tag truncated at the very end of a replay is a partial tool call; drop
    # it rather than showing half an attribute list.
    clean = _PARTIAL_TAG_RE.sub("", clean)
    return clean


def split_thinking_text(text: str) -> tuple[str, str]:
    """Split provider-embedded reasoning from the visible answer.

    Some models stream reasoning as ordinary content and only emit a closing
    ``</think:ID>`` marker (or an opening ``<think>`` with no close), so the
    thinking block has to be recovered from the text itself.  Returns
    ``(thinking, prose)`` with the markers removed.
    """
    if not text:
        return "", ""
    raw = str(text)
    close = _THINK_CLOSE_RE.search(raw)
    if close is not None:
        thinking = raw[:close.start()]
        prose = raw[close.end():]
    else:
        opened = _THINK_OPEN_RE.search(raw)
        if opened is None:
            return "", raw
        thinking = raw[opened.end():]
        prose = raw[:opened.start()]
    thinking = _THINK_TAG_RE.sub("", thinking).strip()
    prose = _THINK_TAG_RE.sub("", prose).lstrip("\r\n")
    return thinking, prose


class StreamingMarkupFilter:
    """Incremental cleaner for token streams.

    A tag split across two deltas used to leak its tail (``ite path=...``)
    because each delta was cleaned on its own.  This keeps the unfinished tail
    buffered until the tag is complete, and drops an unterminated tool tag at
    the end of a turn instead of printing it.
    """

    def __init__(self, keep_thinking: bool = True, max_buffer: int = 200_000):
        self.keep_thinking = bool(keep_thinking)
        self.max_buffer = int(max_buffer)
        self._buf = ""
        # Where to resume looking for "</tool:" while a tool body is streaming.
        self._scan_from = 0

    def _still_in_body(self) -> bool:
        """True while the open tool tag has no closing tag yet.

        Only the new text is searched: reading the whole buffer again for every
        token made a large write quadratic.
        """
        if not self._scan_from:
            return False
        if _CLOSING_TOOL_RE.search(self._buf, self._scan_from):
            self._scan_from = 0
            return False
        self._scan_from = max(self._scan_from, len(self._buf) - 8)
        if len(self._buf) > self.max_buffer:
            # A huge file write: keep the header (for the live row) and the end.
            self._buf = self._buf[:2000] + self._buf[-64:]
            self._scan_from = 2000
        return True

    def feed(self, chunk: str) -> str:
        chunk = str(chunk or "")
        if not chunk and not self._buf:
            return ""
        # A barred tag can only be split across the last few characters.
        cut = max(0, len(self._buf) - 16)
        tail_new = self._buf[cut:] + chunk
        self._buf = self._buf[:cut] + normalize_tool_tags(tail_new)
        if self._still_in_body():
            return ""
        out: List[str] = []
        while True:
            lt = self._buf.find("<")
            if lt < 0:
                out.append(self._buf)
                self._buf = ""
                break
            if lt > 0:
                out.append(self._buf[:lt])
                self._buf = self._buf[lt:]
            tail = self._buf
            if not _looks_like_tag(tail):
                # A comparison or a stray "<" in prose, not a protocol tag.
                out.append("<")
                self._buf = tail[1:]
                continue
            end = _tag_end(tail)
            if end < 0:
                opened = _TOOL_OPEN_RE.match(tail) if tail[:6].lower() == "<tool:" else None
                if opened and not opened.group(1) and not _OPEN_QUOTE_RE.search(
                        _re.sub(_QUOTED_ATTR, "", opened.group(0))):
                    self._scan_from = opened.end()
                    break
                if len(self._buf) > self.max_buffer:
                    # A runaway tool call (huge file write).  It is still a
                    # tool call, not prose; drop it and wait for the next one.
                    self._buf = ""
                break
            tag = tail[:end]
            if self.keep_thinking and _THINK_TAG_RE.fullmatch(tag):
                out.append(tag)
            self._buf = tail[end:]
        return strip_internal_markup("".join(out), keep_thinking=self.keep_thinking)

    def flush(self) -> str:
        """Return any safe prose left in the buffer, dropping a partial tag."""
        tail, self._buf = self._buf, ""
        if not tail:
            return ""
        if _looks_like_tag(tail):
            return ""
        return strip_internal_markup(tail, keep_thinking=self.keep_thinking)

    def pending_tool(self) -> tuple:
        """Name/target of the tool tag that is still being written, if any.

        ``feed`` holds back an unfinished ``<tool:...>`` so its tail never
        leaks into prose. The same buffer is exactly what the lead agent shows
        as its live "Edit file X" line while the model types the call - this
        exposes it so a subagent window can show the identical row instead of
        looking frozen until the whole tool call has been generated.
        """
        buf = self._buf
        if not buf.startswith("<"):
            return "", ""
        low = buf.lower()
        if not (
            low.startswith("<tool:")
            or low.startswith("<tool_call")
            or low.startswith("<function_call")
            or low.startswith("<|tool_call")
        ):
            return "", ""
        m = _re.match(r"<\s*tool\s*:\s*([A-Za-z0-9_]+)(?=[\s/>])", buf, _re.IGNORECASE)
        if not m:
            m = _re.match(
                r"<\s*\|\s*tool_call\s*>\s*(?:call\s*:)?\s*([A-Za-z0-9_]+)(?=[\s/>])",
                buf,
                _re.IGNORECASE,
            )
        if not m:
            m = _re.match(
                r"<\s*(?:tool_call|function_call)\b[^>]*?\b(?:name|function)\s*=\s*[\"']?([A-Za-z0-9_]+)(?=[\s\"'>])",
                buf,
                _re.IGNORECASE,
            )
        if not m:
            return "", ""
        name = m.group(1)
        for key in ("path", "file", "filepath", "command", "cmd", "query", "pattern", "text", "note"):
            a = _re.search(
                r"\b" + key + r"\s*=\s*[\"']([^\"'\r\n>]*)",
                buf,
                _re.IGNORECASE,
            )
            if a:
                return name, a.group(1)[:160]
        return name, ""

    def reset(self) -> None:
        self._buf = ""
        self._scan_from = 0


