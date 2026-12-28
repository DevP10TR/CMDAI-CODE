"""OpenCode-style incremental block-level streaming Markdown widget.

Splits streaming Markdown into frozen completed blocks (paragraphs, headings,
lists, closed code fences) and a single active tail block. Completed blocks are
parsed and highlighted once, keeping per-frame streaming cost O(1).
"""

from __future__ import annotations

import re
from typing import Any, List, Optional, Tuple

from rich.console import Console
from rich.markdown import Markdown
from rich.text import Text
from textual import events
from textual.containers import Vertical
from textual.widgets import Static

_MD_CONSOLE = Console(width=80, force_terminal=True, color_system="truecolor")


def _markdown_to_text(md_str: str, width: int) -> Text:
    """Render Rich Markdown into a Rich Text so Textual uses native Content selection."""
    w = max(20, int(width or 80))
    txt = Text()
    for seg in _MD_CONSOLE.render(Markdown(md_str), _MD_CONSOLE.options.update_width(w)):
        if seg.text:
            txt.append(seg.text, style=seg.style)
    if txt.plain.endswith("\n"):
        txt.right_crop(1)
    return txt

_STATUS_EMOJI_MAP = (
    ("✅", "✓"),
    ("☑️", "✓"),
    ("❌", "✗"),
    ("⚠️", "▲"),
    ("⚠", "▲"),
    ("🟢", "●"),
    ("🔴", "●"),
    ("🟡", "●"),
    ("🔵", "●"),
    ("🟠", "●"),
    ("🟣", "●"),
    ("⬜", "□"),
    ("◻️", "□"),
    ("◻", "□"),
)


def _normalize_status_emojis(text: str) -> str:
    """Replace bright color status emojis with monochrome glyphs that dim behind modals."""
    out = str(text or "")
    for src, dst in _STATUS_EMOJI_MAP:
        if src in out:
            out = out.replace(src, dst)
    return out


class SelectableMarkdownStatic(Static):
    """Static widget that renders Markdown into Rich Text so Textual drag-selection works natively."""

    ALLOW_SELECT = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._md_source: Optional[str] = None
        self._md_width: int = 0

    def _effective_width(self) -> int:
        w = int(getattr(self.content_size, "width", 0) or getattr(self.size, "width", 0) or 0)
        if w <= 0:
            try:
                p = getattr(self, "parent", None)
                if p is not None:
                    w = int(getattr(p.content_size, "width", 0) or getattr(p.size, "width", 0) or 0)
            except Exception:
                w = 0
        if w <= 0:
            try:
                app = getattr(self, "app", None)
                if app is not None:
                    w = max(40, int(getattr(app.size, "width", 80) or 80) - 10)
            except Exception:
                w = 80
        return max(20, w or 80)

    def set_markdown(self, md_text: str) -> None:
        self._md_source = md_text
        w = self._effective_width()
        self._md_width = w
        self.update(_markdown_to_text(md_text, w))

    def clear_markdown_source(self) -> None:
        self._md_source = None
        self._md_width = 0

    def on_resize(self, event: events.Resize) -> None:
        if self._md_source is None:
            return
        new_w = int(getattr(self.content_size, "width", 0) or getattr(event.size, "width", 0) or 0)
        if new_w >= 20 and new_w != self._md_width:
            self._md_width = new_w
            self.update(_markdown_to_text(self._md_source, new_w))

_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")


def split_markdown_blocks(text: str) -> Tuple[List[str], str]:
    """Split ``text`` into ``(completed_blocks, active_tail)``.

    Tracks fenced code blocks so blank lines inside `` ``` `` / ``~~~`` do not
    split a code block prematurely.
    """
    src = str(text or "")
    if not src:
        return [], ""

    lines = src.splitlines(keepends=True)
    completed: List[str] = []
    buf: List[str] = []
    fence_char: Optional[str] = None
    fence_len: int = 0

    for line in lines:
        stripped = line.rstrip("\r\n")
        m = _FENCE_RE.match(stripped)
        if fence_char is None:
            if m:
                # Flush any preceding prose block before opening a fence
                if buf and any(b.strip() for b in buf):
                    completed.append("".join(buf).rstrip())
                    buf = []
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                buf.append(line)
            elif not stripped.strip():
                if buf and any(b.strip() for b in buf):
                    completed.append("".join(buf).rstrip())
                    buf = []
            else:
                buf.append(line)
        else:
            buf.append(line)
            if m and m.group(1)[0] == fence_char and len(m.group(1)) >= fence_len and not m.group(2).strip():
                completed.append("".join(buf).rstrip())
                buf = []
                fence_char = None
                fence_len = 0

    tail = "".join(buf)
    return completed, tail


def stable_length(text: str, at_least: int) -> int:
    """Length of a leading part that later text cannot change any more, or 0.

    It ends at an empty line outside of code blocks and unfinished tags, once
    ``at_least`` characters are reached.
    """
    if len(text) <= at_least:
        return 0
    pos = 0
    fence = ""
    for line in text.splitlines(keepends=True):
        if not line.endswith("\n"):
            return 0
        pos += len(line)
        m = _FENCE_RE.match(line.rstrip("\r\n"))
        if m and not fence:
            fence = m.group(1)
        elif m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
            fence = ""
        elif not fence and pos >= at_least and not line.strip() and pos < len(text):
            after = text[pos:pos + 1]
            # An indented line still belongs to the list above it.
            if after not in (" ", "\t", "\n", "\r") and text.count("<tool", 0, pos) <= text.count("</tool", 0, pos):
                return pos
    return 0


