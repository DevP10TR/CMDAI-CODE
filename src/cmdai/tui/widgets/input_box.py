from __future__ import annotations

import difflib
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from rich.markdown import Markdown
from rich.markup import escape
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Static, TextArea

from ...agent.render import (
    render_command_output,
    render_edit_diff_opencode,
    render_edit_diff_side_by_side,
    render_tool_header,
)
from ...core.capabilities import clean_model_name

from .helpers import build_diff_text_from_details

class AutoExpandingInput(TextArea):
    """Auto-expanding multi-line input matching CMDAI behavior with Submitted message and hint navigation."""

    DEFAULT_CSS = """
    AutoExpandingInput {
        scrollbar-size-vertical: 0;
        scrollbar-size-horizontal: 0;
    }
    """

    BINDINGS = [
        Binding("enter", "submit", "Submit", show=False, priority=True),
        Binding("return", "submit", "Submit", show=False, priority=True),
        Binding("ctrl+m", "submit", "Submit", show=False, priority=True),
        Binding("ctrl+j", "submit", "Submit", show=False, priority=True),
        Binding("numpad_enter", "submit", "Submit", show=False, priority=True),
        Binding("shift+enter", "insert_newline", "New line", show=False, priority=True),
        Binding("shift+return", "insert_newline", "New line", show=False, priority=True),
    ]

    @dataclass
    class Submitted(Message):
        text_area: "TextArea"
        value: str

        @property
        def control(self) -> "TextArea":
            return self.text_area

    _SHARED_HISTORY: List[str] = []
    _HISTORY_FILE: str = os.path.join(os.path.expanduser("~"), ".cmdai_prompt_history.json")

    @classmethod
    def _load_history(cls) -> None:
        if not cls._SHARED_HISTORY and os.path.exists(cls._HISTORY_FILE):
            try:
                import json
                with open(cls._HISTORY_FILE, "r", encoding="utf-8") as f:
                    cls._SHARED_HISTORY = json.load(f)[-100:]
            except Exception:
                pass

    @classmethod
    def _save_history(cls) -> None:
        try:
            import json
            with open(cls._HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(cls._SHARED_HISTORY[-100:], f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def __init__(self, **kwargs):
        super().__init__(
            soft_wrap=True,
            show_line_numbers=False,
            highlight_cursor_line=False,
            **kwargs,
        )
        self._load_history()
        self._history_idx: int = -1
        self._pasted_chunks: Dict[str, str] = {}
        self._pasted_images: Dict[str, str] = {}
        self._image_counter: int = 0

    def _attach_image_path(self, path: str) -> str:
        self._image_counter += 1
        tag = f"[image {self._image_counter}]"
        while tag in self._pasted_images:
            self._image_counter += 1
            tag = f"[image {self._image_counter}]"
        self._pasted_images[tag] = path
        self.insert(f"{tag} ")
        self._update_auto_height()
        return tag

    def _handle_multiline_paste(self, text: str) -> None:
        lines = text.splitlines()
        count = max(1, len(lines))
        unit = "line" if count == 1 else "lines"
        tag = f"[pasted {count} {unit}]"
        idx = 2
        while tag in self._pasted_chunks and self._pasted_chunks[tag] != text:
            tag = f"[pasted {count} {unit} #{idx}]"
            idx += 1
        self._pasted_chunks[tag] = text
        self.insert(tag)
        self._update_auto_height()

    def _attach_text_file(self, file_path: str) -> Optional[str]:
        try:
            if not os.path.isfile(file_path):
                return None
            if os.path.getsize(file_path) > 5 * 1024 * 1024:
                return None
            with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except Exception:
            return None
        base = os.path.basename(file_path) or "file"
        tag = f"[file: {base}]"
        idx = 2
        while tag in self._pasted_chunks and self._pasted_chunks[tag] != content:
            tag = f"[file: {base} #{idx}]"
            idx += 1
        self._pasted_chunks[tag] = content
        self.insert(f"{tag} ")
        self._update_auto_height()
        return tag

    @staticmethod
    def _read_os_clipboard() -> tuple[List[str], str]:
        """Return (copied_file_paths, clipboard_text) from OS clipboard without 5 KiB terminal limits."""
        files: List[str] = []
        text = ""
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                shell32 = ctypes.windll.shell32
                user32.OpenClipboard.argtypes = [wintypes.HWND]
                user32.OpenClipboard.restype = wintypes.BOOL
                user32.CloseClipboard.argtypes = []
                user32.CloseClipboard.restype = wintypes.BOOL
                user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
                user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
                user32.GetClipboardData.argtypes = [wintypes.UINT]
                user32.GetClipboardData.restype = wintypes.HANDLE
                kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalLock.restype = ctypes.c_void_p
                kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalUnlock.restype = wintypes.BOOL
                shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
                shell32.DragQueryFileW.restype = wintypes.UINT
                if user32.OpenClipboard(None):
                    try:
                        if user32.IsClipboardFormatAvailable(15):  # CF_HDROP
                            h_drop = user32.GetClipboardData(15)
                            if h_drop:
                                cnt = shell32.DragQueryFileW(h_drop, 0xFFFFFFFF, None, 0)
                                for i in range(min(cnt, 20)):
                                    ln = shell32.DragQueryFileW(h_drop, i, None, 0)
                                    buf = ctypes.create_unicode_buffer(ln + 1)
                                    shell32.DragQueryFileW(h_drop, i, buf, ln + 1)
                                    if buf.value:
                                        files.append(buf.value)
                        if not files and user32.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
                            h_txt = user32.GetClipboardData(13)
                            if h_txt:
                                ptr = kernel32.GlobalLock(h_txt)
                                if ptr:
                                    try:
                                        text = ctypes.wstring_at(ptr)
                                    finally:
                                        kernel32.GlobalUnlock(h_txt)
                    finally:
                        user32.CloseClipboard()
            except Exception:
                pass
        if not files and not text:
            try:
                import pyperclip
                text = pyperclip.paste() or ""
            except Exception:
                pass
        return files, text

    def _handle_pasted_payload(self, pasted: str, files: Optional[List[str]] = None) -> bool:
        from ...core.images import grab_clipboard_image_to_temp, is_image_file_path

        if files:
            handled = False
            for fp in files:
                img_p = is_image_file_path(fp)
                if img_p:
                    self._attach_image_path(img_p)
                    handled = True
                elif self._attach_text_file(fp):
                    handled = True
            if handled:
                return True

        img_path = is_image_file_path(pasted)
        if img_path:
            self._attach_image_path(img_path)
            return True

        cand_path = pasted.strip().strip('"').strip("'")
        if cand_path and "\n" not in cand_path and len(cand_path) < 400 and os.path.isfile(cand_path):
            if self._attach_text_file(cand_path):
                return True

        if not pasted.strip():
            clip_img = grab_clipboard_image_to_temp()
            if clip_img:
                self._attach_image_path(clip_img)
                return True

        lines = pasted.splitlines()
        if len(lines) >= 4 or (len(lines) >= 3 and len(pasted) > 80) or len(pasted) > 500:
            self._handle_multiline_paste(pasted)
            return True
        return False

    def render_line(self, y: int):
        strip = super().render_line(y)
        from rich.segment import Segment
        from rich.style import Style
        from textual.strip import Strip

        badge_pattern = re.compile(r"(\[pasted \d+ lines?(?: #\d+)?\]|\[file: [^\]]+\]|\[image \d+\])")
        mention_pattern = re.compile(r"(@[a-zA-Z0-9_\-\./\\]+)")
        badge_style = Style(color="#79c0ff", bgcolor="#1f3a5f", bold=True)
        image_badge_style = badge_style
        mention_style = Style(color="#58a6ff", bold=True)

        new_segments = []
        modified = False

        for seg in strip._segments:
            text = seg.text or ""
            if not text:
                new_segments.append(seg)
                continue

            if "[pasted " in text or "[file: " in text or "[image " in text:
                parts = badge_pattern.split(text)
                for part in parts:
                    if not part:
                        continue
                    if badge_pattern.match(part):
                        st = image_badge_style if part.startswith("[image ") else badge_style
                        new_segments.append(Segment(part, st))
                        modified = True
                    else:
                        if "@" in part:
                            m_parts = mention_pattern.split(part)
                            for mp in m_parts:
                                if not mp:
                                    continue
                                if mention_pattern.match(mp):
                                    new_segments.append(Segment(mp, mention_style))
                                    modified = True
                                else:
                                    new_segments.append(Segment(mp, seg.style))
                        else:
                            new_segments.append(Segment(part, seg.style))
            elif "@" in text:
                parts = mention_pattern.split(text)
                for part in parts:
                    if not part:
                        continue
                    if mention_pattern.match(part):
                        new_segments.append(Segment(part, mention_style))
                        modified = True
                    else:
                        new_segments.append(Segment(part, seg.style))
            else:
                new_segments.append(seg)

        if modified:
            return Strip(new_segments, strip.cell_length)
        return strip

    def _flush_paste_chunks(self) -> None:
        self._paste_coalesce_timer = None
        buf = list(getattr(self, "_paste_coalesce_buf", []) or [])
        self._paste_coalesce_buf = []
        if not buf:
            return
        now = time.monotonic()
        combined = "".join(buf)
        norm_combined = combined.replace("\r\n", "\n").replace("\r", "\n")
        last_ts, last_clip = getattr(self, "_last_clip_paste", (0.0, ""))
        if last_clip and (now - float(last_ts or 0.0)) < 0.5 and norm_combined and norm_combined in last_clip:
            return
        files, clip = self._read_os_clipboard()
        norm_clip = (clip or "").replace("\r\n", "\n").replace("\r", "\n")
        if norm_clip and len(norm_clip) > len(norm_combined) and (
            not norm_combined.strip() or norm_clip.startswith(norm_combined[:40])
        ):
            combined = clip
            self._last_clip_paste = (now, norm_clip)
        if not self._handle_pasted_payload(combined, files=files):
            self.insert(combined)
            self._update_auto_height()

    def enqueue_paste(self, text: str) -> None:
        """Coalesce rapid Paste events (e.g. Windows Terminal >5 KiB 'Paste anyway' chunks)."""
        if not hasattr(self, "_paste_coalesce_buf"):
            self._paste_coalesce_buf = []
        self._paste_coalesce_buf.append(str(text or ""))
        timer = getattr(self, "_paste_coalesce_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
        try:
            self._paste_coalesce_timer = self.set_timer(0.10, self._flush_paste_chunks)
        except Exception:
            self._flush_paste_chunks()

    def on_paste(self, event: events.Paste) -> None:
        event.prevent_default()
        event.stop()
        self.enqueue_paste(event.text or "")

    def action_copy(self) -> None:
        sel = self.selected_text
        if sel:
            copy_text_to_clipboard(sel)
            app = getattr(self, "app", None)
            if app:
                app.notify(f"Copied selection to clipboard ({len(sel)} chars)", title="Clipboard", timeout=2.0)
        elif self.text.strip():
            copy_text_to_clipboard(self.text)
            app = getattr(self, "app", None)
            if app:
                app.notify("Copied input text to clipboard", title="Clipboard", timeout=2.0)

    def action_submit(self) -> None:
        app = getattr(self, "app", None)
        hints_active = (
            app is not None
            and getattr(app, "_hint_input_id", None) == self.id
            and bool(getattr(app, "_hint_matches", None))
            and getattr(app, "_hint_sel", -1) >= 0
            # Slash commands are recognised by the text, @mentions by the kind
            # the dropdown was built for: the prompt around an @path is free
            # text, so it cannot be matched by a prefix.
            and (self.text.lstrip().startswith("/")
                 or getattr(app, "_hint_kind", "command") == "file")
        )
        if hints_active and hasattr(app, "_hint_execute"):
            app._hint_execute()
            return

        text = self.text.strip()
        if text:
            for tag, full_content in list(self._pasted_chunks.items()):
                if tag in text:
                    text = text.replace(tag, full_content)
            self._pasted_chunks.clear()

            submitted_images: List[str] = []
            if self._pasted_images:
                for m in re.finditer(r"\[image \d+\]", text):
                    img_p = self._pasted_images.get(m.group(0))
                    if img_p and img_p not in submitted_images:
                        submitted_images.append(img_p)
                self._pasted_images.clear()
                self._image_counter = 0

            if not self._SHARED_HISTORY or self._SHARED_HISTORY[-1] != text:
                self._SHARED_HISTORY.append(text)
                self._save_history()
            self._history_idx = -1
            self._temp_draft = ""

            self.text = ""
            self.cursor_location = (0, 0)
            self._update_auto_height()
            if app is not None:
                app._pending_user_images = submitted_images
            if self.id == "side-prompt-input":
                self.post_message(self.Submitted(self, text))
            elif app and hasattr(app, "handle_submit"):
                app.handle_submit(text)
            else:
                self.post_message(self.Submitted(self, text))

    def action_insert_newline(self) -> None:
        self.insert("\n")
        self._update_auto_height()

    def _detect_paste_burst(self, event: events.Key) -> bool:
        """Catch Windows Terminal 'Paste anyway' Console-API key floods and replace with one chip."""
        now = time.monotonic()
        suppress_until = float(getattr(self, "_burst_suppress_until", 0.0) or 0.0)
        burst_start = float(getattr(self, "_burst_start", 0.0) or 0.0)
        if now < suppress_until and (now - burst_start) < 1.5:
            self._burst_suppress_until = min(burst_start + 1.5, now + 0.08)
            event.prevent_default()
            event.stop()
            return True

        key_name = (event.key or "").lower()
        ch = getattr(event, "character", None)
        is_char = bool(ch and len(ch) == 1 and (ch.isprintable() or ch in ("\r", "\n", "\t")))
        if not is_char and key_name not in ("enter", "return", "tab", "space"):
            self._burst_times = []
            return False

        times = list(getattr(self, "_burst_times", []) or [])
        if times and (now - times[-1]) > 0.02:
            times = []
        times.append(now)
        self._burst_times = times[-8:]

        is_burst_newline = (key_name in ("enter", "return") or ch in ("\r", "\n")) and len(times) >= 2
        if len(times) >= 5 and (times[-1] - times[0]) <= 0.06:
            files, clip = self._read_os_clipboard()
            if clip or files:
                # Remove the 4 characters already typed into TextArea before the 5th triggered the burst.
                try:
                    row, col = self.cursor_location
                    if col >= 4:
                        self.delete((row, col - 4), (row, col))
                except Exception:
                    pass
                self._burst_start = now
                self._burst_suppress_until = now + 0.18
                self._burst_times = []
                if not self._handle_pasted_payload(clip, files=files):
                    if clip:
                        self.insert(clip)
                        self._update_auto_height()
                event.prevent_default()
                event.stop()
                return True
        if is_burst_newline:
            # Never submit a partial Console-API paste burst on an embedded newline.
            self.insert("\n")
            event.prevent_default()
            event.stop()
            return True
        return False

    def on_key(self, event: events.Key) -> None:
        if self._detect_paste_burst(event):
            return
        app = getattr(self, "app", None)
        hints_active = (
            app is not None
            and getattr(app, "_hint_input_id", None) == self.id
            and getattr(app, "_hint_matches", None)
            and (self.text.lstrip().startswith("/")
                 or getattr(app, "_hint_kind", "command") == "file")
        )

        key_name = (event.key or "").lower()
        if key_name in ("ctrl+v", "shift+insert"):
            from ...core.images import grab_clipboard_image_to_temp
            clip_img = grab_clipboard_image_to_temp()
            if clip_img:
                event.prevent_default()
                event.stop()
                self._attach_image_path(clip_img)
                return

        is_enter = (
            key_name in ("enter", "return", "ctrl+m", "ctrl+j", "numpad_enter", "kp_enter")
            or getattr(event, "character", None) in ("\r", "\n")
        )
        is_shift = (
            getattr(event, "shift", False)
            or "shift" in key_name
            or key_name in ("shift+enter", "shift+return")
        )

        if key_name == "backspace" and self.selection.is_empty:
            row, col = self.cursor_location
            try:
                line = self.document.get_line(row)
            except Exception:
                line = ""
            if "@" in line:
                import re
                for match in re.finditer(r"@[a-zA-Z0-9_\-\./\\]+", line):
                    m_start, m_end = match.start(), match.end()
                    if (m_start < col <= m_end) or (col == m_end + 1 and m_end < len(line) and line[m_end] == " "):
                        del_end = m_end + 1 if (m_end < len(line) and line[m_end] == " ") else m_end
                        event.prevent_default()
                        event.stop()
                        self.delete((row, m_start), (row, del_end))
                        self.cursor_location = (row, m_start)
                        self._update_auto_height()
                        if app and hasattr(app, "_hint_on_input_changed"):
                            app._hint_on_input_changed(self)
                        return

        if app and hasattr(app, "is_keybind_key"):
            if app.is_keybind_key("cycle_mode", key_name):
                event.prevent_default()
                event.stop()
                if hasattr(app, "cycle_mode"):
                    app.cycle_mode()
                return
        elif key_name in ("shift+tab", "backtab"):
            event.prevent_default()
            event.stop()
            if app and hasattr(app, "cycle_mode"):
                app.cycle_mode()
            return

        if key_name == "tab" and not hints_active and not self.text.strip():
            bound_mode = None
            if app and hasattr(app, "settings"):
                try:
                    from ...core.keybinds import get_effective_keybinds
                    bound_mode = get_effective_keybinds(app.settings).get("cycle_mode")
                except Exception:
                    bound_mode = None
            if bound_mode != "none":
                event.prevent_default()
                event.stop()
                if app and hasattr(app, "cycle_mode"):
                    app.cycle_mode()
                return

        if not hints_active:
            if key_name == "up":
                curr_row, _ = self.cursor_location
                if curr_row == 0 and self._SHARED_HISTORY:
                    event.prevent_default()
                    event.stop()
                    if self._history_idx == -1:
                        self._temp_draft = self.text
                        self._history_idx = len(self._SHARED_HISTORY)
                    if self._history_idx > 0:
                        self._history_idx -= 1
                        hist_text = self._SHARED_HISTORY[self._history_idx]
                        self.text = hist_text
                        lines = hist_text.splitlines()
                        self.cursor_location = (max(0, len(lines) - 1), len(lines[-1]) if lines else 0)
                        self._update_auto_height()
                    return

            elif key_name == "down":
                if self._history_idx != -1:
                    event.prevent_default()
                    event.stop()
                    self._history_idx += 1
                    if self._history_idx >= len(self._SHARED_HISTORY):
                        self._history_idx = -1
                        self.text = self._temp_draft
                        lines = self._temp_draft.splitlines()
                        self.cursor_location = (max(0, len(lines) - 1), len(lines[-1]) if lines else 0)
                    else:
                        hist_text = self._SHARED_HISTORY[self._history_idx]
                        self.text = hist_text
                        lines = hist_text.splitlines()
                        self.cursor_location = (max(0, len(lines) - 1), len(lines[-1]) if lines else 0)
                    self._update_auto_height()
                    return

        if hints_active:
            if key_name == "down":
                event.prevent_default()
                event.stop()
                if hasattr(app, "_hint_move"):
                    app._hint_move(1)
                return
            if key_name == "up":
                event.prevent_default()
                event.stop()
                if hasattr(app, "_hint_move"):
                    app._hint_move(-1)
                return
            if key_name == "tab":
                event.prevent_default()
                event.stop()
                if hasattr(app, "_hint_complete"):
                    app._hint_complete()
                return
            if is_enter and getattr(app, "_hint_sel", -1) >= 0:

                event.prevent_default()
                event.stop()
                if hasattr(app, "_hint_execute"):
                    app._hint_execute()
                return

        if key_name == "ctrl+c":
            event.prevent_default()
            event.stop()
            if app and hasattr(app, "action_handle_interrupt"):
                app.action_handle_interrupt()
            return

        if key_name in ("ctrl+v", "alt+v"):
            files, clip = self._read_os_clipboard()
            if self._handle_pasted_payload(clip, files=files):
                event.prevent_default()
                event.stop()
                return
            if key_name == "alt+v" and clip:
                event.prevent_default()
                event.stop()
                self.insert(clip)
                self._update_auto_height()
                return

        if key_name in ("left", "right") and app is not None:
            hovered_tool = None
            try:
                for tb in app.query(ToolBlock):
                    if getattr(tb, "is_expanded", False) and getattr(tb, "_is_mouse_hovered", False):
                        hovered_tool = tb
                        break
            except Exception:
                hovered_tool = None
            if hovered_tool is not None:
                delta = 6 if key_name == "right" else -6
                hovered_tool.shift_horizontal(delta)
                event.prevent_default()
                event.stop()
                return

        if key_name == "escape":
            event.prevent_default()
            event.stop()
            if app and hasattr(app, "action_handle_escape"):
                app.action_handle_escape()
            return

        if is_enter and not is_shift:
            event.prevent_default()
            event.stop()
            self.action_submit()
        elif is_shift and is_enter:
            event.prevent_default()
            event.stop()
            self.action_insert_newline()

    def _update_auto_height(self) -> None:
        width = self.size.width if self.size.width > 15 else 80
        total_lines = 0
        for line in self.text.split("\n"):
            total_lines += max(1, (len(line) // max(1, width - 4)) + 1)
        want_h = max(3, min(8, total_lines + 2))
        if getattr(self, "_last_auto_h", None) != want_h:
            self._last_auto_h = want_h
            self.styles.height = want_h


class HintRow(Static):
    """Row in the slash command hint dropdown matching CMDAI."""

    def __init__(self, markup: str = "", *, hint_index: int = 0, cmd: str = "", **kwargs):
        classes = kwargs.pop("classes", "")
        classes = f"cmd-hint {classes}".strip()
        super().__init__(markup, classes=classes, **kwargs)
        self.hint_index = hint_index
        self.cmd = cmd

    def set_selected(self, sel: bool) -> None:
        self.set_class(sel, "selected")
        from ..modals.help import COMMANDS_DOC
        # A file mention is not in COMMANDS_DOC; without the fallback its row
        # would render with an empty description.
        desc = COMMANDS_DOC.get(self.cmd, "file" if self.cmd.startswith("@") else "")
        if sel:
            self.update(f"[b #ffffff]{self.cmd}[/]  [#f0f6fc]{desc}[/]")
        else:
            self.update(f"[b #58a6ff]{self.cmd}[/]  [dim]{desc}[/]")

    def on_click(self, event: events.Click) -> None:
        app = getattr(self, "app", None)
        if app and hasattr(app, "_hint_select_and_execute"):
            app._hint_select_and_execute(self.cmd)


class _ActionStatic(Static):
    """Static control that never starts a Textual selection on click."""
    allow_select = False


class ApprovalBar(Horizontal):
    """Codex-style approval bar displayed in 1 clean line without borders inside #input-card."""

    DEFAULT_CSS = """
    ApprovalBar {
        width: 100%;
        height: auto;
        background: #161b22;
        border: none;
        border-bottom: solid #21262d;
        padding: 0 1;
        margin: 0;
        display: none;
        align-vertical: middle;
    }
    #approval-info {
        width: 1fr;
        height: 1;
        overflow: hidden;
        content-align: left middle;
        padding: 0;
        color: #e6edf3;
    }
    #approval-info:hover {
        color: #ffffff;
    }
    #approval-actions {
        width: 22;
        height: 1;
        align-vertical: middle;
    }
    .approval-btn {
        width: auto;
        margin-left: 1;
        min-width: 9;
        height: 1;
        border: none !important;
        padding: 0 1;
        content-align: center middle;
        text-style: bold;
    }
    #approval-btn-approve, .btn-approve {
        background: #238636;
        color: #ffffff;
    }
    #approval-btn-approve:hover, .btn-approve:hover {
        background: #2ea043;
    }
    #approval-btn-reject, .btn-reject {
        background: #b62324;
        color: #ffffff;
    }
    #approval-btn-reject:hover, .btn-reject:hover {
        background: #da3633;
    }
    """

    class ActionSelected(events.Message):
        def __init__(self, action: str, details: Optional[Dict[str, Any]] = None) -> None:
            super().__init__()
            self.action = action
            self.details = details

    def __init__(self, **kwargs):
        classes = kwargs.pop("classes", "")
        classes = f"approval-bar {classes}".strip()
        super().__init__(classes=classes, **kwargs)
        self.pending_details: Optional[Dict[str, Any]] = None
        self.label_widget = _ActionStatic("", id="approval-info")

    def compose(self):
        yield self.label_widget
        with Horizontal(id="approval-actions"):
            yield _ActionStatic("Approve", id="approval-btn-approve", classes="approval-btn btn-approve")
            yield _ActionStatic("Remove", id="approval-btn-reject", classes="approval-btn btn-reject")

    def show_request(self, details: Dict[str, Any]) -> None:
        self.pending_details = details
        action = details.get("action", "edit")
        target = details.get("path") or details.get("cmd") or "action"
        diff_info = details.get("diff_info", "")
        file_count = details.get("file_count", 1)
        files = details.get("files", [])
        if not file_count and files:
            file_count = len(files)

        lines_added = details.get("lines_added", 0)
        lines_deleted = details.get("lines_deleted", 0)

        stats_parts = []
        if lines_added or lines_deleted:
            stats_parts.append(f"+{lines_added} -{lines_deleted} lines")
        elif diff_info and ("lines" in diff_info or "+" in diff_info):
            stats_parts.append(diff_info)

        if file_count > 1:
            stats_parts.append(f"{file_count} files")
        elif file_count == 1:
            stats_parts.append("1 file")

        stats_str = " · ".join(stats_parts)
        inspect_hint = f"({stats_str} · click to inspect)" if stats_str else "(click to inspect)"

        if action == "command":
            cmd = escape(str(details.get("cmd") or target))
            t = f"[b #58a6ff]● RUN:[/] [bold white]{cmd}[/] [dim #8b949e](run command)[/]"
        elif action == "write":
            disp_target = escape(str(f"{file_count} files" if file_count > 1 else target))
            t = f"[b #3fb950]● CREATE:[/] [bold white]{disp_target}[/] [dim]{inspect_hint}[/dim]"
        else:
            disp_target = escape(str(f"{file_count} files" if file_count > 1 else target))
            t = f"[b #d29922]● EDIT:[/] [bold white]{disp_target}[/] [dim]{inspect_hint}[/dim]"

        self.label_widget.update(t)
        try:
            actions = self.query_one("#approval-actions")
            actions.styles.display = "block"
        except Exception:
            pass
        self.styles.display = "block"
        app = getattr(self, "app", None)
        if app and hasattr(app, "_sync_dock_bar_visibility"):
            app._sync_dock_bar_visibility()

    def hide_request(self) -> None:
        self.pending_details = None
        self.styles.display = "none"
        app = getattr(self, "app", None)
        if app and hasattr(app, "_sync_dock_bar_visibility"):
            app._sync_dock_bar_visibility()

    @on(events.Click, "#approval-btn-approve")
    def on_approve_click(self) -> None:
        self.post_message(self.ActionSelected("allow", self.pending_details))

    @on(events.Click, "#approval-btn-reject")
    def on_reject_click(self) -> None:
        self.post_message(self.ActionSelected("reject", self.pending_details))

    @on(events.Click, "#approval-info")
    def on_info_click(self) -> None:
        self.post_message(self.ActionSelected("diff", self.pending_details))


class QueueBar(Horizontal):
    """Queued-prompt bar displayed in 1 clean line above the TUI input card (`● QUEUE`)."""

    DEFAULT_CSS = """
    QueueBar {
        width: 100%;
        height: auto;
        background: #161b22;
        border: none;
        border-bottom: solid #21262d;
        padding: 0 1;
        margin: 0;
        display: none;
        align-vertical: middle;
    }
    #queue-info {
        width: 1fr;
        height: 1;
        overflow: hidden;
        content-align: left middle;
        padding: 0;
        color: #e6edf3;
    }
    #queue-info:hover {
        color: #ffffff;
    }
    #queue-actions {
        width: auto;
        height: 1;
        align-vertical: middle;
    }
    .queue-btn {
        width: auto;
        margin-left: 1;
        min-width: 9;
        height: 1;
        border: none !important;
        padding: 0 1;
        content-align: center middle;
        text-style: bold;
    }
    #queue-btn-send {
        background: #1b3826;
        color: #7ee787;
    }
    #queue-btn-send:hover {
        background: #234730;
        color: #ffffff;
    }
    #queue-btn-edit {
        background: #1c2430;
        color: #79c0ff;
    }
    #queue-btn-edit:hover {
        background: #253449;
        color: #ffffff;
    }
    #queue-btn-remove {
        background: #3a1d20;
        color: #f85149;
    }
    #queue-btn-remove:hover {
        background: #4d2529;
        color: #ffffff;
    }
    """

    class ActionSelected(events.Message):
        def __init__(self, action: str) -> None:
            super().__init__()
            self.action = action

    def __init__(self, **kwargs):
        classes = kwargs.pop("classes", "")
        classes = f"queue-bar {classes}".strip()
        super().__init__(classes=classes, **kwargs)
        self.label_widget = _ActionStatic("", id="queue-info")

    def compose(self):
        yield self.label_widget
        with Horizontal(id="queue-actions"):
            yield _ActionStatic("Send", id="queue-btn-send", classes="queue-btn")
            yield _ActionStatic("Edit", id="queue-btn-edit", classes="queue-btn")
            yield _ActionStatic("Remove", id="queue-btn-remove", classes="queue-btn")

    def update_queue(self, items: List[str]) -> None:
        if not items:
            self.label_widget.update("")
            self.styles.display = "none"
            return
        from rich.markup import escape as _escape_markup

        first_line = " ".join(str(items[0] or "").split())
        if len(first_line) > 46:
            first_line = first_line[:43] + "..."
        cnt = len(items)
        escaped = _escape_markup(first_line)
        if cnt == 1:
            self.label_widget.update(
                f"[b #58a6ff]● QUEUE:[/] [bold white]{escaped}[/] "
                f"[dim](waiting for turn · click to edit)[/]"
            )
        else:
            self.label_widget.update(
                f"[b #58a6ff]● QUEUE ({cnt}):[/] [bold white]{escaped}[/] "
                f"[dim](+{cnt - 1} more · click to edit)[/]"
            )
        self.styles.display = "block"

    @on(events.Click, "#queue-info")
    def on_info_click(self) -> None:
        self.post_message(self.ActionSelected("edit"))

    @on(events.Click, "#queue-btn-send")
    def on_send_click(self) -> None:
        self.post_message(self.ActionSelected("send"))

    @on(events.Click, "#queue-btn-edit")
    def on_edit_click(self) -> None:
        self.post_message(self.ActionSelected("edit"))

    @on(events.Click, "#queue-btn-remove")
    def on_remove_click(self) -> None:
        self.post_message(self.ActionSelected("remove"))


class ApprovalDiffPreview(VerticalScroll):
    """Clean inline diff viewer displayed directly in place of the input."""

    DEFAULT_CSS = """
    ApprovalDiffPreview {
        width: 100%;
        height: auto;
        max-height: 12;
        min-height: 2;
        background: #0d1117;
        border: none;
        border-top: solid #21262d;
        padding: 0 2;
        margin: 0;
        display: none;
        scrollbar-size-vertical: 0;
        scrollbar-size-horizontal: 0;
    }
    #approval-diff-text {
        width: 100%;
        height: auto;
        color: #e6edf3;
    }
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("id", "approval-diff-preview")
        super().__init__(**kwargs)
        self.diff_widget = Static("", id="approval-diff-text")

    def compose(self) -> ComposeResult:
        yield self.diff_widget

    def show_diff(self, diff_text: str) -> None:
        t = Text()
        for line in diff_text.splitlines():
            if line.startswith("+++") or line.startswith("---"):
                t.append(line + "\n", style="bold #8b949e")
            elif line.startswith("+"):
                t.append(line + "\n", style="#7ee787")
            elif line.startswith("-"):
                t.append(line + "\n", style="#f85149")
            elif line.startswith("@@"):
                t.append(line + "\n", style="bold #58a6ff")
            else:
                t.append(line + "\n", style="#8b949e")
        self.diff_widget.update(t)
        self.styles.display = "block"
        self.scroll_to(y=0, animate=False)

    def hide_diff(self) -> None:
        self.styles.display = "none"
        self.diff_widget.update("")
