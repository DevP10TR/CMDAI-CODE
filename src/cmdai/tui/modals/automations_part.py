"""Removing the automations, with a choice about the ones the user made."""

from __future__ import annotations

import threading

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

from ...core import automations_part as part


class _Choice(Static, can_focus=True):
    BINDINGS = [Binding("enter,space", "press", "", show=False)]

    def __init__(self, key: str, label: str) -> None:
        super().__init__(Text(label, justify="center"), id=f"part-{key}", classes="part-button")
        self.key = key

    def action_press(self) -> None:
        self.screen.choose(self.key)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.action_press()


class AutomationsRemoveModal(ModalScreen[bool]):
    """Dismisses with True once the automations were removed."""

    DEFAULT_CSS = """
    AutomationsRemoveModal { align: center middle; }
    AutomationsRemoveModal #part-text { height: auto; padding: 1 1 0 1; color: #c9d1d9; }
    AutomationsRemoveModal #part-status { height: auto; padding: 1 1 0 1; color: #8b949e; }
    AutomationsRemoveModal #part-buttons { height: auto; padding: 1 1 0 1; }
    AutomationsRemoveModal .part-button { height: 1; text-align: center; margin-bottom: 1; background: #161b22; color: #e6edf3; }
    AutomationsRemoveModal .part-button:hover { background: #21262d; }
    AutomationsRemoveModal .part-button:focus { background: #1f3a5f; text-style: bold; }
    AutomationsRemoveModal #part-everything { color: #f85149; }
    AutomationsRemoveModal #part-everything:focus { background: #da3633; color: #ffffff; }
    """
    BINDINGS = [
        Binding("escape", "close", "Back", priority=True),
        Binding("up,left", "app.focus_previous", "", show=False),
        Binding("down,right", "app.focus_next", "", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.busy, self.done = False, False

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="mcp-confirm-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(Text("Remove automations", style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static(
                "This removes the automations and their background start from CMDAI CODE.\n\n"
                "If you keep the automations you made, they come back when you install this again. "
                "Those on GitHub keep running there.", id="part-text")
            yield Static("", id="part-status")
            with Vertical(id="part-buttons"):
                yield _Choice("cancel", "Cancel")
                yield _Choice("keep", "Remove, but keep the automations I made")
                yield _Choice("everything", "Remove and delete the automations I made")

    def on_mount(self) -> None:
        self.query_one("#part-status").display = False
        self.query(_Choice).first().focus()

    def _say(self, text: str, color: str = "#8b949e") -> None:
        status = self.query_one("#part-status", Static)
        status.update(Text(text, style=color))
        status.display = True

    def choose(self, key: str) -> None:
        if self.busy:
            return
        if key == "cancel":
            self.dismiss(self.done)
            return
        self.busy = True
        self.query_one("#part-buttons").display = False
        self._say("Removing...")
        threading.Thread(target=self._work, args=(key,), daemon=True).start()

    def _work(self, key: str) -> None:
        try:
            result = part.remove(everything=key == "everything")
        except Exception as exc:
            result = (False, str(exc) or type(exc).__name__)
        try:
            self.app.call_from_thread(self._finished, *result)
        except RuntimeError:
            pass  # The app closed meanwhile.

    def _finished(self, fine: bool, detail: str) -> None:
        self.busy, self.done = False, fine
        self._say(detail, "#3fb950" if fine else "#f85149")
        for button in self.query(_Choice):
            button.display = button.key == "cancel"
        self.query_one("#part-cancel", Static).update(Text("Close", justify="center"))
        self.query_one("#part-buttons").display = True
        self.query_one("#part-cancel").focus()

    def action_close(self) -> None:
        if not self.busy:
            self.dismiss(self.done)