def close_open_fence(tail: str) -> str:
    """Temporarily close an unclosed fenced code block for flicker-free streaming."""
    if not tail:
        return tail
    fence_char: Optional[str] = None
    fence_len: int = 0
    for line in tail.splitlines():
        m = _FENCE_RE.match(line)
        if fence_char is None:
            if m:
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
        else:
            if m and m.group(1)[0] == fence_char and len(m.group(1)) >= fence_len and not m.group(2).strip():
                fence_char = None
                fence_len = 0
    if fence_char is not None:
        sep = "" if tail.endswith("\n") else "\n"
        return f"{tail}{sep}{fence_char * fence_len}"
    return tail


class StreamingMarkdownView(Vertical):
    """Vertical container rendering completed Markdown blocks once + active tail."""

    DEFAULT_CSS = """
    StreamingMarkdownView {
        width: 100%;
        height: auto;
        margin: 0;
        padding: 0;
    }
    StreamingMarkdownView > Static {
        width: 100%;
        height: auto;
        margin: 0;
        padding: 0;
    }
    """

    def __init__(self, initial_text: str = "", **kwargs) -> None:
        super().__init__(**kwargs)
        self._raw_markdown: str = str(initial_text or "")
        self._frozen_blocks: List[str] = []
        self._frozen_widgets: List[Static] = []
        self._tail_widget: Static = SelectableMarkdownStatic("", classes="card-body-tail")
        self._last_tail: str = ""
        self._is_error: bool = False

    def compose(self):
        yield self._tail_widget

    def on_mount(self) -> None:
        if self._frozen_widgets:
            for w in self._frozen_widgets:
                if w.parent is None and not w.is_mounted:
                    try:
                        self.mount(w, before=self._tail_widget)
                    except Exception:
                        pass
        if self._raw_markdown:
            self.update_markdown(self._raw_markdown, is_error=self._is_error)

    def _render_block_widget(self, widget: Static, block_text: str, is_error: bool = False) -> None:
        if not block_text.strip():
            if hasattr(widget, "clear_markdown_source"):
                widget.clear_markdown_source()
            widget.update("")
            widget.styles.display = "none"
            return
        widget.styles.display = "block"
        display_text = _normalize_status_emojis(block_text)
        if is_error:
            if hasattr(widget, "clear_markdown_source"):
                widget.clear_markdown_source()
            widget.update(Text(display_text, style="bold #f85149"))
            return
        try:
            if hasattr(widget, "set_markdown"):
                widget.set_markdown(display_text)
            else:
                widget.update(Markdown(display_text))
        except Exception:
            widget.update(Text(display_text, style="white"))

    def update_markdown(self, text: str, is_error: bool = False) -> None:
        src = str(text or "")
        self._raw_markdown = src
        self._is_error = bool(is_error)
        if not src.strip():
            self._reset_frozen()
            self._last_tail = ""
            self._tail_widget.update("")
            self._tail_widget.styles.display = "none"
            return

        if is_error:
            self._reset_frozen()
            self._last_tail = src
            self._render_block_widget(self._tail_widget, src, is_error=True)
            return

        blocks, tail = split_markdown_blocks(src)
        n_frozen = len(self._frozen_blocks)
        if len(blocks) < n_frozen or blocks[:n_frozen] != self._frozen_blocks:
            self._reset_frozen()
            n_frozen = 0

        new_blocks = blocks[n_frozen:]
        if new_blocks:
            for blk in new_blocks:
                w = SelectableMarkdownStatic("", classes="card-body-block")
                self._render_block_widget(w, blk, is_error=False)
                self._frozen_blocks.append(blk)
                self._frozen_widgets.append(w)
                if self.is_mounted and self._tail_widget.is_mounted:
                    try:
                        self.mount(w, before=self._tail_widget)
                    except Exception:
                        pass

        closed_tail = close_open_fence(tail) if tail.strip() else ""
        if closed_tail != self._last_tail or not self._tail_widget.is_mounted:
            self._last_tail = closed_tail
            self._render_block_widget(self._tail_widget, closed_tail, is_error=False)

    def _reset_frozen(self) -> None:
        for w in self._frozen_widgets:
            try:
                w.remove()
            except Exception:
                pass
        self._frozen_widgets.clear()
        self._frozen_blocks.clear()

    def update(self, renderable: Any = "") -> None:  # compatibility shim
        if isinstance(renderable, str):
            self.update_markdown(renderable)
        elif isinstance(renderable, Markdown) and hasattr(renderable, "markup"):
            self.update_markdown(str(renderable.markup))
        else:
            self._reset_frozen()
            self._last_tail = ""
            self._tail_widget.styles.display = "block"
            self._tail_widget.update(renderable)
