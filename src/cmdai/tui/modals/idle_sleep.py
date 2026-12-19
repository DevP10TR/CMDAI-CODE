"""Fullscreen Idle Sleep Mode modal screen."""

from __future__ import annotations

import time
from typing import Optional

from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

from ...core.branding import get_hero_logo


def format_sleep_duration(seconds: float) -> str:
    """Format elapsed sleep time as `00m 00s` or `1h 05m`."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    return f"{mins:02d}m {secs:02d}s"


class IdleSleepModal(ModalScreen[None]):
    """Low-overhead fullscreen sleeping screen while background tasks keep running."""

    DEFAULT_CSS = """
    IdleSleepModal {
        width: 100%;
        height: 100%;
        align: center middle;
        background: #000000;
        padding: 0;
    }
    #sleep-container {
        width: auto;
        height: auto;
        align: center middle;
        content-align: center middle;
        background: #000000;
        padding: 1 3;
    }
    #sleep-logo {
        width: auto;
        height: auto;
        content-align: center middle;
        text-align: center;
        background: transparent;
        margin-bottom: 1;
    }
    #sleep-title {
        width: 100%;
        height: auto;
        content-align: center middle;
        text-align: center;
        background: transparent;
        color: #c9d1d9;
        text-style: bold;
    }
    #sleep-elapsed {
        width: 100%;
        height: auto;
        content-align: center middle;
        text-align: center;
        background: transparent;
        color: #8b949e;
    }
    #sleep-finished {
        width: 100%;
        height: auto;
        content-align: center middle;
        text-align: center;
        background: transparent;
        margin-top: 1;
        color: #58a6ff;
    }
    #sleep-finished.hidden {
        display: none;
    }
    #sleep-hint {
        width: 100%;
        height: auto;
        content-align: center middle;
        text-align: center;
        background: transparent;
        margin-top: 1;
        color: #6e7681;
    }
    """

    def __init__(self, started_at: Optional[float] = None, **kwargs):
        super().__init__(**kwargs)
        self._started_at: float = float(started_at) if started_at is not None else time.monotonic()
        self._agent_finished: bool = False
        self._tick_timer = None

    def compose(self) -> ComposeResult:
        with Vertical(id="sleep-container"):
            yield Static(get_hero_logo(), id="sleep-logo")
            yield Static("SLEEPING MODE", id="sleep-title")
            yield Static(f"Sleeping for {format_sleep_duration(0)}", id="sleep-elapsed")
            yield Static("", id="sleep-finished", classes="hidden")
            yield Static("[dim]Press any key or click to wake[/]", id="sleep-hint")

    def on_mount(self) -> None:
        try:
            self.styles.background = "#000000"
        except Exception:
            pass
        self._update_elapsed()
        self._tick_timer = self.set_interval(1.0, self._update_elapsed)

    def on_unmount(self) -> None:
        if self._tick_timer is not None:
            try:
                self._tick_timer.stop()
            except Exception:
                pass
            self._tick_timer = None

    def _update_elapsed(self) -> None:
        elapsed = time.monotonic() - self._started_at
        try:
            self.query_one("#sleep-elapsed", Static).update(
                f"Sleeping for {format_sleep_duration(elapsed)}"
            )
        except Exception:
            pass

    def mark_agent_finished(self) -> None:
        """Show blue Agent finished indicator below the sleep timer."""
        self._agent_finished = True
        try:
            fin = self.query_one("#sleep-finished", Static)
            fin.update("[bold #58a6ff]Agent finished[/]")
            fin.remove_class("hidden")
        except Exception:
            pass

    def _wake(self, event: events.Event) -> None:
        try:
            event.prevent_default()
            event.stop()
        except Exception:
            pass
        if self._tick_timer is not None:
            try:
                self._tick_timer.stop()
            except Exception:
                pass
            self._tick_timer = None
        try:
            self.dismiss(None)
        except Exception:
            pass

    def on_key(self, event: events.Key) -> None:
        self._wake(event)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._wake(event)

    def on_click(self, event: events.Click) -> None:
        self._wake(event)
