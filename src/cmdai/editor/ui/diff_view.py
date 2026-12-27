"""Widok diffa w edytorze: lista wszystkich zmienionych plikow + split.

Uklad jest portem modala `/diff` z CLI (`src/cmdai/tui/modals/diff.py`):

    Diff: relpath  (M)  +12 -3                    3 files
    +----------------+---------------------------------------------+
    | CHANGED FILES  | # HEAD             # WORKING TREE            |
    | M file.py      | 1 ...              1 ...                    |
    | A new.py       | ...                ...                      |
    +----------------+---------------------------------------------+
    | [ Keep (E) ]                            [ Revert (R) ]       |

Akcje sa na dole (jak stopka modala w CLI), a `R` najpierw pokazuje
potwierdzenie w tej samej stopce. Domyslnie liczymy diff leniwie, po
wybraniu pliku z listy, zeby otwarcie repo z duza liczba zmian nie
blokowalo UI.
"""
from __future__ import annotations

import asyncio
import difflib
import os
from typing import Dict, List, Optional, Tuple

from rich.table import Table
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

from cmdai.core.project_scope import (
    compute_single_file_diff,
    get_safe_git_root,
    list_safe_changed_files,
)
from .theme import (
    BG_BAR,
    BG_HOVER,
    BG_SURFACE,
    BLUE,
    BORDER,
    BORDER_STRONG,
    DIFF_ADD_BG,
    DIFF_ADD_GUTTER,
    DIFF_DEL_BG,
    DIFF_DEL_GUTTER,
    GREEN,
    GREEN_BG,
    GREEN_BG_HOVER,
    GREEN_BRIGHT,
    RED,
    RED_BG,
    RED_BG_HOVER,
    SELECTION_BG,
    TEXT_BODY,
    TEXT_FAINT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    YELLOW,
)

_STATUS_BADGE = {
    "M": ("M", BLUE),
    "A": ("A", GREEN),
    "D": ("D", RED),
    "CLEAN": ("\u2714", BLUE),
}

_STATUS_LABEL = {
    "M": ("MODIFIED", YELLOW),
    "A": ("NEW FILE", GREEN),
    "D": ("DELETED", RED),
    "CLEAN": ("CLEAN", BLUE),
    "E": ("ERROR", RED),
}


def _normalize_status(status: str) -> str:
    raw = (status or "M").strip().upper()
    if raw in ("??", "?", "A", "AM", "UA"):
        return "A"
    if "D" in raw:
        return "D"
    return "M"


DIFF_VIEW_CSS = f"""
EditorFileDiffPane {{
    width: 100%;
    height: 1fr;
    background: {BG_SURFACE};
    color: {TEXT_BODY};
}}

EditorFileDiffPane.hidden {{
    display: none;
}}

#diff-header {{
    height: 1;
    width: 100%;
    background: {BG_SURFACE};
    padding: 0 1;
    align: left middle;
}}

#diff-title {{
    width: 1fr;
    height: 1;
    text-wrap: nowrap;
    text-overflow: ellipsis;
    overflow: hidden;
    content-align: left middle;
}}

#diff-body {{
    width: 100%;
    height: 1fr;
}}

#diff-sidebar {{
    width: 36;
    min-width: 24;
    max-width: 44;
    height: 100%;
    background: {BG_SURFACE};
    border-right: solid {BORDER};
    padding: 0;
}}

#diff-sidebar-title {{
    height: 1;
    color: {TEXT_MUTED};
    text-style: bold;
    padding: 0 1;
}}

#diff-file-list {{
    width: 100%;
    height: 1fr;
    background: {BG_SURFACE};
    border: none;
    padding: 0;
    margin: 0;
    scrollbar-size-vertical: 1;
    scrollbar-color: {BORDER_STRONG};
    scrollbar-background: {BG_SURFACE};
}}

#diff-file-list:focus {{
    border: none;
}}

#diff-file-list > .option-list--option {{
    background: {BG_SURFACE};
    color: {TEXT_SECONDARY};
}}

#diff-file-list > .option-list--option-hover {{
    background: {BG_HOVER};
    color: {TEXT_BODY};
}}

#diff-file-list > .option-list--option-highlighted {{
    background: {SELECTION_BG} !important;
    color: #ffffff !important;
    text-style: bold;
}}

#diff-main {{
    width: 1fr;
    height: 100%;
    background: {BG_SURFACE};
}}

#diff-scroll {{
    width: 100%;
    height: 1fr;
    background: {BG_SURFACE};
    padding: 0 1;
    scrollbar-size-vertical: 1;
    scrollbar-size-horizontal: 1;
    scrollbar-color: {BORDER_STRONG};
    scrollbar-background: {BG_SURFACE};
}}

#diff-body-content {{
    width: 100%;
    height: auto;
}}

#diff-footer {{
    height: 2;
    width: 100%;
    background: {BG_SURFACE};
    border-top: solid {BORDER};
    padding: 0;
}}

.diff-action {{
    height: 1;
    min-height: 1;
    min-width: 0;
    width: 1fr;
    border: none !important;
    padding: 0 2;
    text-style: bold;
}}

#diff-keep {{
    background: {GREEN_BG};
    color: {GREEN_BRIGHT};
}}

#diff-keep:hover {{
    background: {GREEN_BG_HOVER};
    color: #ffffff;
}}

#diff-revert {{
    background: {RED_BG};
    color: {RED};
    margin-left: 1;
}}

#diff-revert:hover {{
    background: {RED_BG_HOVER};
    color: #ffffff;
}}

#diff-cancel {{
    background: {BG_HOVER};
    color: {TEXT_BODY};
    margin-left: 1;
    display: none;
}}

#diff-cancel:hover {{
    background: {BORDER_STRONG};
    color: #ffffff;
}}
"""


