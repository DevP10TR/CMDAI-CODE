"""User message and clickable message cards for the TUI transcript."""

from __future__ import annotations

import re
import time
from typing import Optional

from rich.markdown import Markdown
from rich.style import Style
from rich.text import Text
from textual import events
from textual.containers import Vertical
from textual.widgets import Static

USER_CHIP_RE = re.compile(
    r"(\[pasted \d+ lines?(?: #\d+)?\]|\[file: [^\]]+\]|\[image \d+\]|@[a-zA-Z0-9_\-\./\\]+|#side\b)"
)


def style_user_prompt_text(prompt: str) -> Text:
    """Render user prompt with @file, #side, pasted, and image chips highlighted in bold blue."""
    raw = str(prompt or "")
    out = Text(style="white")
    if not raw:
        return out
    chip_style = Style(color="#58a6ff", bold=True)
    for part in USER_CHIP_RE.split(raw):
        if not part:
            continue
        if USER_CHIP_RE.fullmatch(part):
            out.append(part, style=chip_style)
        else:
            out.append(part, style="white")
    return out


class _ActionStatic(Static):
    """Static control that never starts a Textual selection on click."""
    allow_select = False


class UserMessageCard(Vertical):
    """User message card with in-card label and prompt text (Swift style). Click opens copy/revert/delete."""

    DEFAULT_CSS = """
    UserMessageCard {
        width: 100%;
        height: auto;
    }
    UserMessageCard:hover {
        border: round #388bfd;
        background: #161b22;
    }
    """

    def __init__(self, prompt: str = "", turn_id: int = -1, label: str = "user · actions", time_str: str = "", timestamp: Optional[float] = None, **kwargs):
        classes = kwargs.pop("classes", "")
        classes = f"user-card {classes}".strip()
        super().__init__(classes=classes, **kwargs)
        self.prompt = prompt
        self.turn_id = turn_id
        if timestamp is not None:
            self.timestamp = float(timestamp)
            self.time_str = time_str or time.strftime("%H:%M", time.localtime(self.timestamp))
        else:
            self.timestamp = None
            self.time_str = str(time_str or "")
        if "·" in label:
            p1, p2 = label.split("·", 1)
            hdr = f"[bold #58a6ff]{p1.strip()}[/] [dim #6e7681]· {p2.strip()}[/]"
        else:
            hdr = f"[bold #58a6ff]{label.strip()}[/]"
        self._header = _ActionStatic(hdr, classes="card-label")
        self._body = Static(style_user_prompt_text(prompt), classes="card-body")

    def compose(self):
        yield self._header
        yield self._body

    def update_content(self, text: str) -> None:
        self.prompt = text
        self._body.update(style_user_prompt_text(text))

    def set_prompt(self, prompt: str) -> None:
        self.update_content(prompt)

    def on_click(self, event: events.Click) -> None:
        try:
            if self.turn_id < 0:
                return
            node = getattr(self, "parent", None)
            while node is not None:
                if getattr(node, "id", "") == "side-chat-pane" and hasattr(node, "show_user_actions"):
                    node.show_user_actions(self.turn_id)
                    return
                node = getattr(node, "parent", None)
            app = getattr(self, "app", None)
            if app and hasattr(app, "show_user_actions"):
                app.show_user_actions(self.turn_id)
        except Exception:
            pass


class ClickableMessage(Vertical):
    """Backwards-compatible wrapper delegating to UserMessageCard or AssistantTurnCard."""

    def __init__(self, raw_text: str = "", is_user: bool = False, label: str = "", **kwargs):
        super().__init__(**kwargs)
        self.raw_text = raw_text
        self.is_user = is_user
        self.label_text = label
        if is_user:
            self._label_widget = Static("[bold #8b949e]user[/]", classes="card-label")
            self._body_widget = Static(Text(raw_text, style="white"), classes="card-body")
        else:
            model_name = label or "Assistant"
            self._label_widget = Static(model_name, classes="card-label") if label else None
            self._body_widget = Static("", classes="card-body")

    def compose(self):
        if self._label_widget:
            yield self._label_widget
        yield self._body_widget

    def on_mount(self) -> None:
        if self.raw_text:
            self.update_content(self.raw_text)

    def update_content(self, text: str) -> None:
        self.raw_text = text
        if self.is_user:
            self._body_widget.update(Text(text, style="white"))
        else:
            try:
                self._body_widget.update(Markdown(text))
            except Exception:
                self._body_widget.update(Text(text, style="white"))
