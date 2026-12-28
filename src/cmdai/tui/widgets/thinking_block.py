"""Loading and Thinking blocks for assistant turns."""

from __future__ import annotations

import time
from typing import Optional

from rich.text import Text
from textual import events
from textual.containers import Vertical
from textual.widgets import Static

from ...agent.render import strip_internal_markup
from .helpers import SPINNER_INTERVAL, SPINNER_FRAMES
from .streaming_markdown import SelectableMarkdownStatic, _normalize_status_emojis, close_open_fence, stable_length


class LoadingBlock(Vertical):
    """Model loading block with ⌬ / ✻ glyph and braille animation before thinking starts."""

    DEFAULT_CSS = """
    LoadingBlock {
        width: 100%;
        height: auto;
        margin: 0;
    }
    """

    SPINNERS = ["⌬", "✻"]

    def __init__(self, message: str = "Loading model…", **kwargs):
        super().__init__(classes="loading-block", **kwargs)
        self.message = message
        self.start_time = time.time()
        self.elapsed: float = 0.0
        self.is_finished: bool = False
        self._timer = None
        self.header_widget = Static("", classes="loading-header")

    def compose(self):
        yield self.header_widget

    def on_mount(self) -> None:
        self.update_header(live=True)
        self._timer = self.set_interval(SPINNER_INTERVAL, self.tick)

    def tick(self) -> None:
        if not self.is_finished:
            self.elapsed = time.time() - self.start_time
            self.update_header(live=True)

    def finish(self, elapsed: Optional[float] = None) -> None:
        self.is_finished = True
        if self._timer:
            self._timer.stop()
            self._timer = None
        if elapsed is not None and elapsed > 0:
            self.elapsed = elapsed
        else:
            self.elapsed = time.time() - self.start_time
        self.update_header(live=False)

    def update_header(self, live: bool = False) -> None:
        t = Text()
        if live:
            glyph = SPINNER_FRAMES[int(self.elapsed / SPINNER_INTERVAL) % len(SPINNER_FRAMES)]
            t.append(f"{glyph}  ", style="bold #58a6ff")
            t.append(self.message, style="#8b949e")
            t.append(f"  {self.elapsed:.1f}s", style="dim #8b949e")
        else:
            t.append("⌬  ", style="#8b949e")
            t.append(f"Loaded model in {self.elapsed:.1f}s", style="#8b949e")
        self.header_widget.update(t)


class GrowingMarkdown(Vertical):
    """Text that only grows: finished parts are drawn once and never again.

    Every part looks the same from its first letter on, so nothing above the
    end moves or changes its style while more text arrives.
    """

    PART_CHARS = 1200

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._source = ""
        self._done = 0  # how much of the source is in finished parts
        self._end: Optional[SelectableMarkdownStatic] = None

    def on_mount(self) -> None:
        if self._source:
            self._draw()

    def show_text(self, source: str) -> None:
        if source == self._source and self._end is not None:
            return
        if not source.startswith(self._source[:self._done]):
            self.remove_children()
            self._done, self._end = 0, None
        self._source = source
        if self.is_mounted:
            self._draw()

    def _draw(self) -> None:
        while True:
            rest = self._source[self._done:]
            cut = stable_length(rest, self.PART_CHARS)
            if self._end is None:
                self._end = SelectableMarkdownStatic("", classes="thinking-part")
                self.mount(self._end)
            text = strip_internal_markup(rest[:cut] if cut else rest, keep_thinking=False).strip("\n")
            self._end.styles.margin = (0, 0, 1 if cut else 0, 0)
            self._end.styles.display = "block" if text.strip() else "none"
            text = _normalize_status_emojis(close_open_fence(text))
            try:
                self._end.set_markdown(text)
            except Exception:
                self._end.clear_markdown_source()
                self._end.update(Text(text))
            if not cut:
                return
            self._done += cut
            self._end = None


