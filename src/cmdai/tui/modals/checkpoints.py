import os
import re
import time
import tempfile
from typing import Optional, List, Dict, Any
from rich.markup import escape as escape_markup
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.checkpoints import CheckpointManager, Checkpoint


def _clean_checkpoint_label(raw: str) -> str:
    """Strip tool_response/XML tags so auto-checkpoint titles show readable text."""
    txt = str(raw or "")
    txt = re.sub(r"<tool_response\b[^>]*>.*?(?:</tool_response>|$)", "", txt, flags=re.IGNORECASE | re.DOTALL)
    txt = re.sub(r"<tool_call\b[^>]*>.*?(?:</tool_call>|$)", "", txt, flags=re.IGNORECASE | re.DOTALL)
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = " ".join(txt.split()).strip()
    return txt or "Auto checkpoint"


def _split_diff_by_file(diff_text: str) -> List[Dict[str, Any]]:
    """Rozbija output `git diff` na osobne wpisy - jeden na plik.

    Zamiast pokazywac kod w modalu, trzymamy tylko metadane per plik
    (nazwa, ile dodanych/usunietych linii, ile hunkow) oraz sam
    fragment diffu, ktory zostanie wypisany do nowego okna terminala
    po kliknieciu.
    """
    entries: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if current is not None:
                entries.append(current)
            rest = line[len("diff --git "):]
            # Format: "a/<stara> b/<nowa>" - bierzemy nowa sciezke.
            path = rest.rsplit(" b/", 1)[-1] if " b/" in rest else rest.split(" ")[-1]
            current = {"path": path, "added": 0, "removed": 0, "hunks": 0, "text": [line]}
        elif current is not None:
            current["text"].append(line)
            if line.startswith("@@"):
                current["hunks"] += 1
            elif line.startswith("+") and not line.startswith("+++"):
                current["added"] += 1
            elif line.startswith("-") and not line.startswith("---"):
                current["removed"] += 1
    if current is not None:
        entries.append(current)
    return entries

CHECKPOINTS_CSS = """
CheckpointsModal {
    align: center middle;
    background: rgba(0, 0, 0, 0.72);
}

#checkpoints-dialog {
    width: 78;
    max-width: 92%;
    height: auto;
    max-height: 82%;
    background: #0d1117;
    border: none;
    padding: 1 2;
}

#checkpoints-header {
    height: 1;
    margin: 0 0 1 0;
}

#checkpoints-title {
    width: 1fr;
    color: #e6edf3;
    text-style: bold;
}

#checkpoints-esc-hint {
    width: auto;
    color: #6e7681;
}

#checkpoints-info-hint {
    height: auto;
    color: #6e7681;
    margin-bottom: 1;
}

#checkpoints-create-bar {
    height: 1;
    margin-bottom: 1;
    align: left middle;
}

#checkpoint-desc-input {
    width: 1fr;
    height: 1;
    min-height: 1;
    max-height: 1;
    background: #0d1117;
    background-tint: transparent;
    color: #e6edf3;
    border: none !important;
    outline: none !important;
    padding: 0;
    margin: 0 1 0 0;
}

#checkpoint-desc-input:focus {
    background: #0d1117;
    background-tint: transparent;
    border: none !important;
    outline: none !important;
}

#checkpoint-desc-input .input--cursor {
    background: #ffffff;
    color: #0d1117;
}

#btn-create-checkpoint {
    width: auto;
    height: 1;
    min-height: 1;
    background: #1f2d3d;
    color: #58a6ff;
    border: none !important;
    padding: 0 2;
    text-style: bold;
}

#btn-create-checkpoint:hover,
#btn-create-checkpoint:focus {
    background: #2b3d52;
    color: #ffffff;
    border: none !important;
}

#checkpoints-list {
    width: 100%;
    height: auto;
    max-height: 18;
    background: #0d1117;
    border: none;
    padding: 0;
    margin: 0;
    scrollbar-size-vertical: 0;
    scrollbar-size-horizontal: 0;
}

#checkpoints-list > .option-list--option-highlighted,
#checkpoints-list:focus > .option-list--option-highlighted,
#diff-files-list > .option-list--option-highlighted,
#diff-files-list:focus > .option-list--option-highlighted {
    background: #253449;
    color: #ffffff;
}

#diff-view-pane {
    width: 100%;
    height: auto;
    max-height: 22;
    display: none;
}

#diff-view-toolbar {
    height: 1;
    background: transparent;
    padding: 0;
    margin: 0 0 1 0;
}

#diff-back-btn,
#diff-revert-btn {
    width: auto;
    height: 1;
    min-height: 1;
    background: #0d1117;
    border: none !important;
    padding: 0 1;
    color: #58a6ff;
}

#diff-revert-btn {
    color: #f85149;
}

#diff-back-btn:hover,
#diff-revert-btn:hover {
    background: #253449;
    color: #ffffff;
}

#diff-view-head {
    width: 100%;
    height: auto;
    padding: 0;
    margin-bottom: 1;
    color: #8b949e;
}

#diff-files-list {
    width: 100%;
    height: auto;
    max-height: 16;
    background: #0d1117;
    border: none;
    padding: 0;
    margin: 0;
    scrollbar-size-vertical: 0;
    scrollbar-size-horizontal: 0;
}
"""