class EditorFileDiffPane(Vertical):
    """Review sheet: all changed files on the left, split diff on the right."""

    can_focus = True
    COLUMNS = ("HEAD", "WORKING TREE")

    BINDINGS = [
        Binding("e", "edit_file", "Edit", show=False),
        Binding("r", "request_revert", "Revert", show=False),
        Binding("y", "confirm_revert", "Confirm", show=False),
        Binding("escape", "close_diff", "Back", show=False),
        Binding("f5", "refresh", "Refresh", show=False),
    ]

    DEFAULT_CSS = DIFF_VIEW_CSS

    class SwitchToEdit(Message):
        def __init__(self, filepath: str) -> None:
            super().__init__()
            self.filepath = filepath

    class RevertRequested(Message):
        def __init__(self, filepath: str, original_text: str) -> None:
            super().__init__()
            self.filepath = filepath
            self.original_text = original_text

    class SelectionChanged(Message):
        pass

    def __init__(self, workdir: str = ".", **kwargs):
        super().__init__(**kwargs)
        self.workdir = os.path.abspath(workdir)
        # Changed files are listed for the whole repository, not only for
        # the directory a `--diff <file>` launch happened to start in.
        self.diff_root = get_safe_git_root(self.workdir) or self.workdir
        self.current_file: Optional[str] = None
        self.current_status: str = "M"
        self.current_added: int = 0
        self.current_deleted: int = 0
        self._files: List[Tuple[str, str]] = []
        self._last_diff_data: Dict[str, object] = {}
        self._selected_index: Optional[int] = None
        self._confirming = False
        self._files_token = 0
        self._load_token = 0

    # --- public API -----------------------------------------------------

    @property
    def confirming(self) -> bool:
        return self._confirming

    @property
    def file_count(self) -> int:
        return len(self._files)

    @property
    def last_diff_data(self) -> Dict[str, object]:
        return dict(self._last_diff_data)

    def open_with(self, filepath: str) -> None:
        self.current_file = os.path.abspath(filepath)
        self._last_diff_data = {}
        self._confirming = False
        self._update_footer()
        self.refresh_files(select=self.current_file)
        self.call_after_refresh(self._focus_list)

    def open_root(self) -> None:
        """Review mode without a preselected file (e.g. `editor --diff .`)."""
        self.current_file = None
        self.current_status = "M"
        self.current_added = 0
        self.current_deleted = 0
        self._last_diff_data = {}
        self._confirming = False
        self._update_footer()
        self.refresh_files(select=None)
        self.call_after_refresh(self._focus_list)

    def refresh_files(self, select: Optional[str] = None) -> None:
        if select:
            self.current_file = os.path.abspath(select)
        self._files_token += 1
        token = self._files_token
        self._render_message("Scanning changes\u2026")
        self.run_worker(
            self._reload_files(token), group="diff-files", exclusive=True
        )

    # --- compose --------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="diff-header"):
            yield Static("", id="diff-title")
        with Horizontal(id="diff-body"):
            with Vertical(id="diff-sidebar"):
                yield Static("CHANGED FILES", id="diff-sidebar-title")
                yield OptionList(id="diff-file-list")
            with Vertical(id="diff-main"):
                with VerticalScroll(id="diff-scroll"):
                    yield Static("", id="diff-body-content")
        with Horizontal(id="diff-footer"):
            yield Button("Keep (E)", id="diff-keep", classes="diff-action")
            yield Button("Revert (R)", id="diff-revert", classes="diff-action")
            yield Button("Cancel (Esc)", id="diff-cancel", classes="diff-action")

    def on_mount(self) -> None:
        self._update_footer()

    def _focus_list(self) -> None:
        try:
            self.query_one("#diff-file-list", OptionList).focus()
        except Exception:
            pass

    # --- data -----------------------------------------------------------

    def _rel_of(self, path: str) -> str:
        try:
            rel = os.path.relpath(path, self.diff_root)
        except ValueError:
            rel = os.path.basename(path)
        return rel.replace("\\", "/")

    async def _reload_files(self, token: int) -> None:
        root = self.diff_root
        try:
            changed = await asyncio.to_thread(list_safe_changed_files, root)
        except Exception:
            changed = []
        if token != self._files_token:
            return

        files: List[Tuple[str, str]] = []
        seen = set()
        for rel, status in changed:
            rel_n = rel.replace("\\", "/")
            if os.path.isdir(os.path.join(root, rel_n)):
                # Git collapses an untracked directory into one `?? dir/`
                # entry; a directory has no diff, so it would only be noise.
                continue
            files.append((rel_n, _normalize_status(status)))
            seen.add(rel_n)

        current_rel = self._rel_of(self.current_file) if self.current_file else None
        if current_rel and current_rel not in seen:
            files.insert(0, (current_rel, "CLEAN"))

        self._files = files
        index = 0
        if current_rel:
            for i, (rel, _st) in enumerate(files):
                if rel == current_rel:
                    index = i
                    break
        self._populate_list(index)

        if not files:
            self._selected_index = None
            self._render_message("No uncommitted changes vs HEAD")
            self._update_title()
            self.post_message(self.SelectionChanged())
            return

        self._select_index(index, force=True)

    def _populate_list(self, highlighted: int = 0) -> None:
        ol = self.query_one("#diff-file-list", OptionList)
        ol.clear_options()
        for i, (rel, status) in enumerate(self._files):
            ol.add_option(Option(self._file_prompt(rel, status), id=f"diff-file-{i}"))
        if self._files:
            ol.highlighted = max(0, min(highlighted, len(self._files) - 1))

    def _file_prompt(self, rel: str, status: str) -> Text:
        badge, color = _STATUS_BADGE.get(status, (status or "M", TEXT_SECONDARY))
        text = Text()
        text.append(f" {badge} ", style=f"bold {color}")
        name = os.path.basename(rel) or rel
        parent = os.path.dirname(rel)
        text.append(name, style=f"bold {TEXT_PRIMARY}")
        if parent:
            text.append(f"  {parent}", style=TEXT_MUTED)
        return text

    def _select_index(self, index: int, force: bool = False) -> None:
        if not (0 <= index < len(self._files)):
            return
        if self._selected_index == index and not force and self._last_diff_data:
            return
        self._selected_index = index
        rel, status = self._files[index]
        path = os.path.abspath(os.path.join(self.diff_root, rel))
        self.current_file = path
        self.current_status = status
        self.current_added = 0
        self.current_deleted = 0
        self._last_diff_data = {}
        self._confirming = False
        self._update_footer()
        self._load_token += 1
        token = self._load_token
        self._render_message("Loading diff\u2026")
        self._update_title()
        self.post_message(self.SelectionChanged())
        self.run_worker(
            self._load_diff(path, token), group="diff-file", exclusive=True
        )

    async def _load_diff(self, path: str, token: int) -> None:
        try:
            data = await asyncio.to_thread(
                compute_single_file_diff, path, self.diff_root
            )
        except Exception as exc:
            data = {
                "filepath": path,
                "relpath": self._rel_of(path),
                "status": "E",
                "added": 0,
                "deleted": 0,
                "original_text": "",
                "current_text": f"Cannot read file: {exc}",
                "diff_lines": [],
            }
        if token != self._load_token:
            return
        self._last_diff_data = data
        self.current_status = str(data.get("status", "M"))
        self.current_added = int(data.get("added", 0) or 0)
        self.current_deleted = int(data.get("deleted", 0) or 0)
        self._render_current()
        self._update_title()
        self.post_message(self.SelectionChanged())

    # --- render ---------------------------------------------------------

    def _render_message(self, message: str) -> None:
        body = self.query_one("#diff-body-content", Static)
        body.update(Text(message, style=TEXT_SECONDARY))

    def _update_title(self) -> None:
        title = Text(no_wrap=True, overflow="ellipsis")
        title.append("Diff: ", style=f"bold {BLUE}")
        if not self.current_file:
            title.append("no file", style=TEXT_SECONDARY)
        else:
            rel = str(
                self._last_diff_data.get("relpath") or self._rel_of(self.current_file)
            )
            title.append(rel, style=f"bold {TEXT_PRIMARY}")
            label, color = _STATUS_LABEL.get(
                self.current_status, (self.current_status, TEXT_SECONDARY)
            )
            title.append("  ")
            title.append(label, style=f"bold {color}")
            title.append("  ")
            title.append(f"+{self.current_added}", style=f"bold {GREEN}")
            title.append(" ")
            title.append(f"-{self.current_deleted}", style=f"bold {RED}")
            title.append(f"   {len(self._files)} files", style=TEXT_MUTED)
        self.query_one("#diff-title", Static).update(title)

    def _render_current(self) -> None:
        data = self._last_diff_data
        if not data:
            return
        status = str(data.get("status", "M"))
        if status == "E":
            lines = data.get("diff_lines") or []
            message = str(lines[0]) if lines else "Cannot read file"
            self._render_message(message)
            return
        if status == "CLEAN" or not data.get("diff_lines"):
            self._render_clean(data)
        else:
            body = self.query_one("#diff-body-content", Static)
            body.update(self._build_split_renderable(data))

    def _render_clean(self, data: Dict[str, object]) -> None:
        out = Text()
        out.append("No changes vs HEAD \u2014 file preview\n\n", style=f"bold {GREEN}")
        current = str(data.get("current_text", ""))
        for index, line in enumerate(current.splitlines(), start=1):
            out.append(f"{index:4d} \u2502 ", style=TEXT_FAINT)
            out.append(f"{line}\n", style=TEXT_BODY)
        self.query_one("#diff-body-content", Static).update(out)

    def _build_split_renderable(self, data: Dict[str, object]) -> Table:
        table = Table(
            show_header=True,
            header_style=f"bold {TEXT_MUTED} on {BG_BAR}",
            expand=True,
            box=None,
            show_edge=False,
            padding=(0, 1),
        )
        table.add_column("#", width=5, style=TEXT_FAINT, justify="right", no_wrap=True)
        table.add_column(self.COLUMNS[0], ratio=1, overflow="fold")
        table.add_column("#", width=5, style=TEXT_FAINT, justify="right", no_wrap=True)
        table.add_column(self.COLUMNS[1], ratio=1, overflow="fold")

        orig_lines = str(data.get("original_text", "")).splitlines()
        curr_lines = str(data.get("current_text", "")).splitlines()
        matcher = difflib.SequenceMatcher(None, orig_lines, curr_lines)

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for o_idx, c_idx in zip(range(i1, i2), range(j1, j2)):
                    table.add_row(
                        Text(str(o_idx + 1), style=TEXT_FAINT),
                        Text(orig_lines[o_idx], style=TEXT_SECONDARY),
                        Text(str(c_idx + 1), style=TEXT_FAINT),
                        Text(curr_lines[c_idx], style=TEXT_SECONDARY),
                    )
            elif tag == "replace":
                max_len = max(i2 - i1, j2 - j1)
                for k in range(max_len):
                    o_idx = i1 + k if i1 + k < i2 else None
                    c_idx = j1 + k if j1 + k < j2 else None
                    o_num = (
                        Text(
                            str(o_idx + 1),
                            style=f"{DIFF_DEL_GUTTER} on {DIFF_DEL_BG}",
                        )
                        if o_idx is not None
                        else Text("")
                    )
                    o_txt = (
                        Text(
                            f"- {orig_lines[o_idx]}",
                            style=f"{TEXT_PRIMARY} on {DIFF_DEL_BG}",
                        )
                        if o_idx is not None
                        else Text("")
                    )
                    c_num = (
                        Text(
                            str(c_idx + 1),
                            style=f"{DIFF_ADD_GUTTER} on {DIFF_ADD_BG}",
                        )
                        if c_idx is not None
                        else Text("")
                    )
                    c_txt = (
                        Text(
                            f"+ {curr_lines[c_idx]}",
                            style=f"{TEXT_PRIMARY} on {DIFF_ADD_BG}",
                        )
                        if c_idx is not None
                        else Text("")
                    )
                    table.add_row(o_num, o_txt, c_num, c_txt)
            elif tag == "delete":
                for o_idx in range(i1, i2):
                    table.add_row(
                        Text(
                            str(o_idx + 1),
                            style=f"{DIFF_DEL_GUTTER} on {DIFF_DEL_BG}",
                        ),
                        Text(
                            f"- {orig_lines[o_idx]}",
                            style=f"{TEXT_PRIMARY} on {DIFF_DEL_BG}",
                        ),
                        Text(""),
                        Text(""),
                        style=f"on {DIFF_DEL_BG}",
                    )
            elif tag == "insert":
                for c_idx in range(j1, j2):
                    table.add_row(
                        Text(""),
                        Text(""),
                        Text(
                            str(c_idx + 1),
                            style=f"{DIFF_ADD_GUTTER} on {DIFF_ADD_BG}",
                        ),
                        Text(
                            f"+ {curr_lines[c_idx]}",
                            style=f"{TEXT_PRIMARY} on {DIFF_ADD_BG}",
                        ),
                        style=f"on {DIFF_ADD_BG}",
                    )
        return table

    # --- footer / actions ----------------------------------------------

    def _update_footer(self) -> None:
        try:
            keep = self.query_one("#diff-keep", Button)
            revert = self.query_one("#diff-revert", Button)
            cancel = self.query_one("#diff-cancel", Button)
        except Exception:
            return
        if self._confirming:
            keep.display = False
            revert.label = "Yes, revert (Y)"
            cancel.display = True
        else:
            keep.display = True
            revert.label = "Revert (R)"
            cancel.display = False

    def action_edit_file(self) -> None:
        if self.current_file:
            self.post_message(self.SwitchToEdit(self.current_file))

    def action_request_revert(self) -> None:
        if not self.current_file or not self._last_diff_data or self._confirming:
            return
        self._confirming = True
        self._update_footer()

    def action_confirm_revert(self) -> None:
        if not self._confirming:
            return
        self._confirming = False
        self._update_footer()
        if not self.current_file or "original_text" not in self._last_diff_data:
            return
        original = str(self._last_diff_data.get("original_text", ""))
        self.post_message(self.RevertRequested(self.current_file, original))

    def action_cancel_confirm(self) -> None:
        if not self._confirming:
            return
        self._confirming = False
        self._update_footer()

    def action_close_diff(self) -> None:
        if self._confirming:
            self.action_cancel_confirm()
            return
        self.action_edit_file()

    def action_refresh(self) -> None:
        self.refresh_files()

    @on(OptionList.OptionHighlighted, "#diff-file-list")
    def _on_file_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        self._select_index(event.option_index)

    @on(OptionList.OptionSelected, "#diff-file-list")
    def _on_file_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._select_index(event.option_index, force=True)

    @on(Button.Pressed, "#diff-keep")
    def _on_keep_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_edit_file()

    @on(Button.Pressed, "#diff-revert")
    def _on_revert_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self._confirming:
            self.action_confirm_revert()
        else:
            self.action_request_revert()

    @on(Button.Pressed, "#diff-cancel")
    def _on_cancel_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_cancel_confirm()
