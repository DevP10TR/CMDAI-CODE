"""`/automations`: scheduled agent runs, on full screens that look like /settings.

The list opens one page per automation with everything about it: when it runs,
what it should do, how, and what can be done with it now.
"""

from __future__ import annotations

import calendar
import os
import re
import threading
import time
import webbrowser
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from rich.markdown import Markdown
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Region
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, RichLog, Static, TextArea
from textual.widgets.option_list import Option

from cmdai.core import folder_window
from cmdai.tui.widgets.helpers import copy_text_to_clipboard

from . import automations as au
from . import background, cloud, servers
from .choices import INTERVALS, OLD_REPEAT, PROJECT, REPEAT, VALUE_HELP, WEEK, join_schedule, split_schedule
from .style import STYLE

_TEXT, _DIM, _MUTED, _ERROR = "#c9d1d9", "#8b949e", "#6e7681", "#f85149"

_CHOICES: Dict[str, Tuple[str, Dict[str, str]]] = {
    "access": ("What it may do", au.ACCESS),
    "apply": ("When it finishes", au.APPLY),
}

# One plain sentence for every setting and button, always shown next to it.
_HELP: Dict[str, str] = {
    "repeat": "On one date from the calendar, every day, every week or every month.",
    "date": "The day it runs. Enter opens the calendar.",
    "days": "It runs on this day every week.",
    "day": "It runs on this day every month.",
    "every": "The time between two runs.",
    "cron": "An older kind of schedule. Choose another one under How often.",
    "time": "The time it starts. Enter lets you choose the hour and minutes.",
    "where": "On this computer it must stay on. On GitHub or your server it may be off.",
    "model": "The AI that does the work.",
    "project": "A folder here, a copy of it in the cloud, or a repository on GitHub.",
    "workdir": "The project it works on. Enter lets you choose another one.",
    "branch": "Every run starts from the newest files of this branch.",
    "access": "Only look, change files, or also run commands such as tests.",
    "apply": "Ask you before it saves its changes, or save them by itself.",
    "notify": "Windows shows you a message when it finishes.",
    "view": "Opens the diff editor. There you decide about the changes.",
    "pull": "Shows the pull request with these changes on github.com.",
    "f-name": "The name you see in the list and in messages.",
    "f-prompt": "Say in your own words what the agent should do.",
    # Buttons
    "edit": "Change its name, task, time and settings.",
    "improve": "The AI model corrects the task above and gives it a fitting name.",
    "original": "Takes back what CMDAI CODE wrote.",
    "web": "Shows this run on github.com.",
    "no": "",
    "yes": "",
    "create": "Saves the new automation. You can change everything later.",
    "save": "Saves everything and goes back.",
    "run": "Starts it right now, without waiting for its time.",
    "stop": "Stops the current run after the step it is doing.",
    "chat": "Shows everything it did, step by step. Esc brings you back here.",
    "pause": "It stops starting by itself until you press Resume.",
    "resume": "It starts by itself again at its time.",
    "report": "What the agent said at the end. The arrows scroll it.",
    "undo": "Takes these changes out of your project again.",
    "delete": "Deletes this automation and its results. Your project stays.",
}
def _row(label: str, value: str = "", id: str = "", style: str = _TEXT, note: str = "") -> Option:
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(f"  {label:<30}" if value else f"  {label}", style=style)
    line.append(value, style=_DIM)
    if note:
        line.append(f"\n  {note}", style=_DIM)
    return Option(line, id=id or None)  # Only one row may have a given id.


def _place_note(place: str, workdir: str) -> str:
    if au.repo_of(workdir)[0] and place != "local":
        return "Also works with this computer off."
    return VALUE_HELP["where"][place.partition(":")[0]]


def _heading(label: str) -> Option:
    return Option(Text(label, style=f"bold {_MUTED}"), disabled=True)


def _hints(**keys: str) -> Text:
    """The line at the bottom, like in the other windows: a key and what it does."""
    line = Text()
    for key, meaning in keys.items():
        line.append("   " if line else "").append(key.replace("_", "+"), style=_DIM).append(f" {meaning}", style=_MUTED)
    return line


def use_style(app: Any) -> None:
    """Add the look of these windows to the app. Call it before opening one."""
    if not app.stylesheet.has_source("cmdai_automations", "STYLE"):
        app.stylesheet.add_source(STYLE, read_from=("cmdai_automations", "STYLE"))
        app.stylesheet.reparse()
        app.stylesheet.update(app)


class _ListModal(ModalScreen[Optional[str]]):
    """Shared list handling: wrap-around arrows that skip headings."""

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Back", priority=True),
        Binding("up", "move(-1)", "", show=False, priority=True),
        Binding("down", "move(1)", "", show=False, priority=True),
    ]

    @property
    def listing(self) -> OptionList:
        return self.query_one("#modal-list", OptionList)

    def selected(self) -> str:
        index = self.listing.highlighted
        return "" if index is None else str(self.listing.get_option_at_index(index).id or "")

    def action_move(self, delta: int) -> None:
        count = self.listing.option_count
        index = self.listing.highlighted
        if index is None:
            index = -1 if delta > 0 else 0
        for _ in range(count):
            index = (index + delta) % count
            if not self.listing.get_option_at_index(index).disabled:
                self.listing.highlighted = index
                return

    def fill(self, rows: List[Option], keep: str = "") -> None:
        self.listing.clear_options()
        self.listing.add_options(rows)
        ids = [r.id for r in rows]
        if keep in ids:
            self.listing.highlighted = ids.index(keep)
        else:
            self.listing.highlighted = next((i for i, r in enumerate(rows) if not r.disabled), None)


