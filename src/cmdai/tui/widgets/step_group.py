"""One `⌬` line that stands in for a run of finished tool rows.

The rows stay mounted as siblings right below the line and are only hidden, so
opening the line shows exactly what the chat showed while the agent worked.
"""

from typing import Any, List, Optional

from rich.text import Text
from textual import events
from textual.widgets import Static

FOLDED_CLASS = "-folded"

# tool name -> (verb, singular, plural)
_KINDS = {
    "command": ("ran", "command", "commands"),
    "read": ("read", "file", "files"),
    "ls": ("listed", "folder", "folders"),
    "edit": ("edited", "file", "files"),
    "write": ("wrote", "file", "files"),
    "delete": ("deleted", "file", "files"),
    "search": ("searched", "time", "times"),
    "web": ("looked up", "page", "pages"),
    "todo": ("updated", "plan", "plans"),
}
_ALIASES = {
    **dict.fromkeys(("terminal", "shell", "bash", "cmd", "sh", "run_command", "exec", "powershell", "pwsh"), "command"),
    **dict.fromkeys(("grep", "glob"), "search"),
    **dict.fromkeys(("list", "dir", "tree", "list_dir", "list_directory"), "ls"),
    **dict.fromkeys(("todos", "todo_write", "todowrite", "update_todo", "update_todos", "plan"), "todo"),
    **dict.fromkeys(("webfetch", "fetch", "websearch", "web_search", "search_web"), "web"),
}
_OTHER = ("used", "tool", "tools")
_DOING = {"ran": "Running", "read": "Reading", "listed": "Listing", "edited": "Editing", "wrote": "Writing",
          "deleted": "Deleting", "searched": "Searching", "looked up": "Looking up", "used": "Using"}


def _kind(tool: Any) -> tuple:
    name = str(tool.tool_name or "").lower().strip()
    return _KINDS.get(_ALIASES.get(name, name), _OTHER)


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
        # What the user chose by clicking; None follows the chat-wide state.
        self.user_folded: Optional[bool] = None

    @property
    def tools(self) -> List[Any]:
        return [r for r in self.rows if hasattr(r, "tool_name")]

    def apply(self, folded: bool, show_line: bool) -> None:
        self.folded = folded
        for row in self.rows:
            # A closed line names the running step itself; background work keeps its row.
            row.set_class(folded and not getattr(row, "is_backgrounded", False), FOLDED_CLASS)
        self.styles.display = "block" if show_line or folded else "none"
        self.update(self.label())

    def doing(self) -> str:
        """What the last step is doing right now, or nothing when all are done."""
        for tool in reversed(self.tools):
            if getattr(tool, "tool_running", False) and not getattr(tool, "is_backgrounded", False):
                if _kind(tool)[0] == "updated":
                    return "Updating the plan"
                target = str(getattr(tool, "target", "") or "").split("\n")[0].strip()
                if " " not in target:
                    target = target.replace("\\", "/").rstrip("/").split("/")[-1] or target
                return f"{_DOING[_kind(tool)[0]]} {target or tool.tool_name}".strip()
        last = self.rows[-1] if self.rows else None
        return "Thinking" if last is not None and not getattr(last, "is_finished", True) else ""

    def tick(self, frame: int, active: bool = False) -> None:
        self._frame = frame
        changed = active != self.active
        self.active = active
        if self.folded and (active or changed):
            self.update(self.label())

    def label(self) -> Text:
        counts: dict = {}
        added = removed = failed = 0
        seconds = 0.0
        for tool in self.tools:
            if getattr(tool, "tool_running", False) and not getattr(tool, "is_backgrounded", False):
                continue
            kind = _kind(tool)
            counts[kind] = counts.get(kind, 0) + 1
            failed += bool(getattr(tool, "has_error", False))
            try:
                seconds += float(str(getattr(tool, "elapsed_text", "") or "0").rstrip("s"))
            except ValueError:
                pass
            result = getattr(tool, "result_data", None)
            for entry in (result.get("diff_entries") or []) if isinstance(result, dict) else []:
                if len(entry) >= 2:
                    added += entry[1] == "add"
                    removed += entry[1] == "del"
        words = ", ".join(
            "updated the plan" if verb == "updated" else f"{verb} {n} {one if n == 1 else many}"
            for (verb, one, many), n in counts.items()
        )
        t = Text(no_wrap=True, overflow="ellipsis")
        words = words[:1].upper() + words[1:]
        doing = self.doing() if self.folded else ""
        if self.active and self.folded:
            # Between two calls the last step stays named, so the line never blinks.
            doing = self._last_doing = doing or self._last_doing
        if doing:
            # What is done comes first and only grows; just the end changes.
            t.append("✻  " if self._frame % 2 else "⌬  ", style="#58a6ff")
            t.append(f"{words}  ·  " if words else "", style="#8b949e")
            t.append(doing, style="#e6edf3")
        else:
            t.append(f"{'⌬' if self.folded else '✻'}  {words}", style="#8b949e")
        if added or removed:
            t.append(f"  +{added}", style="#3fb950")
            t.append(f" -{removed}", style="#f85149")
        if failed:
            t.append(f"  {failed} failed", style="#f85149")
        if seconds >= 0.05 and self._show_elapsed():
            t.append(f"  {seconds:.1f}s", style="dim #6e7681")
        return t

    def _show_elapsed(self) -> bool:
        try:
            return bool((self.app.settings.config.get("ui") or {}).get("show_tool_elapsed", True))
        except Exception:
            return True

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.user_folded = not self.folded
        self.apply(self.user_folded, True)
