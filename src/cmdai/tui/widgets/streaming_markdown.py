"""OpenCode-style incremental block-level streaming Markdown widget.

Splits streaming Markdown into frozen completed blocks (paragraphs, headings,
lists, closed code fences) and a single active tail block. Completed blocks are
parsed and highlighted once, keeping per-frame streaming cost O(1).
"""

from __future__ import annotations

import re
from typing import Any, List, Optional, Tuple

from rich.markdown import Markdown
from rich.text import Text
from textual.containers import Vertical
from textual.widgets import Static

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
        self._tail_widget: Static = Static("", classes="card-body-tail")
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
            widget.update("")
            widget.styles.display = "none"
            return
        widget.styles.display = "block"
        if is_error:
            widget.update(Text(block_text, style="bold #f85149"))
            return
        try:
            widget.update(Markdown(block_text))
        except Exception:
            widget.update(Text(block_text, style="white"))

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
                w = Static("", classes="card-body-block")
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
        else:
            self._reset_frozen()
            self._last_tail = ""
            self._tail_widget.styles.display = "block"
            self._tail_widget.update(renderable)