class _FormModal(ModalScreen[Optional[List[str]]]):
    """A few labelled fields and one button, like Add MCP Server. Returns what was typed."""

    BINDINGS = [
        Binding("escape", "close", "Back", priority=True),
        Binding("up", "app.focus_previous", "", show=False, priority=True),
        Binding("down", "app.focus_next", "", show=False, priority=True),
        Binding("ctrl+y", "copy", "", show=False, priority=True),
    ]

    def __init__(self, title: str, text: str, fields: List[Tuple[str, str, str]], yes: str, line: str = "", hidden: bool = False) -> None:
        super().__init__()
        self.form_title, self.text, self.fields, self.yes, self.line, self.hidden = title, text, fields, yes, line, hidden

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(Text(self.form_title, style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            with VerticalScroll(id="question-scroll", can_focus=False):
                yield Static(Text(self.text, style=_DIM), id="request-note")
                if self.line:
                    yield Static(Text(self.line, style=_TEXT), id="form-line")
            with Vertical(id="mcp-add-form"):
                for label, example, value in self.fields:
                    yield Static(Text(label, style=_MUTED), classes="mcp-add-label")
                    yield Input(value=value, placeholder=example, password=self.hidden, classes="form-field")
            yield Button(self.yes, id="mcp-add-save-btn")
            yield Static(_hints(Enter=self.yes, **({"Ctrl_Y": "Copy the line"} if self.line else {})), id="automations-info")

    def on_mount(self) -> None:
        inputs = list(self.query(Input))
        next((i for i in inputs if not i.value), inputs[0]).focus()

    def action_copy(self) -> None:
        if self.line and copy_text_to_clipboard(self.line):
            self.app.notify("The line is copied.", title="Automations", timeout=3.0)

    def action_close(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    @on(Button.Pressed)
    def _send(self, event: Any) -> None:
        event.stop()
        typed = [i.value.strip() for i in self.query(Input)]
        if all(typed):
            self.dismiss(typed)
        else:
            list(self.query(Input))[typed.index("")].focus()


def _tree(files: List[str]) -> List[str]:
    """Paths as lines, every folder once and its files under it."""
    lines: List[str] = []
    open_folders: List[str] = []
    for path in sorted(files, key=lambda f: ("/" not in f, f.lower())):
        *folders, name = path.split("/")
        same = 0
        while same < min(len(folders), len(open_folders)) and folders[same] == open_folders[same]:
            same += 1
        lines += [f"{'  ' * (depth + 1)}{folders[depth]}/" for depth in range(same, len(folders))]
        open_folders = folders
        lines.append(f"{'  ' * (len(folders) + 1)}{name}")
    return lines


class _SendModal(_ListModal):
    """Every file that would leave the computer. Dismisses with "send" on a yes."""

    def __init__(self, plan: Dict[str, Any]) -> None:
        super().__init__()
        self.plan = plan

    def compose(self) -> ComposeResult:
        project = self.plan.get("project")
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            if project:
                with Horizontal(id="modal-header"):
                    yield Static(Text("Work on this repository?", style="bold white"), id="modal-title")
                    yield Static("[dim]esc[/]", id="modal-esc")
                yield OptionList(id="modal-list")
                yield Static(Text(
                    f"{project}\n\nEvery run takes the newest files from there"
                    f"{', with a key that can only read this one repository' if self.plan['private'] else ''}. The agent works on a copy. "
                    "Its changes go there as a pull request, and only when you say so.\n\n"
                    f"Your {self.plan['provider']} API key is stored in {self.plan['repo']} as an encrypted secret, and the agent can use it. "
                    "A separate key only for this is safest.", style=_DIM), id="automations-info")
                return
            with Horizontal(id="modal-header"):
                yield Static(Text(f"Send this project to {'your server' if '@' in self.plan['repo'] else 'GitHub'}?", style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield OptionList(id="modal-list")
            yield Static(Text(
                f"The folder {self.plan['folder']} goes to {self.plan['repo']}{'' if '@' in self.plan['repo'] else ', visible only to you'}. "
                f"Your {self.plan['provider']} API key is stored there "
                f"{'in a file only that user can read' if '@' in self.plan['repo'] else 'as an encrypted secret'}, and the agent can use it. A separate key only for this is safest.",
                style=_DIM), id="automations-info")

    def on_mount(self) -> None:
        if self.plan.get("project"):
            self.fill([_row("Yes, work on it", id="send"), _row("Cancel", id="cancel")], "send")
            self.listing.focus()
            return
        files, skipped, shown = self.plan["files"], self.plan["skipped"], 1000
        size = self.plan["bytes"]
        size = f"{size / 1_048_576:.1f} MB" if size > 104_857 else f"{-(-size // 1024)} KB"
        rows = [_row("Send", f"{len(files)} file{'' if len(files) == 1 else 's'}, {size}", id="send"), _row("Cancel", id="cancel")]
        if skipped:
            rows += [_heading("Stays here: keys, passwords or very large files")] + [_row(f) for f in skipped[:shown]]
        rows += [_heading("Files that are sent"), _row(f"{self.plan['folder']}/", style=f"bold {_TEXT}")] + [_row(line) for line in _tree(files[:shown])]
        if len(files) > shown:
            rows.append(_row(f"and {len(files) - shown} more"))
        self.fill(rows, "send")
        self.listing.focus()

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id:
            self.dismiss(str(event.option.id))

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


class _PickModal(_ListModal):
    """A drop-down: dismisses with the chosen key. With ``many`` Enter switches
    entries on and off, and closing returns all that are on."""

    def __init__(self, title: str, names: Dict[str, str], current: Any, many: bool = False,
                 notes: Optional[Dict[str, str]] = None, find: bool = False) -> None:
        super().__init__()
        self.notes = notes or {}
        self.find, self.search = find, ""  # a long list: typing makes it shorter
        self.pick_title, self.names, self.current, self.many = title, names, current, many
        self.beside = False
        if many:
            self.current = list(current)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(Text(self.pick_title, style="bold white"), id="modal-title")
                yield Static("[dim]esc done[/]" if self.many else "[dim]esc[/]", id="modal-esc")
            yield OptionList(id="modal-list")
            yield Static("", id="automations-info")

    @on(OptionList.OptionHighlighted)
    def _marked(self) -> None:
        text = Text()
        note = "" if self.beside else self.notes.get(self.selected(), "")
        if note:
            text.append(f"{note}\n\n", style=_DIM)
        if self.search:
            text.append(f"Search: {self.search}   ", style=_TEXT)
        keys = {"Enter": "On or off" if self.many else "Choose", **({"Type": "Search"} if self.find and not self.search else {})}
        self.query_one("#automations-info", Static).update(text.append_text(_hints(**keys)))

    def on_key(self, event: events.Key) -> None:
        if not self.find:
            return
        if event.key == "backspace" and self.search:
            self.search = self.search[:-1]
        elif event.is_printable and event.character and event.character != " ":
            self.search += event.character
        else:
            return
        event.stop()
        self._show(str(self.current))
        self._marked()

    def _show(self, keep: str) -> None:
        wide = max(map(len, self.names.values())) + 3
        # What a choice means stands beside it, or below the list when there is no room.
        room = min(82, int(self.app.size.width * 0.92)) - 6
        self.beside = all(wide + len(self.notes.get(k, "")) <= room for k in self.names)
        rows = []
        for key, name in self.names.items():
            if self.search.lower() not in name.lower():
                continue
            line = Text(no_wrap=True, overflow="ellipsis")
            chosen = key in (self.current if self.many else [self.current])
            line.append("• " if chosen else "  ", style="bold #58a6ff")
            line.append(f"{name:<{wide}}" if self.beside else name, style="bold white" if chosen else "#e6edf3")
            if self.beside:
                line.append(self.notes.get(key, ""), style=_DIM)
            rows.append(Option(line, id=key))
        self.fill(rows or [_heading("  Nothing found")], keep)

    def on_mount(self) -> None:
        self._show("" if self.many else str(self.current))
        self.listing.focus()

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        key = str(event.option.id)
        if not self.many:
            self.dismiss(key)
            return
        self.current = [k for k in self.names if (k in self.current) != (k == key)]
        self._show(key)

    def action_dismiss_modal(self) -> None:
        self.dismiss(self.current if self.many else None)


class _CalendarModal(ModalScreen[Optional[str]]):
    """A month to pick a day from. Dismisses with the date, or with only the
    number of the day when no month is meant (``current`` is a number)."""

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Back", priority=True),
        Binding("left", "move(-1)", "", show=False), Binding("right", "move(1)", "", show=False),
        Binding("up", "move(-7)", "", show=False), Binding("down", "move(7)", "", show=False),
        Binding("pageup", "month(-1)", "", show=False), Binding("pagedown", "month(1)", "", show=False),
        Binding("enter", "choose", "", show=False),
    ]
    _CELL = 6

    def __init__(self, current: Any) -> None:
        super().__init__()
        self.any_month = isinstance(current, int)
        self.today = date.today()
        self.day = current if self.any_month else max(self.today, date.fromisoformat(current))

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(Text("Day of the month" if self.any_month else "Choose a date", style="bold white"),
                             id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            with Horizontal(id="calendar-month"):
                yield Static("‹", id="calendar-back")
                yield Static("", id="calendar-name")
                yield Static("›", id="calendar-next")
            yield Static("", id="calendar-days")
            yield Static(_hints(Enter="Choose") if self.any_month
                         else _hints(**{"PgUp/PgDn": "Month", "Enter": "Choose"}), id="automations-info")

    def on_mount(self) -> None:
        self.query_one("#calendar-month").display = not self.any_month
        self._draw()

    def _weeks(self) -> List[List[int]]:
        if self.any_month:
            return [[d if d <= 31 else 0 for d in range(first, first + 7)] for first in range(1, 32, 7)]
        return calendar.Calendar().monthdayscalendar(self.day.year, self.day.month)

    def _past(self, number: int) -> bool:
        return not self.any_month and self.day.replace(day=number) < self.today

    def _draw(self) -> None:
        text = Text(no_wrap=True)
        if not self.any_month:
            self.query_one("#calendar-name", Static).update(
                Text(f"{au._MONTH_NAMES[self.day.month - 1]} {self.day.year}", style="bold #e6edf3"))
            text.append("".join(f"{name[:2]:^{self._CELL}}" for name in WEEK.values()) + "\n", style=_MUTED)
        chosen = self.day if self.any_month else self.day.day
        for week in self._weeks():
            for number in week:
                style = "#e6edf3"
                if number and number == chosen:
                    style = "bold #ffffff on #253449"
                elif number and self._past(number):
                    style = "#484f58"
                elif number and not self.any_month and self.day.replace(day=number) == self.today:
                    style = "bold underline #e6edf3"
                text.append(" ")
                text.append(f"{number or '':^{self._CELL - 2}}", style=style if number else "")
                text.append(" ")
            text.append("\n")
        text.rstrip()
        self.query_one("#calendar-days", Static).update(text)

    def action_move(self, days: int) -> None:
        if self.any_month:
            self.day = self.day + days if 1 <= self.day + days <= 31 else self.day
        else:
            self.day = max(self.today, self.day + timedelta(days=days))
        self._draw()

    def action_month(self, step: int) -> None:
        if self.any_month:
            return
        year, month = divmod(self.day.year * 12 + self.day.month - 1 + step, 12)
        last = calendar.monthrange(year, month + 1)[1]
        self.day = max(self.today, date(year, month + 1, min(self.day.day, last)))
        self._draw()

    def action_choose(self) -> None:
        self.dismiss(str(self.day) if self.any_month else self.day.isoformat())

    def on_click(self, event: events.Click) -> None:
        clicked = event.widget.id if event.widget is not None else ""
        if clicked in ("calendar-back", "calendar-next"):
            self.action_month(-1 if clicked == "calendar-back" else 1)
        elif clicked == "modal-esc":
            self.dismiss(None)
        elif clicked == "calendar-days":
            offset = event.get_content_offset(event.widget)
            if offset is None:
                return
            row, column, weeks = offset.y - (0 if self.any_month else 1), offset.x // self._CELL, self._weeks()
            if 0 <= row < len(weeks) and column < 7 and weeks[row][column] and not self._past(weeks[row][column]):
                number = weeks[row][column]
                self.day = number if self.any_month else self.day.replace(day=number)
                self.action_choose()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


class _FolderModal(_ListModal):
    """Walk through the folders of this computer. Dismisses with the chosen one."""

    BINDINGS = [Binding("left", "up", "", show=False, priority=True),
                Binding("right", "into", "", show=False, priority=True)]

    def __init__(self, folder: str) -> None:
        super().__init__()
        self.folder = os.path.abspath(folder) if os.path.isdir(folder) else os.path.expanduser("~")
        self.search = ""
        self.entries: List[Tuple[str, str]] = []  # name, path

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(Text("Choose the project folder", style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static("", id="folder-path")
            yield OptionList(id="modal-list")
            yield Static("", id="automations-info")

    def on_mount(self) -> None:
        self._show(self.folder)
        self.listing.focus()

    def on_resize(self) -> None:
        self.listing.styles.height = max(4, min(16, self.app.size.height * 88 // 100 - 11))

    @staticmethod
    def _places() -> List[Tuple[str, str]]:
        """Where to start when there is no folder above."""
        home = os.path.expanduser("~")
        places = [("Home", home)] + [(n, os.path.join(home, n)) for n in ("Desktop", "Documents", "Downloads")]
        if os.name == "nt":
            places += [(f"Disk {c}:", f"{c}:\\") for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
        else:
            places.append(("Computer", "/"))
        return [(name, path) for name, path in places if os.path.isdir(path)]

    @staticmethod
    def _folders(folder: str) -> List[Tuple[str, str]]:
        found = []
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    hidden = entry.name[0] in ".$" or getattr(
                        entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 2
                    if not hidden and entry.is_dir():
                        found.append((entry.name, entry.path))
                except OSError:
                    continue
        return sorted(found, key=lambda item: item[0].lower())

    def _show(self, folder: str, came_from: str = "") -> None:
        """List a folder; an empty name lists the disks and usual places."""
        try:
            self.entries = self._folders(folder) if folder else self._places()
        except OSError:
            self.query_one("#automations-info", Static).update(Text("This folder cannot be opened.", style=_ERROR))
            return
        self.folder, self.search = folder, ""
        self._list(came_from)

    def _list(self, came_from: str = "") -> None:
        rows, keep = [], ""
        if self.folder and not self.search:
            rows = [_row("Use this folder", id="use"), _row("↑ Folder above", id="up")]
        for index, (name, path) in enumerate(self.entries):
            if self.search.lower() in name.lower():
                rows.append(_row(f"▸ {name}", id=f"d{index}"))
                keep = f"d{index}" if path == came_from else keep
        self.fill(rows, keep)
        self.query_one("#folder-path", Static).update(Text(self.folder or "This computer", style=_TEXT, overflow="fold"))
        self.query_one("#automations-info", Static).update(
            Text(f"Search: {self.search}   ", style=_TEXT).append_text(_hints(Backspace="Delete")) if self.search
            else _hints(**{"Enter": "Open", "←": "Folder above", "Type": "Search"}))

    def action_up(self) -> None:
        if self.folder:
            above = os.path.dirname(self.folder)
            self._show("" if above == self.folder else above, self.folder)

    def action_into(self) -> None:
        if self.selected().startswith("d"):
            self._show(self.entries[int(self.selected()[1:])][1])

    def on_key(self, event: events.Key) -> None:
        if event.key == "backspace" and self.search:
            self.search = self.search[:-1]
        elif event.is_printable and event.character:
            self.search += event.character
        else:
            return
        event.stop()
        self._list()

    def on_paste(self, event: events.Paste) -> None:
        path = os.path.expanduser(event.text.strip().strip('"'))
        if os.path.isdir(path):
            self._show(os.path.abspath(path))

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id == "use":
            self.dismiss(self.folder)
        elif event.option.id == "up":
            self.action_up()
        else:
            self.action_into()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


class _TimeModal(ModalScreen[Optional[str]]):
    """Pick the hour, then the minutes. Dismisses with e.g. "08:30"."""

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Back", priority=True),
        Binding("left", "move(-1)", "", show=False), Binding("right", "move(1)", "", show=False),
        Binding("up", "move(-6)", "", show=False), Binding("down", "move(6)", "", show=False),
        Binding("enter", "choose", "", show=False),
    ]
    _CELL = 6
    # One list of 36 cells: 24 hours, then 12 times five minutes.

    def __init__(self, current: str) -> None:
        super().__init__()
        hour, minute = map(int, current.split(":"))
        self.hour, self.minute, self.cell = hour, minute, hour

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static("", id="calendar-days")
            yield Static("", id="automations-info")

    def on_mount(self) -> None:
        self._draw()

    def _draw(self) -> None:
        self.query_one("#modal-title", Static).update(
            Text(f"Time: {self.hour:02d}:{self.minute:02d}", style="bold white"))
        text = Text(no_wrap=True)
        for cell in range(36):
            if cell in (0, 24):
                text.append("  Hour\n" if cell == 0 else "\n  Minutes\n", style=_MUTED)
            chosen = cell == self.hour if cell < 24 else cell - 24 == self.minute / 5
            label = f"{cell:02d}" if cell < 24 else f":{(cell - 24) * 5:02d}"
            style = "bold #ffffff on #253449" if cell == self.cell else "bold underline #ffffff" if chosen else "#e6edf3"
            text.append(" ")
            text.append(f"{label:^{self._CELL - 2}}", style=style)
            text.append("\n" if cell % 6 == 5 else " ")
        text.rstrip()
        self.query_one("#calendar-days", Static).update(text)
        self.query_one("#automations-info", Static).update(
            _hints(Enter="Choose the hour" if self.cell < 24 else "Choose the minutes"))

    def _go(self, cell: int) -> None:
        self.cell = cell
        if cell < 24:
            self.hour = cell
        else:
            self.minute = (cell - 24) * 5
        self._draw()

    def action_move(self, step: int) -> None:
        target = self.cell + step
        # Left and right stay among the hours or among the minutes.
        if 0 <= target < 36 and (abs(step) > 1 or (target < 24) == (self.cell < 24)):
            self._go(target)

    def action_choose(self) -> None:
        if self.cell < 24:
            self.cell = 24 + self.minute // 5
            self._draw()
        else:
            self.dismiss(f"{self.hour:02d}:{self.minute:02d}")

    def on_click(self, event: events.Click) -> None:
        clicked = event.widget.id if event.widget is not None else ""
        if clicked == "modal-esc":
            self.dismiss(None)
        elif clicked == "calendar-days":
            offset = event.get_content_offset(event.widget)
            if offset is None or offset.x >= 6 * self._CELL:
                return
            # Lines: heading, 4 of hours, empty, heading, 2 of minutes.
            row = offset.y - 1 if 1 <= offset.y <= 4 else offset.y - 3 if 7 <= offset.y <= 8 else -1
            if row >= 0:
                self._go(row * 6 + offset.x // self._CELL)
                self.action_choose()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


# Settings that are only on or off.
_SWITCHES = {"notify"}


class _Rows(OptionList):
    """Settings one below the other: name and value. The page describes the marked one at the bottom.

    The page holds several of these with text between them, so the arrows walk
    from one into the next. Left and right turn a setting on or off.
    """

    BINDINGS = [Binding("left,right", "switch", "", show=False)]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.items: List[Tuple[str, str, str]] = []  # key, name, value
        self.notes: Dict[str, str] = _HELP

    def action_switch(self) -> None:
        if self.key in _SWITCHES:
            self.screen.switch(self.key)

    def put(self, items: List[Tuple[str, str, str]], keep: str = "", notes: Optional[Dict[str, str]] = None) -> None:
        keep = keep or self.key
        same = [item[0] for item in items] == [item[0] for item in self.items] and keep == self.key
        self.items, self.notes = items, notes or _HELP
        if same and items:
            self.draw()  # Only new values, so nothing on the page moves.
            return
        self.clear_options()
        self.add_options([Option(self._line(i), id=item[0]) for i, item in enumerate(items)])
        keys = [item[0] for item in items]
        self.highlighted = keys.index(keep) if keep in keys else 0 if keys else None

    @property
    def key(self) -> str:
        index = self.highlighted
        return self.items[index][0] if index is not None and index < len(self.items) else ""

    def _line(self, index: int) -> Text:
        key, name, value = self.items[index]
        active = self.has_focus and index == self.highlighted
        if active:
            value = f"‹ {value} ›" if key in _SWITCHES else f"{value} ↵".strip()
        width = (self.size.width or 80) - 2
        room = max(8, width - len(name) - 6)
        if len(value) > room:
            value = "…" + value[-(room - 1):]
        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(f"  {name}", style="bold #ffffff" if active else "#e6edf3")
        line.append(" " * max(2, width - len(name) - len(value) - 2))
        line.append(value, style="bold #ffffff" if active else _TEXT)
        return line

    def draw(self) -> None:
        for index in range(min(self.option_count, len(self.items))):
            self.replace_option_prompt_at_index(index, self._line(index))

    def on_resize(self) -> None:
        self.draw()

    def watch_has_focus(self, has_focus: bool) -> None:
        super().watch_has_focus(has_focus)
        self.draw()

    def on_option_list_option_highlighted(self, _event: OptionList.OptionHighlighted) -> None:
        self.draw()

    def action_cursor_up(self) -> None:
        if self.highlighted:
            self.highlighted -= 1
        else:
            _walk(self.screen, -1)

    def action_cursor_down(self) -> None:
        if self.highlighted is not None and self.highlighted < self.option_count - 1:
            self.highlighted += 1
        else:
            _walk(self.screen, 1)


class _Button(Static, can_focus=True):
    """A button at the bottom of the page. The wide one has its own line."""

    BINDINGS = [Binding("enter,space", "press", "", show=False),
                Binding("left", "side(-1)", "", show=False), Binding("right", "side(1)", "", show=False),
                Binding("up", "leave(-1)", "", show=False), Binding("down", "leave(1)", "", show=False)]

    def __init__(self, key: str, wide: bool = False, inline: bool = False) -> None:
        super().__init__("", id=f"b-{key}", classes="automations-button is-wide" if wide else "automations-button")
        # An inline one stands between the fields of the page, not at the bottom.
        self.key, self.wide, self.inline = key, wide, inline

    def show(self, label: str, key: str = "") -> None:
        """Set the label, or hide the button when there is none."""
        self.key = key or self.key
        self.display = bool(label)
        self.update(Text(label))

    def _others(self) -> List["_Button"]:
        return [b for b in self.screen.query(_Button) if b.display and not b.wide and b.inline == self.inline]

    def action_press(self) -> None:
        self.screen.press(self.key)

    def on_click(self) -> None:
        self.action_press()

    def action_side(self, step: int) -> None:
        row = self._others()
        if self in row:
            row[(row.index(self) + step) % len(row)].focus()

    def action_leave(self, step: int) -> None:
        if self.inline:
            row = self._others()
            self.screen.set_focus(row[-1 if step > 0 else 0])
            _walk(self.screen, step)
            return
        # The row of small buttons counts as one step, the wide ones follow it.
        row = self._others()
        stops = row[:1] + [b for b in self.screen.query(_Button) if b.display and b.wide]
        place = (stops.index(self) if self.wide else 0) + step
        if 0 <= place < len(stops):
            stops[place].focus()
        elif step < 0:
            self.screen.set_focus(stops[0])
            _walk(self.screen, -1)


def _walk(screen: Any, delta: int) -> None:
    """Move to the field above or below, entering lists at the near end."""
    target = screen.focus_next() if delta > 0 else screen.focus_previous()
    if isinstance(target, _Rows) and target.option_count:
        target.highlighted = 0 if delta > 0 else target.option_count - 1


class _FormInput(Input):
    """Arrows leave the field; the scrolling area would take them otherwise."""

    BINDINGS = [Binding("up", "leave(-1)", "", show=False), Binding("down", "leave(1)", "", show=False)]

    def action_leave(self, step: int) -> None:
        _walk(self.screen, step)


class _FormText(TextArea):
    """Arrows leave the field at its first and last line."""

    def action_cursor_up(self, select: bool = False) -> None:
        if not select and self.cursor_location[0] == 0:
            _walk(self.screen, -1)
        else:
            super().action_cursor_up(select)

    def action_cursor_down(self, select: bool = False) -> None:
        if not select and self.cursor_location[0] >= self.document.line_count - 1:
            _walk(self.screen, 1)
        else:
            super().action_cursor_down(select)


class _Section(Static):
    """A heading with a thin line up to the right edge."""

    def __init__(self, title: str, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self.title = title

    def on_resize(self) -> None:
        line = Text(no_wrap=True)
        line.append(self.title, style=f"bold {_DIM}")
        line.append("  " + "─" * max(0, self.size.width - len(self.title) - 3), style="#21262d")
        self.update(line)


# Diff editors that were opened, by run.
_EDITORS: Dict[str, Any] = {}


class _Page(ModalScreen[Any]):
    """A full screen that looks like /settings, plus what can be done to one
    automation from the list and from its own page alike."""

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Back", priority=True),
        Binding("up", "walk(-1)", "", show=False),
        Binding("down", "walk(1)", "", show=False),
        Binding("tab", "switch_tab", "", show=False, priority=True),
    ]
    AUTO_FOCUS = ""
    STAYS_VISIBLE = True  # The app hides other windows below the top one.

    def __init__(self) -> None:
        super().__init__()
        self._last_rows: Optional[_Rows] = None
        self._working = ""  # what is happening with GitHub right now
        self._shown: Tuple[Any, ...] = ()

    # Provided by the two pages.
    def target(self) -> str:
        raise NotImplementedError

    def redraw(self) -> None:
        raise NotImplementedError

    def summary(self) -> None:
        raise NotImplementedError

    # ------------------------------------------------------------- looks

    @staticmethod
    def _tabs(create: bool) -> ComposeResult:
        with Horizontal(id="automations-tabs"):
            for label, id, active in (("My automations", "tab-mine", not create),
                                      ("Create new automation", "tab-create", create)):
                yield Static(Text(label), id=id, classes="automations-tab is-active" if active else "automations-tab")

    def open_over(self, window: ModalScreen, answered: Any) -> None:
        """Open a window with this page still visible behind it."""
        window.styles.background = "#000000 60%"
        self.app.push_screen(window, answered)

    def on_mount(self) -> None:
        self._apply_theme()
        self.redraw()
        # Runs finish in another process.
        self.set_interval(1.0, self._refresh_if_changed)

    def _apply_theme(self) -> None:
        from cmdai.core.settings import get_settings
        from cmdai.tui.modals.settings import _ACCENT_COLORS, _SURFACE_COLORS

        ui = get_settings().config.get("ui") or {}
        self.styles.background = _SURFACE_COLORS.get(str(ui.get("surface") or "pure-black").lower(), "#000000")
        accent = _ACCENT_COLORS.get(str(ui.get("accent") or "blue").lower(), "#58a6ff")
        for tab in self.query(".automations-tab.is-active"):
            tab.styles.color = accent

    def description(self) -> str:
        """What the marked setting or button does."""
        focused = self.focused
        if isinstance(focused, _Rows):
            return focused.notes.get(focused.key, "")
        return _HELP.get(focused.key if isinstance(focused, _Button) else focused.id or "", "") if focused else ""

    def footer(self, text: Text, hints: str) -> None:
        if self._working:
            text = Text(self._working, style=_TEXT)
        line = self.query_one("#automations-help", Static)
        line.update(text)
        line.display = bool(text.plain)  # No empty line above the buttons.
        self.query_one("#automations-hints", Static).update(Text(hints, style=_MUTED))

    @on(OptionList.OptionHighlighted)
    def _follow(self, event: OptionList.OptionHighlighted) -> None:
        rows = event.option_list
        if not rows.has_focus:
            return
        self.summary()
        # Some lines more on each side, so a heading above stays in view.
        region = Region(0, rows.virtual_region.y + event.option_index - 2, 1, 5)
        self.call_after_refresh(self.query_one("#automations-scroll").scroll_to_region, region, animate=False)

    def on_descendant_focus(self) -> None:
        if isinstance(self.focused, _Rows):
            self._last_rows = self.focused
        self.summary()

    def on_click(self, event: events.Click) -> None:
        clicked = event.widget
        if clicked is None:
            return
        if clicked.id == "automations-esc":
            self.action_dismiss_modal()
        elif clicked.id in ("tab-mine", "tab-create"):
            if not clicked.has_class("is-active"):
                self.action_switch_tab()
            elif clicked.id == "tab-mine":
                self.show_mine()

    def show_mine(self) -> None:
        """A click on My automations while it is the current tab."""

    def action_walk(self, delta: int) -> None:
        _walk(self, delta)

    # ------------------------------------------------------------ helpers

    def _state(self) -> Tuple[Any, ...]:
        github = [(name, a.get("error"), [e.get("sent_at") for e in (a.get("sent") or {}).values()]) for name, a in [*cloud.accounts().items(), *servers.servers().items()]]
        return (github, *((r.id, r.status, r.apply_state) for r in au.list_runs()))

    def _refresh_if_changed(self) -> None:
        # The countdown and the time of a running automation change on their own.
        if self.app.screen is self or self._state() != self._shown:
            self.redraw()

    def stop(self, run: au.Run) -> None:
        if run.remote:
            place = servers if run.remote.startswith("ssh://") else cloud
            self._in_background("Stopping…", lambda: place.stop(run.id), lambda _: None)
        else:
            self._try(au.stop_run, run.id)
        self.say("Stopping after the current step.")

    def say(self, message: Any, severity: str = "information") -> None:
        self.app.notify(str(message), title="Automations", severity=severity, timeout=4.0, markup=False)

    def _try(self, action: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return action(*args, **kwargs)
        except Exception as exc:
            self.say(exc, "warning")
            return None

    def _in_background(self, status: str, action: Any, done: Any) -> None:
        """Do something slow with GitHub without freezing the window."""
        if self._working:
            self.say("Still working on the previous step.")
            return
        self._working, app = status, self.app
        self.summary()

        def _finish(result: Any, error: str) -> None:
            self._working = ""
            if error:
                app.notify(error, title="Automations", severity="warning", timeout=8.0, markup=False)
            if self.is_attached:
                self.redraw()
                if not error:
                    done(result)

        def _work() -> None:
            result, error = None, ""
            try:
                result = action()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            try:
                app.call_from_thread(_finish, result, error)
            except RuntimeError:
                pass  # The app closed meanwhile.

        threading.Thread(target=_work, daemon=True, name="cmdai-automation-github").start()

    # ------------------------------------------------------------ actions

    @staticmethod
    def _start_on_github(automation_id: str) -> None:
        cloud.start(automation_id)
        time.sleep(4)  # The run shows up a moment after GitHub accepts it.
        try:
            cloud.fetch_results()
        except (ValueError, TimeoutError):
            pass  # The regular check will find it.

    def run_now(self) -> None:
        a = au.get_automation(self.target())
        if a is None:
            return
        if any(r.status == "running" for r in au.list_runs(a.id)):
            self.say("It is already running.", "warning")
        elif a.where == "github":
            self._in_background("Sending the newest files and starting on GitHub…",
                                lambda: self._start_on_github(a.id),
                                lambda _: self.say("Started on GitHub. You can turn this computer off."))
        elif a.where == "server":
            self._in_background("Sending the newest files and starting on your server…", lambda: servers.start(a.id),
                                lambda _: self.say("Started on your server. You can turn this computer off."))
        elif self._try(au.start_run, a.id):
            self.say("Started. It keeps running if you close CMDAI CODE.")
            self.redraw()

    def delete(self) -> None:
        a = au.get_automation(self.target())
        if a is None:
            return

        def _confirmed(yes: Optional[bool]) -> None:
            if yes:
                self._try(au.delete_automation, a.id)
                if a.where != "local" and au.get_automation(a.id) is None:
                    cloud.sync_in_background()  # It also leaves GitHub or the server at once.
                self.redraw()

        gone = {"github": " It also disappears from your repository on GitHub.", "server": " It also disappears from your server."}.get(a.where, "")
        self.open_over(_QuestionModal(
            "Delete automation",
            f"Delete '{a.name}' with its results and any changes still waiting?{gone}",
            "Delete", danger=True), _confirmed)


def _running_text(run: au.Run) -> str:
    if not run.remote and not au.is_alive(run):
        return "Interrupted, continues in a moment"
    place = " on your server" if run.remote.startswith("ssh://") else " on GitHub" if run.remote else ""
    return f"Running, {au.format_duration(run.seconds)}{place}"


class _Report(RichLog, can_focus=True):
    """What the agent said at the end. A long one scrolls with the arrows, which leave it at both ends."""

    BINDINGS = [Binding("up", "move(-1)", "", show=False), Binding("down", "move(1)", "", show=False)]
    MOST = 12  # lines

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(auto_scroll=False, min_width=10, **kwargs)
        self.text = ""

    def action_move(self, step: int) -> None:
        at_end = self.scroll_y >= self.max_scroll_y if step > 0 else self.scroll_y <= 0
        if at_end:
            _walk(self.screen, step)
        else:
            self.scroll_relative(y=step, animate=False)

    def show(self, text: str) -> None:
        if text != self.text:  # Drawn every second, and must not jump back to its top.
            self.text = text
            self._draw()

    def on_resize(self, _event: events.Resize) -> None:
        self._draw()

    def _draw(self) -> None:
        width = self.size.width - 4
        if width < 10:
            return
        lines = Text(self.text, style=_TEXT).wrap(self.app.console, width)
        self.clear()
        for line in lines:
            self.write(Text("  ").append_text(line))
        self.styles.height = min(len(lines), self.MOST)
        self.can_focus = len(lines) > self.MOST


def _open_chat(app: Any, run_id: str) -> None:
    """Show a run in the window for subagent chats. Closing it leads back to where it was opened."""
    from cmdai.tui.modals.subagent_chat import SubagentChatModal

    try:
        shown = au.chat(run_id)
    except ValueError as exc:
        app.notify(str(exc), title="Automations", severity="warning", timeout=4.0, markup=False)
        return
    app.push_screen(SubagentChatModal(shown["role"], shown["goal"], "", agents=[shown]))


def _report_text(run: au.Run) -> str:
    parts = [re.sub(r"\*\*|`|^#+ ", "", run.report, flags=re.M).strip() or f"{au.outcome_text(run)}."]
    if run.changes:
        parts.append("What changed\n" + "\n".join(f"- {re.sub('[*`]', '', change)}" for change in run.changes))
    if run.check_output:
        parts.append(f"Tests: {run.check_output.splitlines()[0]}")
    return "\n\n".join(parts)


class _QuestionModal(ModalScreen[bool]):
    """Yes or no, two buttons in one line. "Cancel" comes first, so Enter alone changes nothing."""

    BINDINGS = [Binding("escape", "dismiss_modal", "Back", priority=True),
                *[Binding(key, "app.focus_next", "", show=False, priority=True) for key in ("left", "right", "up", "down")]]

    def __init__(self, title: str, text: str, yes: str, danger: bool = False) -> None:
        super().__init__()
        self.question, self.text, self.yes, self.danger = title, text, yes, danger

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(Text(self.question, style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            with VerticalScroll(id="question-scroll", can_focus=False):
                yield Static(Text(self.text, style=_DIM), id="request-note")
            with Horizontal(id="question-buttons"):
                yield _Button("no")
                yield _Button("yes")

    def on_mount(self) -> None:
        no, yes = self.query_one("#b-no", _Button), self.query_one("#b-yes", _Button)
        no.show("Cancel")
        yes.show(self.yes)
        no.add_class("is-first")
        yes.set_class(self.danger, "is-delete")
        no.focus()

    def press(self, key: str) -> None:
        self.dismiss(key == "yes")

    def action_dismiss_modal(self) -> None:
        self.dismiss(False)


class AutomationsModal(_Page):
    """`/automations`: all of them."""

    def __init__(self, workdir: str, provider: str = "", model: str = "") -> None:
        super().__init__()
        self.workdir, self.provider, self.model = workdir, provider, model
        self._unfinished: Optional[Dict[str, Any]] = None  # a new automation left halfway

    def compose(self) -> ComposeResult:
        yield from self._tabs(create=False)
        with Vertical(id="automations-body"), Vertical(id="automations-column"):
            with Horizontal(id="automations-head"):
                yield Static(Text("Tasks the agent does for you on schedule", style=_DIM), id="automations-title")
                yield Static(Text("esc", style=_MUTED), id="automations-esc")
            with VerticalScroll(id="automations-scroll", can_focus=False):
                yield _Section("My automations")
                yield _Rows(id="mine")
            with Vertical(id="automations-footer"):
                yield Static("", id="automations-help")
                yield Static("", id="automations-hints")

    def on_mount(self) -> None:
        background.enabled(refresh=True)
        super().on_mount()
        self.query_one("#mine").focus()

    def target(self) -> str:
        return self.query_one("#mine", _Rows).key

    def redraw(self) -> None:
        self._shown = self._state()
        latest: Dict[str, au.Run] = {}
        for run in au.list_runs():
            latest.setdefault(run.automation_id, run)
        items, notes = [], {"new": "Choose when it runs and what it should do."}
        for a in au.list_automations():
            run = latest.get(a.id)
            if run is not None and run.status == "running":
                state = _running_text(run)
            elif run is not None and run.apply_state == "pending":
                state = "Changes to review"
            else:
                state = "Paused" if not a.enabled else au.outlook(a, background=True).split(",")[0]
            items.append((a.id, a.name, state))
            if run is not None and run.status != "running":
                notes[a.id] = f"Last run {au.format_when(run.started_at)}: {au.outcome_text(run)}"
            else:
                notes[a.id] = au.describe_schedule(a.schedule) + ("." if run else ". Not run yet.")
        self.query_one("#mine", _Rows).put(items or [("new", "Create your first automation", "")], notes=notes)
        self.summary()

    def summary(self) -> None:
        self.footer(Text(self.description(), style=_TEXT), "↑↓ Move   Enter Open   Tab New automation   Esc Close")

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        choice = str(event.option.id)
        if choice == "new":
            self.action_switch_tab()
        else:
            self._open(choice)

    def action_switch_tab(self) -> None:
        """Open the other tab. What was typed there before is still in it."""
        form = AutomationFormModal({"workdir": self.workdir, "provider": self.provider, "model": self.model},
                                   unfinished=self._unfinished)

        def _closed(draft: Optional[Dict[str, Any]]) -> None:
            self._unfinished = None if draft else form.unfinished
            self._create(draft)

        self.app.push_screen(form, _closed)

    def _open(self, automation_id: str, connect: str = "") -> None:
        def _closed(answer: Any) -> None:
            self.redraw()
            if answer == "new":
                self.action_switch_tab()
            elif au.get_automation(automation_id):
                mine = self.query_one("#mine", _Rows)
                mine.focus()
                mine.put(mine.items, automation_id, mine.notes)

        self.app.push_screen(_DetailModal(automation_id, connect), _closed)

    def _create(self, draft: Optional[Dict[str, Any]]) -> None:
        if not draft:
            return
        # GitHub starts only after the user has seen which files would go there.
        where = draft.pop("where", "local")
        created = self._try(au.create_automation, **draft)
        if created is not None:
            self.redraw()
            self._open(created.id, connect="" if where == "local" else where)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


class _DetailModal(_Page):
    """One automation: its state, what waits for the user, its history and what can be done with it."""

    def __init__(self, automation_id: str, connect: str = "") -> None:
        super().__init__()
        self.automation_id, self.connect_first = automation_id, connect

    def target(self) -> str:
        return self.automation_id

    def compose(self) -> ComposeResult:
        yield from self._tabs(create=False)
        with Vertical(id="automations-body"), Vertical(id="automations-column"):
            with Horizontal(id="automations-head"):
                yield Static("", id="automations-title")
                yield Static(Text("esc", style=_MUTED), id="automations-esc")
            with VerticalScroll(id="automations-scroll", can_focus=False):
                yield Static("", id="live")
                yield _Section("Waiting for you", id="waiting-title")
                yield _Rows(id="waiting")
                yield _Section("Last report", id="last-title")
                yield _Report(id="report")
                yield _Rows(id="last")
                yield _Section("History", id="runs-title")
                yield _Rows(id="runs")
            with Vertical(id="automations-footer"):
                yield Static("", id="automations-help")
                with Horizontal(id="automations-buttons"):
                    for key in ("run", "edit", "pause", "delete"):
                        yield _Button(key)
                yield Static("", id="automations-hints")

    def on_mount(self) -> None:
        self.query_one("#b-edit", _Button).show("Edit")
        self.query_one("#b-delete", _Button).show("Delete")
        self.query_one("#b-delete").add_class("is-delete")
        self.query_one("#b-run").add_class("is-first")
        super().on_mount()
        self._focus_first()
        if self.connect_first:
            self.call_after_refresh(self._edit, self.connect_first)

    def _focus_first(self) -> None:
        self.query_one("#waiting" if self.query_one("#waiting").display else "#b-run").focus()

    def redraw(self) -> None:
        self._shown = self._state()
        a = au.get_automation(self.automation_id)
        if a is None:
            self.dismiss(None)  # Deleted, here or in another window.
            return
        runs = au.list_runs(a.id)
        working = [r for r in runs if r.status == "running"]
        self.query_one("#automations-title", Static).update(Text(a.name, style="bold #e6edf3"))
        state = Text(au.describe_schedule(a.schedule), style="#e6edf3")
        left = au.time_left(a)
        if left:
            state.append(f"   {left}", style=_DIM)
        if working:
            state.append(f"\n{_running_text(working[0])}", style=_DIM)
        elif not a.next_run_at or a.queued or not a.enabled or a.where == "local" and not os.path.isdir(a.workdir):
            state.append(f"\n{au.outlook(a, False, True)}", style=_DIM)
        elif a.where == "local" and not background.enabled():
            state.append("\nStarts only if CMDAI CODE is open then. You can change that in /settings, System, Automations."
                         if background.supported() else "\nStarts only if CMDAI CODE is open then.", style=_DIM)
        elif a.where != "local":
            ready = (servers if a.where == "server" else cloud).readiness(a)
            state.append(f"\n{ready}" if ready else "", style=_DIM)
        self.query_one("#live", Static).update(state)
        waiting = au.pending_run(a.id)
        count = len(waiting.changed_files) if waiting else 0
        self._fill_rows("waiting", [("view", "View changes", f"{count} file{'' if count == 1 else 's'}")] if waiting else [])
        last = au.last_result(a.id)
        report = self.query_one("#report", _Report)
        report.display = last is not None
        if last is not None:
            report.show(_report_text(last))
        self._fill_rows("last", [row for row, wanted in (
            (("undo", "Undo changes", ""), last.apply_state == "applied" and not last.pull),
            (("pull", "See the pull request", ""), last.pull.startswith("https://")),
            (("chat", "Open chat", ""), True),
            (("web", "Open on GitHub", ""), last.remote.startswith("https://")),
        ) if wanted] if last else [])
        past = [r for r in runs if r.status != "running"][:5]
        self._fill_rows("runs", [(r.id, au.format_when(r.started_at), "Skipped" if r.status == "skipped" else
                                  f"{r.status.capitalize()}, {au.format_duration(r.seconds)}") for r in past],
                        {r.id: f"{au.outcome_text(r)}." for r in past})
        self.query_one("#b-run", _Button).show("Stop" if working else "Run now", "stop" if working else "run")
        self.query_one("#b-pause", _Button).show("Pause" if a.enabled else "Resume", "pause" if a.enabled else "resume")
        self.summary()

    def _fill_rows(self, section: str, items: List[Tuple[str, str, str]], notes: Optional[Dict[str, str]] = None) -> None:
        """Show a section only when it has something in it."""
        rows = self.query_one(f"#{section}", _Rows)
        had_focus = rows.has_focus
        rows.put(items, notes=notes)
        rows.display = self.query_one(f"#{section}-title").display = bool(items)
        if had_focus and not items:
            self._focus_first()

    def summary(self) -> None:
        self.footer(Text(self.description(), style=_TEXT, no_wrap=True, overflow="ellipsis"),
                    "Arrows Move   Enter Choose   Tab New automation   Esc Back")

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        key, last = str(event.option.id), au.last_result(self.automation_id)
        if key == "view":
            self._review(au.pending_run(self.automation_id))
        elif key == "chat" and last:
            _open_chat(self.app, last.id)
        elif key == "web" and last:
            webbrowser.open(last.remote)
        elif key == "pull" and last:
            webbrowser.open(last.pull)
        elif key == "undo" and last:
            if self._try(au.undo_run, last.id):
                self.say("Undone. Your project is as it was before.")
            self.redraw()
        else:
            run = au.get_run(key)
            if run and run.changed_files and (run.apply_state == "pending" or last and last.id == run.id):
                self._review(run)
            else:
                self.say("There are no changes to show. Only the last run keeps its report and files.")

    def _review(self, run: Optional[au.Run]) -> None:
        """Show the changes in the diff editor, in its own window like /diff."""
        from . import review

        if run is None:
            self.redraw()
            return
        opened = _EDITORS.get(run.id)
        if opened is not None and opened.poll() is None:
            self.say("The diff editor is already open in another window.")
            return
        open_window = getattr(self.app, "_spawn_terminal_window", None)
        if os.name == "nt" and open_window is not None:
            _EDITORS[run.id] = self._try(open_window, review.__file__, f"{run.name}: changes", run.id)
            if _EDITORS[run.id] is not None:
                self.say("The changes are open in the diff editor.")
                return

        def _closed(text: Optional[str]) -> None:
            if text:
                self.say(text)
            self.redraw()

        self.app.push_screen(review.ReviewScreen(run.id), _closed)

    def _edit(self, connect: str = "") -> None:
        def _closed(answer: Any) -> None:
            if answer == "new":
                self.dismiss("new")
            else:
                self.redraw()

        self.app.push_screen(AutomationFormModal(automation_id=self.automation_id, connect=connect), _closed)

    def press(self, key: str) -> None:
        if key == "edit":
            self._edit()
        elif key == "run":
            self.run_now()
        elif key == "stop":
            for run in au.list_runs(self.automation_id):
                if run.status == "running":
                    self.stop(run)
        elif key in ("pause", "resume"):
            self._try(au.update_automation, self.automation_id, enabled=key == "resume")
            self.redraw()
        elif key == "delete":
            self.delete()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    show_mine = action_dismiss_modal

    def action_switch_tab(self) -> None:
        self.dismiss("new")


class AutomationFormModal(_Page):
    """The settings of one automation: what it does, when and where.

    With ``automation_id`` every change is saved at once. Without, it
    dismisses with the settings of a new one.
    """

    _DEFAULTS: Dict[str, Any] = {
        "schedule": "daily 09:00", "access": "full", "apply": "ask", "files": "latest", "conflict": "ask",
        "missed": "once", "sync": "auto", "check": "", "max_minutes": 0, "notify": True,
        "provider": "", "model": "", "name": "", "prompt": "", "where": "local", "workdir": "",
    }

    def __init__(self, draft: Optional[Dict[str, Any]] = None, automation_id: str = "", connect: str = "",
                 unfinished: Optional[Dict[str, Any]] = None) -> None:
        super().__init__()
        self.automation_id, self.connect_first = automation_id, connect
        self.values: Dict[str, Any] = {}
        self.when: Dict[str, Any] = {}
        self._load({**self._DEFAULTS, **(draft or {})})
        # A new automation left before it was created. It is still there next time.
        self.unfinished = unfinished
        self.touched: set = set()
        if unfinished:
            self._load(unfinished["values"])
            self.touched = set(unfinished["touched"])
        self.problem = self.note = ""
        self.busy = False
        self.original: Optional[Dict[str, str]] = None  # what the user wrote, before CMDAI CODE improved it

    def _load(self, values: Dict[str, Any]) -> None:
        a = au.get_automation(self.automation_id) if self.automation_id else None
        if a is not None:
            values = {**{key: getattr(a, key) for key in self._DEFAULTS}, "where": au.place_of(a)}
        self.values = dict(values)
        self.when = split_schedule(self.values.pop("schedule"))

    @property
    def is_new(self) -> bool:
        return not self.automation_id

    def target(self) -> str:
        return self.automation_id

    def compose(self) -> ComposeResult:
        yield from self._tabs(create=self.is_new)
        with Vertical(id="automations-body"), Vertical(id="automations-column"):
            with Horizontal(id="automations-head"):
                yield Static("", id="automations-title")
                yield Static(Text("esc", style=_MUTED), id="automations-esc")
            with VerticalScroll(id="automations-scroll", can_focus=False):
                yield _Section("Name")
                yield _FormInput(value=self.values["name"], placeholder="For example: Weekly app update", id="f-name")
                yield _Section("What should it do")
                yield _FormText(self.values["prompt"], id="f-prompt", tab_behavior="focus",
                                placeholder="For example: Update the packages, run the tests and fix what breaks")
                with Horizontal(id="improve"):
                    yield _Button("improve", inline=True)
                    yield _Button("original", inline=True)
                yield _Section("When should it run")
                yield _Rows(id="when")
                yield _Section("Settings")
                yield _Rows(id="how")
            with Vertical(id="automations-footer"):
                yield Static("", id="automations-help")
                yield _Button("main", wide=True)
                yield Static("", id="automations-hints")

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one("#f-name").focus()
        if self.connect_first:
            self.call_after_refresh(self._go_to, self.connect_first)

    def on_resize(self) -> None:
        self.set_class(self.size.height < 34, "is-small")

    # ------------------------------------------------------------ drawing

    def _places(self) -> Dict[str, str]:
        places = dict(au.connected_places())
        if au.repo_of(self.values["workdir"])[0]:
            places = {key: name for key, name in places.items() if key.startswith("github:")}  # The only place for it.
        elif self.is_new:
            for kind, name in (("github", "GitHub"), ("server", "Your own server")):
                if not any(place.startswith(f"{kind}:") for place in places):
                    places[kind] = f"{name} (connect later)"
        if self.values["where"] not in places:
            places[self.values["where"]] = au.place_label(self.values["where"])
        return places

    def _names(self, key: str) -> Dict[str, str]:
        """Every value a setting can take."""
        current = self._value(key)
        if key == "repeat":
            # Older automations may have a schedule that is no longer offered.
            return {**REPEAT, **({current: OLD_REPEAT[current]} if current in OLD_REPEAT else {})}
        if key == "every":
            return {current: INTERVALS.get(current, current), **INTERVALS}
        if key == "where":
            return self._places()
        return _CHOICES[key][1]

    def _value(self, key: str) -> Any:
        if key == "notify":
            return "on" if self.values["notify"] else "off"
        return str(self.when[key]) if key in self.when else str(self.values[key])

    def redraw(self, keep: str = "") -> None:
        self._shown = self._state()
        a = au.get_automation(self.automation_id) if self.automation_id else None
        if self.automation_id and a is None:
            self.dismiss(None)  # Deleted, here or in another window.
            return
        v, w = self.values, self.when
        repeat = w["repeat"]
        self.query_one("#automations-title", Static).update(Text(
            "Edit automation" if a else "New automation", style=_DIM))

        when = [("repeat", "How often", self._names("repeat")[repeat])]
        if repeat == "once":
            when.append(("date", "Date", au.long_date(w["date"])))
        elif repeat == "monthly":
            when.append(("day", "Day of the month", str(w["day"])))
        elif repeat in ("weekly", "days"):
            when.append(("days", "Day of the week", ", ".join(WEEK[d] for d in WEEK if d in w["days"])))
        elif repeat == "interval":
            when.append(("every", "Every", INTERVALS.get(w["every"], w["every"])))
        if repeat not in ("manual", "interval", "cron"):
            when.append(("time", "Time", w["time"]))
        self.query_one("#when", _Rows).put(when, keep)

        def choice(key: str) -> Tuple[str, str, str]:
            return key, _CHOICES[key][0], _CHOICES[key][1][v[key]]

        repo, branch = au.repo_of(v["workdir"])
        how = [("project", "Project", PROJECT[self._kind()]), ("workdir", "Repository" if repo else "Folder", repo or v["workdir"])] + ([("branch", "Branch", branch)] if repo else []) + [("where", "Where it runs", self._places()[v["where"]]),
               ("model", "AI model", v["model"].rsplit("/", 1)[-1] or "the one set in the app"),
               choice("access")] + ([choice("apply")] if v["access"] != "read" and not repo else []) + [
                   ("notify", "Tell me when it is done", "On" if v["notify"] else "Off")]
        self.query_one("#how", _Rows).put(how, keep)
        self._draw_buttons(a)
        self.summary()

    def _draw_buttons(self, a: Optional[au.Automation]) -> None:
        def button(id: str, label: str, key: str = "") -> None:
            self.query_one(f"#b-{id}", _Button).show(label, key)

        # Only a single connected model can do it.
        able = self.values["model"] and self.values["provider"] not in ("", "orchestrator")
        button("improve", ("Improving…" if self.busy else "Improve with CMDAI CODE") if able else "")
        button("original", "Use my text again" if self.original and not self.busy else "")
        self.query_one("#improve").display = bool(able or self.original)
        button("main", "Save" if a else "Create automation", "save" if a else "create")
        focused = self.focused
        if isinstance(focused, _Button) and not focused.display:
            self.query_one("#b-main").focus()

    def summary(self) -> None:
        """What the marked setting does, or what went wrong."""
        late = self.when["repeat"] == "once" and self.is_new and not au.next_run(join_schedule(self.when))
        if self.problem or late:
            text = Text(self.problem or "This date and time have passed. Choose a later one.", style=_ERROR)
        elif self.values["where"] != "local" and not self.is_new and self._place_error():
            text = Text(self._place_error(), style=_ERROR)
        else:
            text = Text("CMDAI CODE is improving the task and the name…" if self.busy else self.note or self.description(),
                        style=_TEXT)
        self.footer(text, "Arrows Move   Enter Choose   Tab My automations   Esc Back" if self.is_new
                    else "Arrows Move   Enter Choose   Tab New automation   Esc Back")

    def _place_error(self) -> str:
        kind, _, name = self.values["where"].partition(":")
        text = (servers if kind == "server" else cloud).last_error(name)
        return f"{'Your server' if kind == 'server' else 'GitHub'}: {text}" if text else ""

    def _complain(self, text: Any) -> None:
        self.problem = str(text)
        self.summary()

    @on(OptionList.OptionHighlighted)
    def _moved(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.has_focus:
            self.problem = self.note = ""

    @on(TextArea.Changed, "#f-prompt")
    def _described(self) -> None:
        self.problem = ""
        self.summary()

    # ------------------------------------------------------------ changing

    def _set(self, key: str, value: Any) -> None:
        if key in self.when:
            self.when[key] = int(value) if key == "day" else value
            if key == "repeat" and value == "weekly":
                self.when["days"] = self.when["days"][:1]
            self.touched.add("schedule")
            change = {"schedule": join_schedule(self.when)}
        else:
            self.values[key] = value == "on" if key == "notify" else value
            self.touched.add(key)
            change = {key: self.values[key]}
        self.problem = ""
        self._store(change)
        self.redraw(key)

    def _store(self, change: Dict[str, Any]) -> bool:
        """Save a change to an existing automation, or show again what it has."""
        if self.is_new:
            return True
        try:
            au.update_automation(self.automation_id, **change)
            return True
        except Exception as exc:
            self._load(self._DEFAULTS)
            self.call_after_refresh(self._complain, exc)
            return False

    def _store_texts(self) -> None:
        a = au.get_automation(self.automation_id) if self.automation_id else None
        if a is None:
            return
        name = " ".join(self.query_one("#f-name", Input).value.split())[:60] or a.name
        prompt = self.query_one("#f-prompt", TextArea).text.strip() or a.prompt
        if (name, prompt) != (a.name, a.prompt) and self._store({"name": name, "prompt": prompt}):
            self.values.update(name=name, prompt=prompt)

    def on_descendant_blur(self) -> None:
        self._store_texts()

    @on(Input.Submitted, "#f-name")
    def _named(self) -> None:
        _walk(self, 1)

    def _ask(self, window: ModalScreen, answered: Any) -> None:
        """Open a window for one row and come back to that row."""
        came_from = self.focused if isinstance(self.focused, _Rows) else self._last_rows

        def _back(answer: Any) -> None:
            answered(answer)
            if came_from is not None and self.is_attached:
                self.call_after_refresh(came_from.focus)
        self.open_over(window, _back)

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        key = str(event.option.id)
        if key == "where" and not self.is_new:
            self._choose_place()
        elif key == "days" and self.when["repeat"] == "days":
            self._ask(_PickModal("On which days", WEEK, self.when["days"], many=True),
                      lambda days: self._set("days", days) if days else self._complain("Choose at least one day."))
        elif key == "days":
            self._ask(_PickModal("On which day", WEEK, self.when["days"][0]), lambda day: day and self._set("days", [day]))
        elif key == "model":
            from cmdai.tui.modals.models import ModelSelectModal
            self._ask(ModelSelectModal(self.values["provider"], self.values["model"]), self._model_picked)
        elif key in ("date", "day"):
            self._ask(_CalendarModal(self.when[key]), lambda day: day and self._set(key, day))
        elif key == "time":
            self._ask(_TimeModal(self.when["time"]), lambda time: time and self._set("time", time))
        elif key == "project":
            self._ask(_PickModal("Which project", PROJECT, self._kind(), notes=VALUE_HELP["project"]),
                      lambda kind: kind and self._choose_kind(kind))
        elif key == "workdir":
            {"repo": self._choose_repo, "cloud": self._choose_in_cloud}.get(self._kind(), self._choose_folder)()
        elif key == "branch":
            repo = au.repo_of(self.values["workdir"])[0]
            login = self.values["where"].partition(":")[2]
            self._in_background("Looking up the branches…", lambda: cloud.branches(repo, login), self._choose_branch)
        elif key != "cron":
            title = next(name for k, name, _ in event.option_list.items if k == key)
            self._ask(_PickModal(title, self._names(key), self._value(key) or "auto", notes=VALUE_HELP.get(key)),
                      lambda new: new is not None and self._picked(key, new))

    def _kind(self) -> str:
        """Which of the three kinds of project it has now."""
        if au.repo_of(self.values["workdir"])[0]:
            return "repo"
        return "cloud" if self.values["where"].startswith("github") else "folder"

    def _choose_kind(self, kind: str) -> None:
        now = self._kind()
        if kind == "repo":
            self._choose_repo()
            return
        if kind == "cloud":
            self._choose_in_cloud()
        elif now == "repo":
            self._choose_folder("local")
        elif now == "cloud":
            self._move_project(self.values["workdir"], "local")

    def _choose_in_cloud(self) -> None:
        """A project that is already in the private repository, or a new one from this computer."""
        place = self.values["where"] if self.values["where"].startswith("github") else next(
            (place for place in self._places() if place.startswith("github")), "github")
        now = "" if self._kind() == "repo" else self.values["workdir"]
        there = cloud.folders_there()
        copied = {os.path.normcase(folder) for folder in there}

        def _which(kind: Optional[str]) -> None:
            if kind == "there":
                self._pick_there(there, now, place) if there \
                    else self._complain("There is no project in the cloud yet. Choose New project.")
            elif kind == "new":
                self._choose_folder(place)

        count = f"{len(there)} project{'' if len(there) == 1 else 's'} in your private repository" if there else "Nothing there yet"
        self._ask(_PickModal("CMDAI Code Cloud", {"there": "Already in the cloud", "new": "New project"},
                             "there" if os.path.normcase(now) in copied or there and not now else "new",
                             notes={"there": count, "new": "Send a folder from this computer"}), _which)

    def _pick_there(self, folders: List[str], now: str, place: str) -> None:
        """One of the projects in the private repository, by name."""
        short = [os.path.basename(folder) or folder for folder in folders]
        names = {folder: name if short.count(name) == 1 else f"{name} ({os.path.dirname(folder)})" for folder, name in zip(folders, short)}

        def _chosen(folder: Optional[str]) -> None:
            if folder and (os.path.normcase(folder) != os.path.normcase(now) or self._kind() != "cloud"):
                self._move_project(folder, place)

        self._ask(_PickModal("Already in the cloud", names, next((f for f in folders if os.path.normcase(f) == os.path.normcase(now)), ""),
                             notes={folder: folder for folder in folders}, find=True), _chosen)

    def _move_project(self, folder: str, place: str) -> None:
        """Another folder in another place. To the cloud only after a look at its files."""
        if self.is_new:
            self.values.update(workdir=folder, where=place)
            self.touched |= {"workdir", "where"}
        elif ":" in place:
            self._ask_to_send(place, folder)
            return
        elif self._store({"workdir": folder, "where": "local"}):
            self.values.update(workdir=folder, where="local")
            if place != "local":
                self._go_to(place)  # Connects an account first.
        self.redraw("project")

    def _choose_folder(self, place: str = "") -> None:
        """The folder window of Windows, or our own list where there is none. ``place`` is where it should run then."""
        def _chosen(folder: Optional[str]) -> None:
            if folder is None:
                self._ask(_FolderModal(self.values["workdir"]), _chosen_here)
            else:
                _chosen_here(folder)

        def _chosen_here(folder: Optional[str]) -> None:
            if folder and place:
                self._move_project(folder, place)
            elif folder:
                self._set("workdir", folder)
                if not self.is_new and self.values["where"] != "local":
                    self._ask_to_send(self.values["where"])  # Other files need a new yes.

        if not background.supported():
            _chosen(None)
            return
        start = "" if self._kind() == "repo" else self.values["workdir"]
        self._in_background("Choose the folder in the Explorer window.", lambda: folder_window.ask_folder(start), _chosen)

    def _choose_repo(self) -> None:
        """One of the user's repositories on GitHub. Without an account, connect one first."""
        if not cloud.accounts():
            self._new_account(lambda _repo: self._choose_repo())
            return

        def _listed(found: List[Dict[str, Any]]) -> None:
            if not found:
                self._complain("This account has no repository that an automation could work on.")
                return
            repos = {item["name"]: item for item in found}
            self._ask(_PickModal("Repository on GitHub", {name: name for name in repos}, au.repo_of(self.values["workdir"])[0],
                                 notes={n: "Private" if r["private"] else "Public" for n, r in repos.items()}, find=True),
                      lambda name: name and self._use_repo(name, repos[name]["branch"], repos[name]["account"]))

        self._in_background("Looking up your repositories…", cloud.repositories, _listed)

    def _choose_branch(self, names: List[str]) -> None:
        repo, branch = au.repo_of(self.values["workdir"])
        self._ask(_PickModal("Branch", {name: name for name in names} or {branch: branch}, branch, find=True),
                  lambda name: name and name != branch and self._use_repo(repo, name, self.values["where"].partition(":")[2]))

    def _use_repo(self, repo: str, branch: str, login: str) -> None:
        try:
            project = au.repo_url(repo, branch)
        except ValueError as exc:
            self._complain(exc)
            return
        login = login or next(iter(cloud.accounts()), "")
        if not self.is_new:
            self._ask_to_send(f"github:{login}", project)  # Nothing changes before a yes.
            return
        self.values.update(workdir=project, where=f"github:{login}")
        self.touched |= {"workdir", "where"}
        self.redraw("workdir")

    def _picked(self, key: str, new: str) -> None:
        if key == "check":
            if new == "type":
                self._ask(_FormModal("Command that tests the project", "The agent runs it after its changes, to check that everything still works.",
                                     [("Command", "npm test", self.values["check"])], "Save"),
                          lambda typed: typed and self._set("check", typed[0]))
                return
            new = "" if new == "auto" else new
        self._set(key, new)
        if key == "repeat" and new == "once":
            self._ask(_CalendarModal(self.when["date"]), lambda day: self._set("date", day or self.when["date"]))

    def _model_picked(self, picked: Optional[Tuple[str, str]]) -> None:
        if not picked or not picked[0] or not picked[1]:
            return
        if picked[0] == "orchestrator":
            self._complain("Automations use a single model, not an Orchestrator preset.")
            return
        self.values.update(provider=picked[0], model=picked[1])
        self._store({"provider": picked[0], "model": picked[1]})
        self.redraw("model")

    # ------------------------------------------------------------- buttons

    def press(self, key: str) -> None:
        self.problem = self.note = ""
        if key == "create":
            self._finish()
        elif key == "improve":
            self._improve()
        elif key == "original" and self.original:
            self._put_texts(self.original)
            self.original = None
            self.redraw()
            self.query_one("#b-improve" if self.query_one("#b-improve").display else "#f-prompt").focus()
        elif key == "save":
            self._leave(None)

    # -------------------------------------------------------------- places

    def _choose_place(self) -> None:
        def _chosen(place: Optional[str]) -> None:
            if place == "connect":
                self._choose_connection()
            elif place == "servers":
                self._choose_server()
            elif place and place != "local":
                self._go_to(place)
            elif place:
                self._set("where", place)

        more = {"connect": "GitHub accounts...", **({} if au.repo_of(self.values["workdir"])[0] else {"servers": "Your servers..."})}
        self._ask(_PickModal("Where it runs", {**self._places(), **more}, self.values["where"],
                             notes={**{place: _place_note(place, self.values["workdir"]) for place in self._places()},
                                    "connect": "Connect a GitHub account or sign out of one.",
                                    "servers": "Connect a rented server or your other computer, or disconnect one."}), _chosen)

    def _go_to(self, place: str) -> None:
        """Move to this account or server, or first connect one."""
        if ":" in place:
            self._ask_to_send(place)
        else:
            self._choose_server() if place == "server" else self._choose_connection()

    _server_typed: List[str] = ["", ""]

    def _choose_server(self) -> None:
        ways = {"new": "Connect a server", **{f"off:{address}": f"Disconnect {address}" for address in servers.servers()}}
        notes = {"new": VALUE_HELP["where"]["server"],
                 **{f"off:{address}": "Its automations come back to this computer." for address in servers.servers()}}

        def _chosen(how: Optional[str]) -> None:
            if how == "new":
                self._in_background("Preparing the key…", servers.key_line, self._ask_for_server)
            elif how:
                self._leave_server(how[4:])

        self._ask(_PickModal("Your servers", ways, "", notes=notes), _chosen)

    def _ask_for_server(self, line: str) -> None:
        def _typed(answer: Optional[List[str]]) -> None:
            if answer:
                self._server_typed = answer  # Still there when the server did not let us in.
                self._in_background("Preparing the server. This can take a minute…",
                                    lambda: servers.connect("@".join(answer)), self._server_connected)

        user, address = self._server_typed
        self._ask(_FormModal(
            "Connect your server",
            "A rented server or your other computer with Linux or macOS. It needs SSH, Python 3.10, Git and cron. "
            "Paste this line in its terminal. It lets this computer in without a password.",
            [("User name on the server", "ubuntu", user), ("Server address", "192.168.1.20", address)], "Connect", line), _typed)

    def _server_connected(self, address: str) -> None:
        self.say(f"Connected to {address}.")
        self._ask_to_send(f"server:{address}")

    def _leave_server(self, address: str) -> None:
        def _out(_: Any) -> None:
            self._load(self._DEFAULTS)
            self.redraw("where")
            self.say(f"Disconnected {address}.")

        def _leave(force: bool) -> str:
            try:
                servers.disconnect(address, move=True, force=force)
            except cloud.CloudError as exc:
                return str(exc)
            return ""

        def _go(force: bool) -> None:
            self._in_background("Disconnecting…", lambda: _leave(force), lambda problem: self._ask(_QuestionModal(
                "The server could not be told", f"{problem}\n\nYou can disconnect anyway. Automations that are there then keep running "
                "until you delete the folder ~/.cmdai-automations on the server.", "Disconnect"),
                lambda yes: yes and _go(True)) if problem else _out(None))

        names = ", ".join(a.name for a in servers.using(address))
        self._ask(_QuestionModal(f"Disconnect {address}?", (f"These automations come back to this computer: {names}. " if names else "")
                                 + "The folder ~/.cmdai-automations and the line in cron are removed from the server.", "Disconnect"),
                  lambda yes: yes and _go(False))

    def _choose_connection(self) -> None:
        ways = {}
        notes = {"github-token": "Your own account. The page to create its access token opens in the browser."}
        ways["github-token"] = "Connect a GitHub account"
        for login, account in cloud.accounts().items():
            ways[f"off:{login}"] = f"Sign out of {login}"
            notes[f"off:{login}"] = f"Uses {account['repo']}. Its automations come back to this computer."
        self._ask(_PickModal("GitHub accounts", ways, "", notes=notes), lambda how: how and self._connect(how))

    def _connect(self, how: str) -> None:
        if how.startswith("off:"):
            self._sign_out(how[4:])
        else:
            self._new_account(self._connected)

    def _new_account(self, done: Any) -> None:
        def _agreed(yes: Optional[bool]) -> None:
            if not yes:
                return
            webbrowser.open(cloud.NEW_TOKEN_URL)
            self._ask(_FormModal(
                "Connect your GitHub account",
                "GitHub opened in the browser with the permissions already selected. Choose how long the token should work, "
                "press Generate token at the bottom, copy it and paste it here.",
                [("Access token", "ghp_...", "")], "Connect", hidden=True), lambda typed: typed and self._in_background(
                    "Connecting…", lambda: cloud.connect(typed[0]), done))

        self._ask(_QuestionModal(
            "Connect your GitHub account",
            "CMDAI CODE will create one private repository on your account, cmdai-code-cloud, for all your automations.\n\n"
            "GitHub has no narrower permission for this, so the login could also reach your other repositories. "
            "CMDAI CODE does not use them, and the login is stored only on this computer.",
            "Open GitHub"), _agreed)

    def _sign_out(self, login: str) -> None:
        def _out(_: Any) -> None:
            self._load(self._DEFAULTS)
            self.redraw("where")
            self.say(f"Signed out of {login}.")

        def _go(force: bool) -> None:
            self._in_background("Signing out…", lambda: self._leave_account(login, force), lambda problem: self._ask(_QuestionModal(
                "GitHub could not be told", f"{problem}\n\nYou can sign out anyway. The automations then keep running on GitHub until "
                f"you delete the repository {cloud.accounts()[login]['repo']} there.", "Sign out"),
                lambda yes: yes and _go(True)) if problem else _out(None))

        names = ", ".join(a.name for a in cloud.using(login))
        if names:
            self._ask(_QuestionModal(f"Sign out of {login}?", f"These automations come back to this computer: {names}.", "Sign out"),
                      lambda yes: yes and _go(False))
        else:
            _go(False)

    @staticmethod
    def _leave_account(login: str, force: bool) -> str:
        try:
            cloud.disconnect(login, move=True, force=force)
        except cloud.CloudError as exc:
            return str(exc)
        return ""

    def _connected(self, repo: str) -> None:
        self.say(f"Connected. Automations will use {repo}.")
        self._ask_to_send(f"github:{repo.split('/')[0]}")

    def _ask_to_send(self, place: str, project: str = "") -> None:
        """Show what would go there, and move only after a yes. ``project`` is a repository chosen instead of the present one."""
        subject = self.automation_id
        kind, _, name = place.partition(":")
        look, move = (servers.preview, servers.move_to_server) if kind == "server" else (cloud.preview, cloud.move_to_github)
        repo = bool(au.repo_of(project or self.values["workdir"])[0])

        def _moved(_: Any) -> None:
            self._load(self._DEFAULTS)
            self.redraw("where")
            self.say("Ready. It now runs there, also when this computer is off.")

        def _answered(plan: Dict[str, Any], yes: Optional[str]) -> None:
            if yes == "send":
                self._in_background("Setting it up on GitHub…" if repo else "Sending the files…", lambda: move(subject, plan["workdir"], name), _moved)

        self._in_background("Checking the repository…" if repo else "Checking the files…",
                            lambda: look(subject, name, project) if project else look(subject, name), lambda plan: self._ask(
            _SendModal(plan), lambda yes: _answered(plan, yes)))

    # ---------------------------------------------------- filled by a model

    def switch(self, key: str) -> None:
        self._set(key, "off" if self.values[key] else "on")

    def _texts(self) -> Dict[str, str]:
        return {"name": self.query_one("#f-name", Input).value, "prompt": self.query_one("#f-prompt", TextArea).text}

    def _put_texts(self, texts: Dict[str, str]) -> None:
        self.query_one("#f-name", Input).value = texts["name"]
        self.query_one("#f-prompt", TextArea).text = texts["prompt"]
        self._store_texts()

    def _improve(self) -> None:
        """Let the model rewrite the task and the name. One press, no questions."""
        before = self._texts()
        if self.busy:
            return
        if not before["prompt"].strip():
            self.query_one("#f-prompt").focus()
            self._complain("First write what it should do, in your own words.")
            return
        self.busy = True
        self.redraw()
        app, folder, provider, model = self.app, self.values["workdir"], self.values["provider"], self.values["model"]

        def _work() -> None:
            try:
                result = au.improve_task(before["name"], before["prompt"], folder, provider, model)
            except Exception as exc:
                result = {"error": str(exc) or type(exc).__name__}
            try:
                app.call_from_thread(self._improved, before, result)
            except RuntimeError:
                pass  # The app closed while the model was thinking.

        threading.Thread(target=_work, daemon=True, name="cmdai-automation-improve").start()

    def _improved(self, before: Dict[str, str], result: Dict[str, str]) -> None:
        if not self.is_attached:
            return
        self.busy = False
        if result.get("error"):
            self.problem = result["error"]
        elif self._texts() != before:
            self.note = "You changed the text meanwhile, so it stayed as you wrote it."
        elif result == before:
            self.note = "The task and the name are already fine."
        else:
            self.original = before
            self._put_texts(result)
            self.note = "Improved. Read it once, or press Use my text again."
        self.redraw()

    # ------------------------------------------------------------- closing

    def _leave(self, answer: Any) -> None:
        self._store_texts()
        if self.is_new:
            name, prompt = self.query_one("#f-name", Input).value, self.query_one("#f-prompt", TextArea).text
            if name.strip() or prompt.strip() or self.touched:
                self.unfinished = {"touched": self.touched, "values": {
                    **self.values, "schedule": join_schedule(self.when), "name": name, "prompt": prompt}}
        self.dismiss(answer)

    def action_dismiss_modal(self) -> None:
        self._leave(None)

    def show_mine(self) -> None:
        self._leave(None)

    def action_switch_tab(self) -> None:
        self._leave(None if self.is_new else "new")

    def _finish(self) -> None:
        prompt = self.query_one("#f-prompt", TextArea).text.strip()
        if not prompt:
            self.query_one("#f-prompt").focus()
            self._complain("Describe what it should do.")
            return
        if self.values["provider"] == "orchestrator":
            self._complain("Automations use a single model. Choose one under AI model.")
            return
        try:
            schedule = join_schedule(self.when)
            if schedule.startswith("once ") and not au.next_run(schedule):
                raise ValueError("This date and time have passed. Choose a later one.")
            if self.values["where"].startswith("github"):
                cloud.cron_for(schedule)
        except ValueError as exc:
            self._complain(exc)
            return
        name = " ".join(self.query_one("#f-name", Input).value.split())[:60] or " ".join(prompt.split())[:40]
        self.dismiss({**self.values, "name": name, "prompt": prompt, "schedule": schedule})


class _ReportModal(ModalScreen[None]):
    """What one run did, in the window of a single release of the changelog."""

    BINDINGS = [
        Binding("escape", "close", "Back", priority=True),
        Binding("enter", "chat", "Open chat", priority=True),
        Binding("up", "scroll(-2)", "", show=False, priority=True),
        Binding("down", "scroll(2)", "", show=False, priority=True),
    ]

    def __init__(self, run: au.Run) -> None:
        super().__init__()
        self.run_shown = run

    def compose(self) -> ComposeResult:
        run = self.run_shown
        text = run.report or f"{au.outcome_text(run)}."
        if run.changes:
            text += "\n\n**What changed**\n\n" + "\n".join(f"- {change}" for change in run.changes)
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(Text(run.name, style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static(Text(f"{au.format_when(run.started_at)} · {au.format_duration(run.seconds)} · {au.outcome_text(run)}", style=_DIM),
                         id="releases-hint")
            with VerticalScroll(id="releases-preview"):
                yield Static(Markdown(text), id="releases-body")
            yield Static(_hints(Enter="Open chat"), id="automations-info")

    def action_scroll(self, lines: int) -> None:
        self.query_one("#releases-preview").scroll_relative(y=lines, animate=False)

    def action_chat(self) -> None:
        _open_chat(self.app, self.run_shown.id)

    def action_close(self) -> None:
        self.dismiss(None)


class AutomationNoticeModal(_ListModal):
    """What finished while CMDAI CODE was closed, listed like the changelog. Enter opens the report."""

    def __init__(self, runs: List[au.Run]) -> None:
        super().__init__()
        self.runs = runs

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("While you were away", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield OptionList(id="modal-list")
            yield Static(_hints(Enter="Open"), id="automations-info")

    def on_mount(self) -> None:
        rows = []
        for run in self.runs:
            line = Text("  ", no_wrap=True, overflow="ellipsis")
            line.append(run.name[:32], style="bold #58a6ff")
            line.append(f"  {au.format_when(run.started_at)}  ", style=_DIM)
            line.append(au.outcome_text(run), style=_TEXT)
            rows.append(Option(line, id=run.id))
        self.fill(rows)
        self.listing.focus()

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.app.push_screen(_ReportModal(self.runs[event.option_index]))

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)
