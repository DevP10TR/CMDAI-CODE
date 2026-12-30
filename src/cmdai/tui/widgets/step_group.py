"""One `⌬` line that stands in for a run of finished tool rows.

The rows stay mounted as siblings right below the line and are only hidden, so
opening the line shows exactly what the chat showed while the agent worked.
"""

import re
from typing import Any, List, Optional

from rich.text import Text
from textual import events
from textual.widgets import Static

FOLDED_CLASS = "-folded"

# tool name -> what the line says while it runs
_KINDS = {
    "command": "Running",
    "read": "Reading",
    "ls": "Listing",
    "edit": "Editing",
    "write": "Writing",
    "delete": "Deleting",
    "search": "Searching",
    "web": "Looking up",
    "todo": "Updating the plan",
    "ask": "Waiting for your answer",
    "subagent": "Waiting for",
}
_CHANGES = ("edit", "write", "delete")
_ALIASES = {
    **dict.fromkeys(("terminal", "shell", "bash", "cmd", "sh", "run_command", "exec", "powershell", "pwsh"), "command"),
    **dict.fromkeys(("grep", "glob"), "search"),
    **dict.fromkeys(("list", "dir", "tree", "list_dir", "list_directory"), "ls"),
    **dict.fromkeys(("multi_edit", "multiedit"), "edit"),
    **dict.fromkeys(("todos", "todo_write", "todowrite", "update_todo", "update_todos", "plan"), "todo"),
    **dict.fromkeys(("spawn_subagent", "task"), "subagent"),
    **dict.fromkeys(("webfetch", "fetch", "websearch", "web_search", "search_web"), "web"),
}
_ADDED, _REMOVED = "#6a9574", "#a87272"
_WAITING = "#d29922"
_COUNT_SUFFIX = re.compile(r" \([^()]*\)$")  # "main.js (120 lines)"


def _kind(tool: Any) -> str:
    name = str(tool.tool_name or "").lower().strip()
    return _ALIASES.get(name, name)


class StepGroup(Static):
    """Clickable summary of consecutive tool rows, in the look of ThinkingBlock."""

    DEFAULT_CSS = """
    StepGroup {
        width: 100%;
        height: 1;
        margin: 0 0 1 0;
        color: #8b949e;
        display: none;
    }
    """
    ALLOW_SELECT = False  # a click opens the line, it never starts a text selection

    def __init__(self) -> None:
        super().__init__("", classes="step-group")
        self.rows: List[Any] = []  # tools plus the thinking before and between them
        self.folded: bool = False
        self._frame: int = 0
        self.active: bool = False  # the turn is still adding steps to this line
        self._last_doing: str = ""
        self._background: int = 0
        self._watch: Any = None
        # What the user chose by clicking; None follows the chat-wide state.
        self.user_folded: Optional[bool] = None

    @property
    def tools(self) -> List[Any]:
        return [r for r in self.rows if hasattr(r, "tool_name")]

    def apply(self, folded: bool, show_line: bool) -> None:
        self.folded = folded
        for row in self.rows:
            row.set_class(folded, FOLDED_CLASS)
            if not folded and hasattr(row, "flush_live_code"):
                row.flush_live_code()
        self.styles.display = "block" if show_line or folded else "none"
        self._show()

    def in_background(self) -> int:
        return sum(
            bool(getattr(t, "tool_running", False) and getattr(t, "is_backgrounded", False)) for t in self.tools
        )

    def _show(self) -> None:
        self._background = self.in_background()
        self.update(self.label())
        # Such a command can end long after the turn, when nothing else redraws the line.
        if self._background and self._watch is None and self.is_attached:
            self._watch = self.set_interval(1.0, self._check_background)

    def _check_background(self) -> None:
        if self.in_background() != self._background:
            self._show()
        if not self._background and self._watch is not None:
            self._watch.stop()
            self._watch = None

    def on_mount(self) -> None:
        self._show()

    def doing(self) -> str:
        """What the last step is doing right now, or nothing when all are done."""
        for tool in reversed(self.tools):
            if getattr(tool, "waiting", False):
                continue
            if getattr(tool, "tool_running", False) and not getattr(tool, "is_backgrounded", False):
                kind = _kind(tool)
                if kind == "todo":
                    return _KINDS[kind]
                if kind == "subagent":
                    busy = sum(
                        _kind(t) == kind and t.tool_running and not getattr(t, "is_backgrounded", False)
                        for t in self.tools
                    )
                    return f"{_KINDS[kind]} {f'{busy} subagents' if busy > 1 else tool.subagent_role or 'a subagent'}"
                target = str(getattr(tool, "target", "") or "").split("\n")[0].strip()
                if " " not in target:
                    target = target.replace("\\", "/").rstrip("/").split("/")[-1] or target
                if not target:
                    target = "a file" if kind in _CHANGES else str(tool.tool_name)
                return f"{_KINDS.get(kind, 'Using')} {target}"
        last = self.rows[-1] if self.rows else None
        return "Thinking" if last is not None and not getattr(last, "is_finished", True) else ""

    def tick(self, frame: int, active: bool = False) -> None:
        self._frame = frame
        changed = active != self.active
        self.active = active
        if self.folded and (active or changed) or self.in_background() != self._background:
            self._show()

    def label(self) -> Text:
        tools = self.tools
        files = set()
        added = removed = failed = 0
        for tool in tools:
            result = getattr(tool, "result_data", None)
            result = result if isinstance(result, dict) else {}
            if getattr(tool, "tool_running", False):
                added += int(getattr(tool, "live_lines", 0) or 0)
                continue
            if getattr(tool, "has_error", False):
                failed += 1
                continue
            kind = _kind(tool)
            if kind in _CHANGES:
                target = _COUNT_SUFFIX.sub("", str(getattr(tool, "target", "") or "").strip())
                files.add(target.replace("\\", "/").lower())
            entries = result.get("diff_entries") or []
            for entry in entries:
                if len(entry) >= 2:
                    added += entry[1] == "add"
                    removed += entry[1] == "del"
            if kind == "write" and not entries:
                content = result.get("content")
                added += len(content.splitlines()) if isinstance(content, str) else int(getattr(tool, "live_lines", 0) or 0)
        t = Text(no_wrap=True, overflow="ellipsis")
        steps = f"{len(tools)} step{'' if len(tools) == 1 else 's'}"
        doing = self.doing() if self.folded else ""
        if self.active and self.folded:
            # Between two calls the last step stays named, so the line never blinks.
            moved = tools and getattr(tools[-1], "is_backgrounded", False)
            doing = self._last_doing = doing or ("Thinking" if moved else self._last_doing)
        if doing:
            # What is done comes first and only grows; just the end changes.
            t.append("✻  " if self._frame % 2 else "⌬  ", style="#58a6ff")
            t.append(f"{steps} · ", style="#8b949e")
            t.append(doing, style="#e6edf3")
        else:
            t.append(f"{'⌬' if self.folded else '✻'}  {steps}", style="#8b949e")
            if files:
                t.append(f" · {len(files)} file{'' if len(files) == 1 else 's'} changed", style="#8b949e")
        background = self.in_background()
        if background:
            t.append(" · ", style="#8b949e")
            t.append(f"{background} in background", style=_WAITING)
        if added:
            t.append(f"  +{added}", style=_ADDED)
        if removed:
            t.append(f"{' ' if added else '  '}-{removed}", style=_REMOVED)
        if failed:
            t.append(f"  {failed} failed", style=_REMOVED)
        return t

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.user_folded = not self.folded
        self.apply(self.user_folded, True)