class ThinkingBlock(Vertical):
    """Thinking block with Swift-identical 2-phase animation, ⌬ / ✻ glyphs, and compact elapsed time."""

    DEFAULT_CSS = """
    ThinkingBlock {
        width: 100%;
        height: auto;
        margin: 0 0 1 0;
    }
    """

    SPINNERS = ["⌬", "✻"]

    def __init__(self, **kwargs):
        super().__init__(classes="thinking-block", **kwargs)
        self.thinking_text = ""
        self.start_time = time.time()
        self.elapsed: float = 0.0
        self.is_finished: bool = False
        self.is_expanded: bool = False
        self._user_toggled: bool = False
        self._timer = None

        self.header_widget = Static("", classes="thinking-header")
        self._last_body_render_ts: float = 0.0
        self.body_widget = GrowingMarkdown(classes="thinking-body")

    def compose(self):
        yield self.header_widget
        yield self.body_widget

    def on_mount(self) -> None:
        if not self.is_finished:
            self.update_header(live=True)
            if self._timer is None:
                self._timer = self.set_interval(SPINNER_INTERVAL, self.tick)
        else:
            self.update_header(live=False)

    def _update_body(self) -> None:
        self._last_body_render_ts = time.time()
        self.body_widget.show_text(self.thinking_text)

    def paint_live(self) -> None:
        """Let the open text grow; the timer keeps the header running."""
        if self.is_expanded and time.time() - self._last_body_render_ts >= 0.1:
            self._update_body()

    def append_chunk(self, chunk: str) -> None:
        if self.is_finished:
            return
        self.thinking_text += chunk
        self.elapsed = time.time() - self.start_time
        self.paint_live()
        now = time.time()
        if now - float(getattr(self, "_last_tok_bar_ts", 0.0) or 0.0) >= 0.2:
            self._last_tok_bar_ts = now
            app = getattr(self, "app", None)
            if app and hasattr(app, "_update_bottom_token_bar"):
                app._update_bottom_token_bar()

    def tick(self) -> None:
        if self.is_finished:
            if self._timer:
                self._timer.stop()
                self._timer = None
            return
        self.elapsed = time.time() - self.start_time
        self.update_header(live=True)

    def finish(self, elapsed: Optional[float] = None) -> None:
        if self.is_finished:
            return
        self.is_finished = True
        if self._timer:
            self._timer.stop()
            self._timer = None
        if not self.thinking_text.strip():
            if getattr(self, "elapsed", 0.0) > 0.2:
                self.update_header(live=False)
                if not self._user_toggled:
                    self.set_expanded(False)
            else:
                self.styles.display = "none"
            return
        if elapsed is not None and elapsed > 0:
            self.elapsed = elapsed
        elif getattr(self, "elapsed", 0.0) <= 0.0:
            self.elapsed = max(0.001, time.time() - self.start_time)
        self.update_header(live=False)
        if not self._user_toggled:
            # Expanding it later renders the full text.
            self.set_expanded(False)
        else:
            self._update_body()

    def update_header(self, live: bool = False) -> None:
        if not live and not self.thinking_text.strip() and self.elapsed <= 0.0:
            try:
                self.header_widget.update("")
            except Exception:
                pass
            return
        t = Text()
        if live:
            glyph = self.SPINNERS[int(self.elapsed / SPINNER_INTERVAL) % len(self.SPINNERS)]
            t.append(f"{glyph}  ", style="#58a6ff")
            t.append("Thinking", style="#8b949e")
            t.append(f"  {self.elapsed:.1f}s", style="dim #6e7681")
        else:
            glyph = "✻" if self.is_expanded else "⌬"
            t.append(f"{glyph}  ", style="#8b949e")
            t.append("Thinking", style="#8b949e")
            if self.elapsed > 0.0:
                t.append(f"  {self.elapsed:.1f}s", style="dim #6e7681")

        try:
            self.header_widget.update(t)
        except Exception:
            pass

    def set_expanded(self, expanded: bool) -> None:
        self.is_expanded = expanded
        self.update_header(live=not self.is_finished)
        if expanded:
            self._update_body()
        self.body_widget.styles.display = "block" if expanded else "none"

    def on_click(self, event: events.Click) -> None:
        self._user_toggled = True
        self.set_expanded(not self.is_expanded)