class CheckpointsModal(ModalScreen[None]):

    CSS = CHECKPOINTS_CSS

    BINDINGS = [
        Binding("escape", "handle_escape", "Back/Close"),
    ]

    def __init__(self, workdir: str = ".", **kwargs):
        super().__init__(**kwargs)
        self.workdir = os.path.abspath(workdir)
        self.manager = CheckpointManager(self.workdir)
        self.showing_diff: bool = False
        self.selected_checkpoint: Optional[Checkpoint] = None
        self._diff_entries: List[Dict[str, Any]] = []
        self._checkpoints: List[Checkpoint] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="checkpoints-dialog"):
            with Horizontal(id="checkpoints-header"):
                yield Static("[bold white]Checkpoints[/]", id="checkpoints-title")
                yield Static("[dim]esc[/dim]", id="checkpoints-esc-hint")

            yield Static(Text.from_markup(
                "[dim #8b949e]Checkpoints are saved automatically when the model finishes a turn"
                " — or, in Code mode, when it finishes and you accept the changes.[/]"
            ), id="checkpoints-info-hint")

            with Horizontal(id="checkpoints-create-bar"):
                yield Input(placeholder="Checkpoint name / state description...", id="checkpoint-desc-input")
                yield Button("Create checkpoint", id="btn-create-checkpoint")

            yield OptionList(id="checkpoints-list")

            with Vertical(id="diff-view-pane"):
                with Horizontal(id="diff-view-toolbar"):
                    yield Button("← back", id="diff-back-btn")
                    yield Button("Restore this checkpoint", id="diff-revert-btn")
                yield Static("", id="diff-view-head")
                yield OptionList(id="diff-files-list")

    def on_mount(self) -> None:
        self._populate_checkpoints()
        try:
            self.query_one("#checkpoints-list", OptionList).focus()
        except Exception:
            pass

    def _populate_checkpoints(self) -> None:
        ol = self.query_one("#checkpoints-list", OptionList)
        ol.clear_options()
        cps = self.manager.list_checkpoints()
        if cps:
            cps = sorted(cps, key=lambda c: c.timestamp, reverse=True)
            self._checkpoints = cps
            for c in cps:
                dot = "[#58a6ff]●[/]" if c.is_active else "[#6e7681]○[/]"
                time_s = ""
                try:
                    time_s = time.strftime("%H:%M", time.localtime(c.timestamp))
                except Exception:
                    pass
                title = _clean_checkpoint_label(c.prompt)
                short_title = title if len(title) <= 36 else title[:35] + "…"
                title_style = "bold #e6edf3" if c.is_active else "#c9d1d9"
                label_markup = (
                    f"  {dot}  [#6e7681]{time_s}[/]  "
                    f"[{title_style}]{escape_markup(short_title):<36}[/]  "
                    f"[#3fb950]+{c.stats.get('added', 0)}[/] "
                    f"[#f85149]-{c.stats.get('removed', 0)}[/]  "
                    f"[dim]({len(c.files_changed)} files)[/]"
                )
                row = Text.from_markup(label_markup)
                row.no_wrap = True
                row.overflow = "ellipsis"
                ol.add_option(Option(row, id=c.id))
            ol.highlighted = 0
        else:
            self._checkpoints = []
            ol.add_option(Option(Text.from_markup("  [dim]○  Baseline repository state[/]"), id="baseline"))
            ol.highlighted = 0

    async def _refresh_list(self) -> None:
        self._populate_checkpoints()

    @on(Button.Pressed, "#btn-create-checkpoint")
    async def on_create_checkpoint_pressed(self) -> None:
        inp = self.query_one("#checkpoint-desc-input", Input)
        val = inp.value.strip() or "Manual checkpoint"
        cp = self.manager.create_checkpoint(val)
        inp.value = ""
        await self._refresh_list()
        self.notify(f"Checkpoint created: {cp.id}")

    @on(Input.Submitted, "#checkpoint-desc-input")
    async def on_input_submitted(self) -> None:
        await self.on_create_checkpoint_pressed()

    @on(Button.Pressed, "#diff-back-btn")
    def on_back_from_diff(self) -> None:
        self._show_list_view()

    @on(Button.Pressed, "#diff-revert-btn")
    async def on_revert_pressed(self) -> None:
        if not self.selected_checkpoint:
            return
        if self.manager.revert_checkpoint(self.selected_checkpoint.id):
            self.notify(f"Checkpoint restored: {self.selected_checkpoint.id}")
            self._show_list_view()
            await self._refresh_list()
        else:
            self.notify("Failed to restore checkpoint", severity="error")

    @on(OptionList.OptionSelected, "#checkpoints-list")
    def on_checkpoint_selected(self, event: OptionList.OptionSelected) -> None:
        cid = str(event.option.id or "")
        target = next((c for c in self._checkpoints if c.id == cid), None)
        if target:
            self._show_diff_view(target)
            return
        dummy_cp = Checkpoint(
            id="baseline",
            prompt="Baseline repository state",
            timestamp=0.0,
            files_changed=[],
            stats={"added": 0, "removed": 0},
            diff="",
            is_active=False,
        )
        self._show_diff_view(dummy_cp)

    @on(OptionList.OptionSelected, "#diff-files-list")
    def on_diff_file_selected(self, event: OptionList.OptionSelected) -> None:
        idx_s = str(event.option.id or "")
        try:
            idx = int(idx_s.removeprefix("df_"))
            if 0 <= idx < len(self._diff_entries):
                self._open_diff_in_new_terminal(self._diff_entries[idx])
        except Exception:
            pass

    def _show_diff_view(self, cp: Checkpoint) -> None:
        """Show changed files list for one checkpoint."""
        self.selected_checkpoint = cp
        self.showing_diff = True
        self.query_one("#checkpoints-info-hint").styles.display = "none"
        self.query_one("#checkpoints-create-bar").styles.display = "none"
        self.query_one("#checkpoints-list").styles.display = "none"
        self.query_one("#diff-view-pane").styles.display = "block"

        entries = _split_diff_by_file(self.manager.load_diff(cp))
        if not entries:
            entries = [
                {"path": p, "added": 0, "removed": 0, "hunks": 0, "text": []}
                for p in (cp.files_changed or [])
            ]

        self._diff_entries = entries

        head = self.query_one("#diff-view-head", Static)
        total_add = sum(e["added"] for e in entries)
        total_del = sum(e["removed"] for e in entries)
        clean_title = _clean_checkpoint_label(cp.prompt or cp.id)
        head.update(
            Text.from_markup(
                f"[bold #e6edf3]{escape_markup(clean_title)}[/]  "
                f"[dim]{time.strftime('%H:%M:%S', time.localtime(cp.timestamp))}"
                f"  ·  {len(entries)} files  ·[/]  "
                f"[#3fb950]+{total_add}[/] [dim]|[/] [#f85149]-{total_del}[/]\n"
                f"[dim]Enter/click a file to open its diff in a new terminal window[/]"
            )
        )

        fol = self.query_one("#diff-files-list", OptionList)
        fol.clear_options()
        if entries:
            for idx, entry in enumerate(entries):
                row = Text.from_markup(self._file_card_markup(entry))
                row.no_wrap = True
                row.overflow = "ellipsis"
                fol.add_option(Option(row, id=f"df_{idx}"))
            fol.highlighted = 0
            fol.focus()
        else:
            fol.add_option(Option(Text("  No changed files in this checkpoint.", style="dim"), disabled=True))

    @staticmethod
    def _file_card_markup(entry: dict) -> str:
        path = entry["path"]
        parts = path.replace("\\", "/").split("/")
        short = "/".join(parts[-3:]) if len(parts) > 3 else path
        return (
            f"  [bold #e6edf3]{escape_markup(short)}[/]   "
            f"[#3fb950]+{entry['added']}[/] "
            f"[dim]|[/] "
            f"[#f85149]-{entry['removed']}[/]   "
            f"[dim]{entry['hunks']} hunk(s)[/]"
        )

    def _open_diff_in_new_terminal(self, entry: dict) -> None:
        path = entry["path"]
        stamp = f"{int(time.time())}_{abs(hash(path)) % 100000}"
        base = os.path.join(tempfile.gettempdir(), f"cmdai_diff_{stamp}")
        patch = f"{base}.patch"
        bat = f"{base}.bat"
        try:
            with open(patch, "w", encoding="utf-8", errors="replace") as fh:
                fh.write("\n".join(entry["text"]))
            with open(bat, "w", encoding="utf-8", errors="replace", newline="") as fh:
                fh.write("@echo off\r\n")
                fh.write(f"title CMDAI diff - {path[:60]}\r\n")
                fh.write(f"cd /d \"{self.workdir}\"\r\n")
                fh.write(f"more < \"{patch}\"\r\n")
                fh.write("echo.\r\n")
                fh.write("pause\r\n")
            os.startfile(bat)  # type: ignore[attr-defined]
            self.notify(f"Opened diff in a new terminal window: {path}")
        except Exception as error:
            self.notify(f"Could not open a terminal window: {error}", severity="error")

    def _show_list_view(self) -> None:
        self.showing_diff = False
        self.query_one("#diff-view-pane").styles.display = "none"
        self.query_one("#checkpoints-info-hint").styles.display = "block"
        self.query_one("#checkpoints-create-bar").styles.display = "block"
        cl = self.query_one("#checkpoints-list", OptionList)
        cl.styles.display = "block"
        cl.focus()

    def action_handle_escape(self) -> None:
        if self.showing_diff:
            self._show_list_view()
        else:
            self.dismiss()

    def action_dismiss_modal(self) -> None:
        self.action_handle_escape()
