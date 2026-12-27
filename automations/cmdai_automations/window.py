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

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Region
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, RichLog, Static, TextArea
from textual.widgets.option_list import Option

from cmdai.tui.modals.diff import DiffModal
from cmdai.tui.modals.mcp_servers import _PromptScreen

from . import automations as au
from . import background, cloud
from .style import STYLE

_TEXT, _DIM, _MUTED, _ERROR = "#c9d1d9", "#8b949e", "#6e7681", "#f85149"

_CHOICES: Dict[str, Tuple[str, Dict[str, str]]] = {
    "access": ("What it may do", au.ACCESS),
    "apply": ("When it finishes", au.APPLY),
    "files": ("Which files it uses", au.FILES),
    "conflict": ("If you changed the same line", au.CONFLICT),
    "sync": ("Sending files to GitHub", au.SYNC),
    "missed": ("If the computer was off", au.MISSED),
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
    "where": "On this computer it must stay on. On GitHub it may be off.",
    "model": "The AI that does the work.",
    "workdir": "The folder with the project it works on.",
    "access": "Only look, change files, or also run commands such as tests.",
    "apply": "Ask you before it saves its changes, or save them by itself.",
    "conflict": "Whose version stays when you both changed the same place.",
    "check": "The command that checks that the project still works.",
    "files": "Your files as they are now, or as in your last Git commit.",
    "sync": "Send your new changes there by itself, or only when you say so.",
    "missed": "Run it as soon as you open the app, or skip it.",
    "max_minutes": "It stops when it works longer than this.",
    "notify": "Shows a message in CMDAI CODE when it finishes.",
    "view": "Shows what the agent changed, line by line.",
    "apply-now": "Puts the agent's changes into your project.",
    "apply-mine": "Saves the changes. Where both of you changed a line, yours stays.",
    "apply-theirs": "Saves the changes. Where both of you changed a line, the agent's stays.",
    "reject": "Throws the changes away. Your project stays as it is.",
    "background": "Windows then starts automations by itself. The computer must be on.",
    # Buttons
    "edit": "Say in your own words what to change. The AI model changes the settings.",
    "switch": "",
    "back": "",
    "no": "",
    "yes": "",
    "create": "Saves the new automation. You can change everything later.",
    "save": "Saves everything and goes back to the list.",
    "run": "Starts it right now, without waiting for its time.",
    "stop": "Stops the current run after the step it is doing.",
    "chat": "Shows everything it did. You can ask about it or continue the work.",
    "pause": "It stops starting by itself until you press Resume.",
    "resume": "It starts by itself again at its time.",
    "send": "Sends the newest files of the project to GitHub.",
    "undo": "Takes the last saved changes out of your project again.",
    "delete": "Deletes this automation and its results. Your project stays.",
}
# The same for single values, shown in the list of choices.
_VALUE_HELP: Dict[str, Dict[str, str]] = {
    "repeat": {
        "once": "You choose the date in a calendar. It runs one time.",
        "daily": "It runs each day at the time you choose.",
        "weekly": "It runs on one day of the week that you choose.",
        "monthly": "It runs on one day of the month that you choose.",
    },
    "access": {
        "read": "It reads the project and writes you a report. Nothing changes.",
        "edit": "It can change files, but cannot run anything.",
        "full": "It can change files, install packages and run tests.",
    },
    "apply": {
        "ask": "You see the changes first and decide. Safest choice.",
        "tests": "Saves the changes if the tests pass. Otherwise it asks you.",
        "auto": "Saves the changes without asking. You can still undo them.",
    },
    "conflict": {
        "ask": "You decide each time it happens.",
        "mine": "Your lines stay as you wrote them.",
        "theirs": "The agent's lines replace yours.",
    },
    "files": {
        "latest": "Also the changes you have not committed yet.",
        "commit": "Without the changes you have not committed yet.",
    },
    "sync": {
        "auto": "New changes go to GitHub by themselves.",
        "manual": "Nothing is sent until you press Send files.",
    },
    "missed": {
        "once": "It runs once, as soon as you open CMDAI CODE.",
        "skip": "It waits for its next time.",
    },
    "check": {
        "auto": "CMDAI CODE looks for the tests in your project.",
        "type": "For example: npm test",
    },
    "notify": {"on": "You see a message when it finishes.", "off": "It works quietly."},
    "where": {
        "local": "Works only while the computer is on and CMDAI CODE is open.",
        "github": "Works also when this computer is off. Files go to a private repository.",
    },
}


def _row(label: str, value: str = "", id: str = "", style: str = _TEXT, note: str = "") -> Option:
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(f"  {label:<30}" if value else f"  {label}", style=style)
    line.append(value, style=_DIM)
    if note:
        line.append(f"\n  {note}", style=_DIM)
    return Option(line, id=id or None)  # Only one row may have a given id.


def _heading(label: str) -> Option:
    return Option(Text(label, style=f"bold {_MUTED}"), disabled=True)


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


class _TokenScreen(_PromptScreen):
    """The same prompt with the typed text hidden."""

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one("#mcp-rename-input", Input).password = True


class _SendModal(_ListModal):
    """Every file that would leave the computer. Dismisses with "send" on a yes."""

    def __init__(self, plan: Dict[str, Any]) -> None:
        super().__init__()
        self.plan = plan

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("[bold white]Send this project to GitHub?[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield OptionList(id="modal-list")
            yield Static(Text(
                f"Goes to {self.plan['repo']}, visible only to you. Your {self.plan['provider']} API key is stored there "
                "as an encrypted secret, and the agent can use it. A separate key only for this is safest.",
                style=_DIM), id="automations-info")

    def on_mount(self) -> None:
        files, skipped, shown = self.plan["files"], self.plan["skipped"], 1000
        size = self.plan["bytes"] / 1_048_576
        rows = [_row("Send", f"{len(files)} file{'' if len(files) == 1 else 's'}, {size:.1f} MB", id="send"), _row("Cancel", id="cancel")]
        if skipped:
            rows += [_heading("Stays here: keys, passwords or very large files")] + [_row(f) for f in skipped[:shown]]
        rows += [_heading("Files")] + [_row(f) for f in files[:shown]]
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


class _ChangesModal(DiffModal):
    """The usual diff window, only for looking: applying happens in the list."""

    def __init__(self, run: au.Run) -> None:
        super().__init__(single_file="", single_diff="", single_title="Changes")
        self.files_data = au.run_diff(run)
        self.file_list = list(self.files_data)
        self.file_status = {f["path"]: f["status"] for f in run.changed_files}

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one("#modal-footer").display = False

    def action_allow_or_commit(self) -> None:
        self.dismiss(None)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


_REPEAT = {
    "once": "Custom (choose a date)",
    "daily": "Every day",
    "weekly": "Once a week",
    "monthly": "Once a month",
}
# Still understood and shown, but no longer offered.
_OLD_REPEAT = {
    "weekdays": "Monday to Friday",
    "days": "On several days",
    "interval": "Every few minutes or hours",
    "manual": "Only when I start it",
    "cron": "Cron",
}
_LIMITS = {"0": "No limit", "15": "15 minutes", "30": "30 minutes", "60": "1 hour", "120": "2 hours", "300": "5 hours"}
_INTERVALS = {"5m": "5 minutes", "15m": "15 minutes", "30m": "30 minutes", "1h": "hour", "2h": "2 hours",
              "3h": "3 hours", "6h": "6 hours", "12h": "12 hours"}
_WEEK = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday",
         "sat": "Saturday", "sun": "Sunday"}


def split_schedule(schedule: str) -> Dict[str, Any]:
    """The schedule text as separate choices, with defaults for the unused ones."""
    parts: Dict[str, Any] = {"repeat": "manual", "time": "09:00", "days": ["mon"], "day": 1, "every": "1h",
                             "date": (date.today() + timedelta(days=1)).isoformat(),
                             "cron": "0 9 * * 1-5"}
    words = au.normalize_schedule(schedule).split()
    if words[0] in ("daily", "weekdays"):
        parts.update(repeat=words[0], time=words[1])
    elif words[0] == "monthly":
        parts.update(repeat="monthly", day=int(words[1]), time=words[2])
    elif words[0] == "once":
        parts.update(repeat="once", date=words[1], time=words[2])
    elif words[0] == "every":
        parts.update(repeat="interval", every="".join(words[1:]))
    elif words[0] == "hourly":
        parts.update(repeat="interval", every="1h")
    elif words[0][:3] in _WEEK and len(words) == 2:
        days = words[0].split(",")
        parts.update(repeat="weekly" if len(days) == 1 else "days", days=days, time=words[1])
    elif words[0] != "manual":
        parts.update(repeat="cron", cron=" ".join(words))
    return parts


def join_schedule(parts: Dict[str, Any]) -> str:
    repeat = "weekly" if parts["repeat"] == "days" else parts["repeat"]
    return au.normalize_schedule({
        "daily": f"daily {parts['time']}", "weekdays": f"weekdays {parts['time']}",
        "weekly": f"{','.join(d for d in _WEEK if d in parts['days'])} {parts['time']}",
        "monthly": f"monthly {parts['day']} {parts['time']}", "interval": f"every {parts['every']}",
        "once": f"once {parts['date']} {parts['time']}",
        "manual": "manual", "cron": parts["cron"],
    }[repeat])


class _PickModal(_ListModal):
    """A drop-down: dismisses with the chosen key. With ``many`` Enter switches
    entries on and off, and closing returns all that are on."""

    def __init__(self, title: str, names: Dict[str, str], current: Any, many: bool = False,
                 notes: Optional[Dict[str, str]] = None) -> None:
        super().__init__()
        self.notes = notes or {}
        self.pick_title, self.names, self.current, self.many = title, names, current, many
        if many:
            self.current = list(current)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog automation-pick"):
            with Horizontal(id="modal-header"):
                yield Static(Text(self.pick_title, style="bold white"), id="modal-title")
                yield Static("[dim]esc done[/]" if self.many else "[dim]esc[/]", id="modal-esc")
            yield OptionList(id="modal-list")
            yield Static(Text("↑↓ Move   Enter On or off   Esc Done" if self.many else "↑↓ Move   Enter Choose   Esc Back", style=_DIM),
                         id="automations-info")

    def _show(self, keep: str) -> None:
        rows = [_row(f"{'● ' if k in self.current else '○ '}{name}" if self.many else name, id=k, note=self.notes.get(k, ""))
                for k, name in self.names.items()]
        self.fill(rows, keep)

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
        with Vertical(id="modal-dialog", classes="automations-dialog automation-calendar"):
            with Horizontal(id="modal-header"):
                yield Static(Text("Day of the month" if self.any_month else "Choose a date", style="bold white"),
                             id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            with Horizontal(id="calendar-month"):
                yield Static("‹", id="calendar-back")
                yield Static("", id="calendar-name")
                yield Static("›", id="calendar-next")
            yield Static("", id="calendar-days")
            yield Static(Text("←→↑↓ Day   Enter Choose" if self.any_month
                              else "←→↑↓ Day   PgUp/PgDn Month   Enter Choose", style=_DIM), id="automations-info")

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
            text.append("".join(f"{name[:2]:^{self._CELL}}" for name in _WEEK.values()) + "\n", style=_MUTED)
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
        with Vertical(id="modal-dialog", classes="automations-dialog automation-folders"):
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
        hint = f"Search: {self.search}   Backspace Delete" if self.search else \
            "Enter Open   ← Folder above   Type to search   Esc Cancel"
        self.query_one("#automations-info", Static).update(Text(hint, style=_DIM))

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
        with Vertical(id="modal-dialog", classes="automations-dialog automation-calendar"):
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
        self.query_one("#automations-info", Static).update(Text(
            "Arrows Move   Enter Choose the hour" if self.cell < 24 else "Arrows Move   Enter Choose the minutes", style=_DIM))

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
_SWITCHES = {"background", "notify"}


class _Rows(OptionList):
    """Settings one below the other: name and value, with a description under them.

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
        line.append(f"\n  {self.notes.get(key, '')}", style=_DIM if active else _MUTED)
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

    def __init__(self, key: str, wide: bool = False) -> None:
        super().__init__("", id=f"b-{key}", classes="automations-button is-wide" if wide else "automations-button")
        self.key, self.wide = key, wide

    def show(self, label: str, key: str = "") -> None:
        """Set the label, or hide the button when there is none."""
        self.key = key or self.key
        self.display = bool(label)
        self.update(Text(label))

    def _others(self) -> List["_Button"]:
        return [b for b in self.screen.query(_Button) if b.display and not b.wide]

    def action_press(self) -> None:
        self.screen.press(self.key)

    def on_click(self) -> None:
        self.action_press()

    def action_side(self, step: int) -> None:
        row = self._others()
        if self in row:
            row[(row.index(self) + step) % len(row)].focus()

    def action_leave(self, step: int) -> None:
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
        self.set_interval(2.0, self._refresh_if_changed)

    def _apply_theme(self) -> None:
        from cmdai.core.settings import get_settings
        from cmdai.tui.modals.settings import _ACCENT_COLORS, _SURFACE_COLORS

        ui = get_settings().config.get("ui") or {}
        self.styles.background = _SURFACE_COLORS.get(str(ui.get("surface") or "pure-black").lower(), "#000000")
        accent = _ACCENT_COLORS.get(str(ui.get("accent") or "blue").lower(), "#58a6ff")
        for tab in self.query(".automations-tab.is-active"):
            tab.styles.color = accent

    def footer(self, text: Text, hints: str) -> None:
        self.query_one("#automations-help", Static).update(Text(self._working, style=_TEXT) if self._working else text)
        self.query_one("#automations-hints", Static).update(Text(hints, style=_MUTED))

    @on(OptionList.OptionHighlighted)
    def _follow(self, event: OptionList.OptionHighlighted) -> None:
        rows = event.option_list
        if not rows.has_focus:
            return
        self.summary()
        # One line more on each side, so a heading above stays in view.
        region = Region(0, rows.virtual_region.y + event.option_index * 2 - 2, 1, 6)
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
        github = cloud.load_state()
        sent = [entry.get("sent_at") for entry in (github.get("sent") or {}).values()]
        return (github.get("repo"), github.get("error"), sent, *((r.id, r.status, r.apply_state) for r in au.list_runs()))

    def _refresh_if_changed(self) -> None:
        # The countdown and the steps of a running automation change on their own.
        if self.app.screen is self or self._state() != self._shown:
            self.redraw()

    def stop(self, run: au.Run) -> None:
        if run.remote:
            self._in_background("Stopping on GitHub…", lambda: cloud.stop(run.id), lambda _: None)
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
                self.redraw()

        self.open_over(_QuestionModal(
            "Delete automation",
            f"Delete '{a.name}' with its results and any changes still waiting?\n\nIts chat stays in /sessions.",
            "Delete", danger=True), _confirmed)


_TOOL_LOOK = {
    "read": "→ Read", "ls": "→ List", "glob": "✱ Find files", "search": "✱ Search", "code_search": "✱ Search code",
    "write": "← Write", "edit": "← Edit", "multi_edit": "← Edit", "web": "% Web", "git_status": "→ Git status",
    "git_diff": "→ Git diff", "bugs": "✱ Look for bugs", "todo": "→ Update the to-do list",
    **{name: "$" for name in ("shell", "bash", "cmd", "command", "run", "terminal", "powershell", "run_command")},
}


def _step_text(step: str) -> str:
    """A recorded step the way the agent's work is shown elsewhere, e.g. "→ Read app.py"."""
    tool, _, target = step.partition(" ")
    return f"{_TOOL_LOOK.get(tool, '→ ' + tool.replace('_', ' ').capitalize())} {target}".strip()


def _spoken(text: str) -> str:
    """The agent's words without the tool calls some models write into them."""
    from cmdai.agent.runner import _strip_xml_tool_calls_clean

    text = _strip_xml_tool_calls_clean(text)
    text = re.sub(r"<(tool:|tool_call|function_calls|invoke).*", "", text, flags=re.S)
    return re.sub(r"\*\*|`|^#+ ", "", text, flags=re.M).strip()


def _working_text(run: au.Run) -> str:
    if run.remote:
        return f"on GitHub for {au.format_duration(run.seconds)}"
    steps = au.progress(run.id)["steps"]
    return f"{au.format_duration(run.seconds)}, {steps} step{'' if steps == 1 else 's'}"


def _doing_text(run: au.Run) -> str:
    """What the agent does at this moment, in one line."""
    if run.remote:
        return "GitHub shows the steps only after it finishes."
    now = au.progress(run.id)
    quiet = time.time() - now["at"] if now["at"] else run.seconds
    if not au.is_alive(run):
        return "It was interrupted. It continues by itself at the next check."
    if not now["at"]:
        return "Copying the project"
    text = _step_text(now["step"]) if now["busy"] else "Thinking"
    return f"{text}, {au.format_duration(quiet)}" if quiet >= 10 else text


class _WatchModal(_Page):
    """One run as it happens, or afterwards: what the agent said and did."""

    BINDINGS = [Binding(key, f"look('{key}')", "", show=False, priority=True)
                for key in ("up", "down", "pageup", "pagedown", "home", "end")]

    def __init__(self, run_id: str) -> None:
        super().__init__()
        self.run_id = run_id
        self._written: Any = None

    def target(self) -> str:
        run = au.get_run(self.run_id)
        return run.automation_id if run else ""

    def compose(self) -> ComposeResult:
        yield from self._tabs(create=False)
        with Vertical(id="automations-body"), Vertical(id="automations-column"):
            with Horizontal(id="automations-head"):
                yield Static("", id="automations-title")
                yield Static(Text("esc", style=_MUTED), id="automations-esc")
            yield RichLog(id="watch-log", wrap=True, auto_scroll=False, min_width=20)
            with Vertical(id="automations-footer"):
                yield Static("", id="automations-help")
                with Horizontal(id="automations-buttons"):
                    yield _Button("stop")
                    yield _Button("web")
                yield _Button("back", wide=True)
                yield Static("", id="automations-hints")

    def on_mount(self) -> None:
        self.query_one("#watch-log").can_focus = False
        self.query_one("#b-back", _Button).show("Back")
        super().on_mount()
        self.query_one("#b-back").focus()
        self.set_interval(1.0, self.redraw)

    def on_resize(self) -> None:
        self.set_class(self.size.height < 34, "is-small")
        self._written = None
        self.call_after_refresh(self.redraw)

    def _refresh_if_changed(self) -> None:
        """The one-second timer does it."""

    def redraw(self) -> None:
        run = au.get_run(self.run_id)
        if run is None:
            self.dismiss(None)
            return
        running = run.status == "running"
        self.query_one("#automations-title", Static).update(Text(
            f"{run.name}, {au.format_when(run.started_at)}", style=_DIM))
        self.query_one("#b-stop", _Button).show("Stop" if running else "")
        self.query_one("#b-web", _Button).show("Open on GitHub" if run.remote else "")
        self.query_one("#automations-buttons").display = running or bool(run.remote)
        if self.focused is None or not self.focused.display:
            self.query_one("#b-back").focus()
        self._write(run)
        self.summary()

    def _write(self, run: au.Run) -> None:
        events = au.live_events(run.id)
        state = (len(events), events[-1] if events else None, run.status)
        log = self.query_one("#watch-log", RichLog)
        if state == self._written or not log.size.width:
            return
        self._written = state
        # Follow the newest line unless the user scrolled up to read.
        follow, position = log.max_scroll_y - log.scroll_y <= 1, log.scroll_y
        log.clear()
        spoke = False
        for event in events:
            if event["kind"] == "text":
                words = _spoken(event["text"])
                if words:
                    log.write(Text(f"\n{words}\n", style="#e6edf3"))
                    spoke = True
            else:
                failed = event.get("ok") is False
                log.write(Text(f"  {_step_text(event['text'])}{'  (did not work)' if failed else ''}",
                               style=_ERROR if failed else _DIM, no_wrap=True, overflow="ellipsis"))
        if run.report and not spoke:
            log.write(Text(f"\n{run.report}\n", style="#e6edf3"))
        if not events and not run.report:
            log.write(Text(_doing_text(run) if run.status == "running" else au.outcome_text(run), style=_DIM))
        if follow:
            log.scroll_end(animate=False)
        else:
            log.scroll_to(y=position, animate=False)

    def summary(self) -> None:
        run = au.get_run(self.run_id)
        if run is None:
            return
        text = Text(no_wrap=True, overflow="ellipsis")
        if run.status == "running":
            text.append(f"{'⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'[int(time.time()) % 10]} Working, {_working_text(run)}\n", style=_TEXT)
            text.append(_doing_text(run), style=_DIM)
        else:
            text.append(f"{au.outcome_text(run)}\n", style=_TEXT)
            if run.status != "skipped":
                text.append(f"Took {au.format_duration(run.seconds)}, {au.progress(run.id)['steps']} steps", style=_DIM)
        self.footer(text, "↑↓ Scroll   ←→ Buttons   Enter Choose   Esc Back")

    def action_look(self, key: str) -> None:
        log = self.query_one("#watch-log", RichLog)
        {"up": log.scroll_up, "down": log.scroll_down, "pageup": log.scroll_page_up, "pagedown": log.scroll_page_down,
         "home": log.scroll_home, "end": log.scroll_end}[key](animate=False)

    def press(self, key: str) -> None:
        run = au.get_run(self.run_id)
        if key == "back" or run is None:
            self.dismiss(None)
        elif key == "stop":
            self.stop(run)
        elif key == "web":
            webbrowser.open(run.remote)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    def show_mine(self) -> None:
        self.dismiss(None)

    def action_switch_tab(self) -> None:
        self.dismiss(None)


class _BackgroundModal(ModalScreen[None]):
    """What the background start is, whether it works, and its switch."""

    BINDINGS = [Binding("escape", "close", "Back", priority=True)]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog automation-pick"):
            with Horizontal(id="modal-header"):
                yield Static(Text("Start automations when CMDAI CODE is closed", style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static("", id="background-text")
            yield _Button("switch", wide=True)
            yield _Button("back", wide=True)

    def on_mount(self) -> None:
        self.query_one("#b-back", _Button).show("Back")
        background.enabled(refresh=True)
        self.redraw()
        self.query_one("#b-switch").focus()
        self.set_interval(2.0, self.redraw)

    def redraw(self, problem: str = "") -> None:
        on, checked = background.enabled(), background.last_check()
        text = Text()
        for name, value in (
            ("Now", "On" if on else "Off, they start only while CMDAI CODE is open"),
            ("Last check", au.format_when(checked) if checked else "not yet"),
            ("Next start", self._next()),
        ):
            text.append(f"{name:<12}", style=_DIM)
            text.append(f"{value}\n", style="#e6edf3")
        text.append("\nOnce a minute Windows looks whether an automation should start. For that this adds one entry to the "
                    "Windows Task Scheduler, named CMDAI CODE automations. Turning it off removes the entry.\n\n"
                    "The computer must be on and not asleep, and you must be signed in.", style=_TEXT)
        if problem:
            text.append(f"\n\n{problem}", style=_ERROR)
        self.query_one("#background-text", Static).update(text)
        self.query_one("#b-switch", _Button).show("Turn off" if on else "Turn on")

    @staticmethod
    def _next() -> str:
        coming = [a for a in au.list_automations() if a.enabled and a.next_run_at and a.where == "local"]
        first = min(coming, key=lambda a: a.next_run_at, default=None)
        return f"{first.name}, {au.format_when(first.next_run_at)}" if first else "nothing is planned on this computer"

    def press(self, key: str) -> None:
        if key == "back":
            self.dismiss(None)
            return
        try:
            background.disable() if background.enabled(refresh=True) else background.enable()
            self.redraw()
        except Exception as exc:
            self.redraw(str(exc))

    def action_close(self) -> None:
        self.dismiss(None)


class _QuestionModal(ModalScreen[bool]):
    """Yes or no with real buttons. "Cancel" comes first, so Enter alone changes nothing."""

    BINDINGS = [Binding("escape", "close", "Back", priority=True)]

    def __init__(self, title: str, text: str, yes: str, danger: bool = False) -> None:
        super().__init__()
        self.question, self.text, self.yes, self.danger = title, text, yes, danger

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog automation-pick"):
            with Horizontal(id="modal-header"):
                yield Static(Text(self.question, style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            with VerticalScroll(id="question-scroll", can_focus=False):
                yield Static(Text(self.text, style=_TEXT), id="request-note")
            yield _Button("no", wide=True)
            yield _Button("yes", wide=True)

    def on_mount(self) -> None:
        self.query_one("#b-no", _Button).show("Cancel")
        self.query_one("#b-yes", _Button).show(self.yes)
        self.query_one("#b-yes").set_class(self.danger, "is-delete")
        self.query_one("#b-no").focus()

    def press(self, key: str) -> None:
        self.dismiss(key == "yes")

    def action_close(self) -> None:
        self.dismiss(False)


class _RequestModal(ModalScreen[Optional[str]]):
    """One line for CMDAI CODE: a wish, or the answer to its question."""

    BINDINGS = [Binding("escape", "close", "Back", priority=True)]

    def __init__(self, title: str, note: str, example: str = "") -> None:
        super().__init__()
        self.request_title, self.note, self.example = title, note, example

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog automation-pick"):
            with Horizontal(id="modal-header"):
                yield Static(Text(self.request_title, style="bold white"), id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static(Text(self.note, style=_TEXT), id="request-note")
            yield Input(placeholder=self.example, id="request-text")
            yield Static(Text("Enter Send   Esc Back", style=_DIM), id="automations-info")

    def on_mount(self) -> None:
        self.query_one("#request-text").focus()

    @on(Input.Submitted)
    def _sent(self, event: Input.Submitted) -> None:
        event.stop()
        if event.value.strip():
            self.dismiss(event.value.strip())

    def action_close(self) -> None:
        self.dismiss(None)


class AutomationsModal(_Page):
    """`/automations`: all of them. Dismisses with an id when its chat should open."""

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
                yield _Section("This computer", id="computer-title")
                yield _Rows(id="computer")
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
                state = f"Working now, {_working_text(run)}"
            elif run is not None and run.apply_state == "pending":
                state = "Changes are waiting for you"
            else:
                state = "Paused" if not a.enabled else au.outlook(a, background=True).split(",")[0]
            items.append((a.id, a.name, state))
            if run is not None and run.status == "running":
                notes[a.id] = f"Now: {_doing_text(run)}"
            elif run is not None:
                notes[a.id] = f"Last run {au.format_when(run.started_at)}: {au.outcome_text(run)}"
            else:
                notes[a.id] = f"{au.describe_schedule(a.schedule)}. Not run yet."
        self.query_one("#mine", _Rows).put(items or [("new", "Create your first automation", "")], notes=notes)
        on, checked = background.enabled(), background.last_check()
        self.query_one("#computer", _Rows).put(
            [("background", "Start automations when CMDAI CODE is closed", "On" if on else "Off")],
            notes={"background": f"Windows looks every minute. Last time {au.format_when(checked)}." if on and checked
                   else _HELP["background"]})
        for part in ("#computer-title", "#computer"):
            self.query_one(part).display = background.supported()
        self.summary()

    def summary(self) -> None:
        a = au.get_automation(self.target())
        text = ""
        if a is not None:
            running = any(r.status == "running" for r in au.list_runs(a.id))
            text = f"{a.name}: {au.outlook(a, running, background.enabled())}."
        self.footer(Text(text, style=_TEXT), "↑↓ Move   Enter Open   ←→ On or off   Tab New automation   Esc Close")

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        choice = str(event.option.id)
        if choice == "new":
            self.action_switch_tab()
        elif choice == "background":
            self.open_over(_BackgroundModal(), lambda _: self.redraw())
        else:
            self._open(choice)

    def switch(self, _key: str) -> None:
        self._try(background.disable if background.enabled(refresh=True) else background.enable)
        self.redraw()

    def action_switch_tab(self) -> None:
        """Open the other tab. What was typed there before is still in it."""
        form = AutomationFormModal({"workdir": self.workdir, "provider": self.provider, "model": self.model},
                                   unfinished=self._unfinished)

        def _closed(draft: Optional[Dict[str, Any]]) -> None:
            self._unfinished = None if draft else form.unfinished
            self._create(draft)

        self.app.push_screen(form, _closed)

    def _open(self, automation_id: str, connect: bool = False) -> None:
        def _closed(answer: Any) -> None:
            if answer == "chat":
                self.dismiss(automation_id)
                return
            self.redraw()
            if answer == "new":
                self.action_switch_tab()
            elif au.get_automation(automation_id):
                mine = self.query_one("#mine", _Rows)
                mine.focus()
                mine.put(mine.items, automation_id, mine.notes)

        self.app.push_screen(AutomationFormModal(automation_id=automation_id, connect=connect), _closed)

    def _create(self, draft: Optional[Dict[str, Any]]) -> None:
        if not draft:
            return
        # GitHub starts only after the user has seen which files would go there.
        where = draft.pop("where", "local")
        created = self._try(au.create_automation, **draft)
        if created is not None:
            self.redraw()
            self._open(created.id, connect=where == "github")

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


class AutomationFormModal(_Page):
    """One automation with everything about it: name, when, what, how.

    With ``automation_id`` every change is saved at once and the buttons can
    also run or delete it. Without, it dismisses with the settings of a new one.
    """

    _DEFAULTS: Dict[str, Any] = {
        "schedule": "daily 09:00", "access": "full", "apply": "ask", "files": "latest", "conflict": "ask",
        "missed": "once", "sync": "auto", "check": "", "max_minutes": 0, "notify": True,
        "provider": "", "model": "", "name": "", "prompt": "", "where": "local", "workdir": "",
    }

    def __init__(self, draft: Optional[Dict[str, Any]] = None, automation_id: str = "", connect: bool = False,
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

    def _load(self, values: Dict[str, Any]) -> None:
        a = au.get_automation(self.automation_id) if self.automation_id else None
        if a is not None:
            values = {key: getattr(a, key) for key in self._DEFAULTS}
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
                yield _Section("Right now", id="live-title")
                yield _Rows(id="live")
                yield _Section("Waiting for you", id="waiting-title")
                yield _Rows(id="waiting")
                yield _Section("Name", id="name-title")
                yield _FormInput(value=self.values["name"], placeholder="For example: Weekly app update", id="f-name")
                yield _Section("When should it run", id="when-title")
                yield _Rows(id="when")
                yield _Section("What should it do")
                yield _FormText(self.values["prompt"], id="f-prompt", tab_behavior="focus",
                                placeholder="For example: Update the packages, run the tests and fix what breaks")
                yield _Section("How should it work")
                yield _Rows(id="how")
                yield _Section("Past runs", id="runs-title")
                yield _Rows(id="runs")
            with Vertical(id="automations-footer"):
                yield Static("", id="automations-help")
                with Horizontal(id="automations-buttons"):
                    for key in ("save", "run", "chat", "pause", "send", "undo"):
                        yield _Button(key)
                yield _Button("edit", wide=True)
                yield _Button("main", wide=True)
                yield Static("", id="automations-hints")

    def on_mount(self) -> None:
        super().on_mount()
        if self.is_new:
            self.query_one("#f-name").focus()
            return
        self.query_one(next((s for s in ("#waiting", "#live") if self.query_one(s).display), "#f-name")).focus()
        if self.connect_first:
            self.call_after_refresh(self._ask_to_send if cloud.connected_repo() else self._choose_connection)

    def on_resize(self) -> None:
        self.set_class(self.size.height < 34, "is-small")

    # ------------------------------------------------------------ drawing

    def _places(self) -> Dict[str, str]:
        places = dict(au.connected_places())
        if self.is_new:
            places.setdefault("github", "GitHub (connect after creating)")
        elif self.values["where"] not in places:
            places[self.values["where"]] = au.place_label(self.values["where"])
        return places

    def _names(self, key: str) -> Dict[str, str]:
        """Every value a setting can take."""
        current = self._value(key)
        if key == "repeat":
            # Older automations may have a schedule that is no longer offered.
            return {**_REPEAT, **({current: _OLD_REPEAT[current]} if current in _OLD_REPEAT else {})}
        if key == "every":
            return {current: _INTERVALS.get(current, current), **_INTERVALS}
        if key == "where":
            return self._places()
        if key == "notify":
            return {"on": "Yes", "off": "No"}
        if key == "max_minutes":
            return {**_LIMITS, current: _LIMITS.get(current, f"{current} minutes")}
        if key == "check":
            own = {current: current} if current else {}
            return {"auto": "Find it automatically", **own, "type": "Write my own command"}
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
            when.append(("days", "Day of the week", ", ".join(_WEEK[d] for d in _WEEK if d in w["days"])))
        elif repeat == "interval":
            when.append(("every", "Every", _INTERVALS.get(w["every"], w["every"])))
        if repeat not in ("manual", "interval", "cron"):
            when.append(("time", "Time", w["time"]))
        self.query_one("#when", _Rows).put(when, keep)

        def choice(key: str) -> Tuple[str, str, str]:
            return key, _CHOICES[key][0], _CHOICES[key][1][v[key]]

        how = [("where", "Where it runs", self._places()[v["where"]]),
               ("model", "AI model", v["model"].rsplit("/", 1)[-1] or "the one set in the app"),
               ("workdir", "Project folder", v["workdir"]), choice("access")]
        if v["access"] != "read":
            how += [choice("apply"), choice("conflict"),
                    ("check", "How to test the project", v["check"] or "Find it automatically")]
        how += [choice("files"), choice("sync" if v["where"] == "github" else "missed"),
                ("max_minutes", "Time limit", self._names("max_minutes")[self._value("max_minutes")]),
                ("notify", "Tell me when it is done", "Yes" if v["notify"] else "No")]
        self.query_one("#how", _Rows).put(how, keep)
        self._draw_waiting(a)
        self._draw_runs(a)
        self._draw_buttons(a)
        self.summary()

    def _draw_waiting(self, a: Optional[au.Automation]) -> None:
        waiting: List[Tuple[str, str, str]] = []
        run = au.pending_run(a.id) if a else None
        if run is not None:
            count = len(run.changed_files)
            waiting.append(("view", "View changes", f"{count} file{'' if count == 1 else 's'}"))
            if run.conflicts:
                waiting += [("apply-mine", "Save, keep my version", ""),
                            ("apply-theirs", "Save, use the agent's version", "")]
            else:
                waiting.append(("apply-now", "Save to my project", ""))
            waiting.append(("reject", "Reject", ""))
        rows = self.query_one("#waiting", _Rows)
        had_focus = rows.has_focus
        rows.put(waiting)
        rows.display = self.query_one("#waiting-title").display = bool(waiting)
        if had_focus and not waiting:
            self.query_one("#when").focus()

    def _draw_runs(self, a: Optional[au.Automation]) -> None:
        runs = au.list_runs(a.id) if a else []
        working = [r for r in runs if r.status == "running"]
        past = [r for r in runs if r.status != "running"][:10]
        self._fill_rows("#live", [(r.id, "Watch what it does", _working_text(r)) for r in working],
                        {r.id: f"Now: {_doing_text(r)}" for r in working})
        self._fill_rows("#runs", [(r.id, au.format_when(r.started_at), "Skipped" if r.status == "skipped" else
                                   f"{r.status.capitalize()}, {au.format_duration(r.seconds)}") for r in past],
                        {r.id: au.outcome_text(r) for r in past})

    def _fill_rows(self, section: str, items: List[Tuple[str, str, str]], notes: Dict[str, str]) -> None:
        """Show a section that is there only when it has something in it."""
        rows = self.query_one(section, _Rows)
        had_focus = rows.has_focus
        rows.put(items, notes=notes)
        rows.display = self.query_one(f"{section}-title").display = bool(items)
        if had_focus and not items:
            waiting = self.query_one("#waiting")
            (waiting if waiting.display else self.query_one("#when")).focus()

    def _draw_buttons(self, a: Optional[au.Automation]) -> None:
        def button(id: str, label: str, key: str = "") -> None:
            self.query_one(f"#b-{id}", _Button).show(label, key)

        runs = au.list_runs(a.id) if a else []
        running = any(r.status == "running" for r in runs)
        button("save", "Save" if a else "")
        button("run", ("Stop" if running else "Run now") if a else "", "stop" if running else "run")
        button("chat", "Open chat" if any(r.status not in ("running", "skipped") for r in runs) else "")
        button("pause", ("Pause" if a.enabled else "Resume") if a else "", "pause" if a and a.enabled else "resume")
        button("send", "Send files" if a and a.where == "github" else "")
        button("undo", "Undo changes" if runs and runs[0].apply_state == "applied" else "")
        # Only a single connected model can do it.
        able = self.values["model"] and self.values["provider"] not in ("", "orchestrator")
        button("edit", ("Working…" if self.busy else "Edit with CMDAI CODE") if able else "")
        if a:
            button("main", "Delete", "delete")
        else:
            button("main", "Create automation", "create")
        self.query_one("#b-main").set_class(a is not None, "is-delete")
        self.query_one("#automations-buttons").display = a is not None
        focused = self.focused
        if isinstance(focused, _Button) and not focused.display:
            self.query_one("#b-main").focus()

    def summary(self) -> None:
        """When it runs next, then the focused button or what went wrong."""
        text = Text(no_wrap=True, overflow="ellipsis")
        a = au.get_automation(self.automation_id) if self.automation_id else None
        focused = self.focused
        following = au.next_run(join_schedule(self.when))
        if a is not None:
            running = any(r.status == "running" for r in au.list_runs(a.id))
            text.append(f"{au.describe_schedule(a.schedule)}.  {au.outlook(a, running, background.enabled())}.", style=_TEXT)
        elif self.when["repeat"] == "once" and not following:
            text.append("This date and time have passed. Choose a later one.", style=_ERROR)
        else:
            text.append(au.describe_schedule(join_schedule(self.when)), style=_TEXT)
            if following:
                text.append(f".  Next: {au.format_when(following)}", style=_TEXT)
        if self.problem:
            text.append(f"\n{self.problem}", style=_ERROR)
        elif self.busy:
            text.append("\nCMDAI CODE is changing the settings…", style=_DIM)
        elif self.note:
            text.append(f"\n{self.note}", style=_TEXT)
        elif isinstance(focused, _Button):
            text.append(f"\n{_HELP.get(focused.key, '')}", style=_DIM)
        elif self.values["where"] == "github" and cloud.last_error() and a is not None:
            text.append(f"\nGitHub: {cloud.last_error()}", style=_ERROR)
        elif a is not None and au.list_runs(a.id):
            last = au.list_runs(a.id)[0]
            text.append(f"\nLast run {au.format_when(last.started_at)}: {au.outcome_text(last)}", style=_DIM)
        self.footer(text, "Arrows Move   Enter Choose   Tab My automations   Esc Back" if self.is_new
                    else "Arrows Move   Enter Choose   Tab New automation   Esc Back")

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
            self.values[key] = value == "on" if key == "notify" else int(value) if key == "max_minutes" else value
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
        if event.option_list.id == "waiting":
            self._review(key)
        elif event.option_list.id in ("live", "runs"):
            self._ask(_WatchModal(key), lambda _: None)
        elif key == "where" and not self.is_new:
            self._choose_place()
        elif key == "days" and self.when["repeat"] == "days":
            self._ask(_PickModal("On which days", _WEEK, self.when["days"], many=True),
                      lambda days: self._set("days", days) if days else self._complain("Choose at least one day."))
        elif key == "days":
            self._ask(_PickModal("On which day", _WEEK, self.when["days"][0]), lambda day: day and self._set("days", [day]))
        elif key == "model":
            from .models import ModelSelectModal
            self._ask(ModelSelectModal(self.values["provider"], self.values["model"]), self._model_picked)
        elif key in ("date", "day"):
            self._ask(_CalendarModal(self.when[key]), lambda day: day and self._set(key, day))
        elif key == "time":
            self._ask(_TimeModal(self.when["time"]), lambda time: time and self._set("time", time))
        elif key == "workdir":
            self._ask(_FolderModal(self.values["workdir"]), lambda folder: folder and self._set("workdir", folder))
        elif key != "cron":
            title = next(name for k, name, _ in event.option_list.items if k == key)
            self._ask(_PickModal(title, self._names(key), self._value(key) or "auto", notes=_VALUE_HELP.get(key)),
                      lambda new: new is not None and self._picked(key, new))

    def _picked(self, key: str, new: str) -> None:
        if key == "check":
            if new == "type":
                self._ask(_PromptScreen("Command that tests the project", self.values["check"]),
                          lambda typed: typed and self._set("check", typed))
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
        elif key == "edit":
            self._edit()
        elif au.get_automation(self.automation_id) is None:
            self.redraw()
        elif key == "save":
            self._leave(None)
        elif key == "chat":
            self._leave("chat")
        elif key == "run":
            self._store_texts()
            self.run_now()
        elif key in ("pause", "resume"):
            self._try(au.update_automation, self.automation_id, enabled=key == "resume")
            self.redraw()
        elif key == "delete":
            self.delete()
        elif key == "send":
            self._in_background("Sending files to GitHub…", lambda: cloud.sync(self.automation_id),
                                lambda sent: self.say("Sent." if sent else "GitHub already has the newest files."))
        elif key == "stop":
            for run in au.list_runs(self.automation_id):
                if run.status == "running":
                    self.stop(run)
        elif key == "undo":
            if self._try(au.undo_run, au.list_runs(self.automation_id)[0].id):
                self.say("Undone.")
            self.redraw()

    def _review(self, choice: str) -> None:
        run = au.pending_run(self.automation_id)
        if run is None:
            self.redraw()
            return
        if choice == "view":
            self._ask(_ChangesModal(run), lambda _: None)
            return
        if choice == "reject":
            done = self._try(au.reject_run, run.id)
        else:
            done = self._try(au.apply_run, run.id, conflict={"apply-mine": "mine", "apply-theirs": "theirs"}.get(choice, ""))
        if done is not None:
            self.say("Both you and the agent changed the same lines. Choose which version to keep."
                     if done.conflicts else au.outcome_text(done))
        self.redraw()

    # -------------------------------------------------------------- places

    def _choose_place(self) -> None:
        def _chosen(place: Optional[str]) -> None:
            if place == "connect":
                self._choose_connection()
            elif place == "github":
                self._ask_to_send()
            elif place:
                self._set("where", place)

        self._ask(_PickModal("Where it runs", {**self._places(), "connect": "+ Connect another place"}, self.values["where"],
                             notes={**_VALUE_HELP["where"], "connect": "Set up a new place to run."}), _chosen)

    def _choose_connection(self) -> None:
        ways = {"github-git": "GitHub, with your Git login"}
        notes = {"github-git": "Uses the login Git already has. The browser opens if there is none.",
                 "github-browser": "Shows a code to type on github.com.",
                 "github-token": "A classic token with the permissions repo and workflow."}
        if cloud.CLIENT_ID:
            ways["github-browser"] = "GitHub, with a code in the browser"
        ways["github-token"] = "GitHub, with an access token"
        if cloud.connected_repo():
            ways["github-off"] = "Disconnect GitHub"
            notes["github-off"] = f"Now connected: {cloud.connected_repo()}"
        self._ask(_PickModal("Connect another place", ways, "", notes=notes), lambda how: how and self._connect(how))

    def _connect(self, how: str) -> None:
        if how == "github-off":
            self._in_background("Disconnecting…", cloud.disconnect, lambda _: self.say("GitHub is disconnected."))
            return

        def _agreed(yes: Optional[bool]) -> None:
            if not yes:
                return
            if how == "github-git":
                self._in_background("Waiting for the GitHub login…",
                                    lambda: cloud.connect(cloud.git_login_token(interactive=True), "git"), self._connected)
            elif how == "github-token":
                self._ask(_TokenScreen("GitHub access token"), lambda token: token and self._in_background(
                    "Connecting…", lambda: cloud.connect(token, "token"), self._connected))
            else:
                self._in_background("Asking GitHub for a code…", cloud.start_browser_login, self._show_code)

        self._ask(_QuestionModal(
            "Connect GitHub",
            "CMDAI CODE will create one private repository, CMDAI-Code-Cloud, for all your automations.\n\n"
            "GitHub has no narrower permission for this, so the login could also reach your other repositories. "
            "CMDAI CODE does not use them, and the login is stored only on this computer.",
            "Connect"), _agreed)

    def _show_code(self, data: Dict[str, Any]) -> None:
        webbrowser.open(str(data.get("verification_uri") or f"{cloud.GIT_URL}/login/device"))
        self._in_background(
            f"Enter the code {data.get('user_code')} at {data.get('verification_uri')}",
            lambda: cloud.connect(cloud.wait_for_browser_login(data, lambda: not self.is_attached), "browser"),
            self._connected)

    def _connected(self, repo: str) -> None:
        self.say(f"Connected. Automations will use {repo}.")
        self._ask_to_send()

    def _ask_to_send(self) -> None:
        subject = self.automation_id

        def _moved(_: Any) -> None:
            self._load(self._DEFAULTS)
            self.redraw("where")
            self.say("Ready. It now runs on GitHub, also when this computer is off.")

        def _answered(plan: Dict[str, Any], yes: Optional[str]) -> None:
            if yes == "send":
                self._in_background("Sending files to GitHub…",
                                    lambda: cloud.move_to_github(subject, plan["workdir"]), _moved)

        self._in_background("Checking the files…", lambda: cloud.preview(subject), lambda plan: self._ask(
            _SendModal(plan), lambda yes: _answered(plan, yes)))

    # ---------------------------------------------------- filled by a model

    def switch(self, key: str) -> None:
        self._set(key, "off" if self.values[key] else "on")

    def _edit(self) -> None:
        """Let the model change this automation the way the user asks."""
        if self.busy:
            return

        def _asked(wish: Optional[str]) -> None:
            if wish:
                self._send([{"role": "user", "content": wish}])

        self.open_over(_RequestModal(
            "Edit with CMDAI CODE", "Say what to set up or change. It can change the name, the time, the task, what the "
            "agent may do and what happens when it finishes.", "For example: run it every Friday at 18:00"), _asked)

    def _send(self, messages: List[Dict[str, str]]) -> None:
        self._store_texts()
        now = {"name": self.query_one("#f-name", Input).value.strip(),
               "prompt": self.query_one("#f-prompt", TextArea).text.strip(), "schedule": join_schedule(self.when),
               "access": self.values["access"], "apply": self.values["apply"]}
        self.busy, self.problem, self.note = True, "", ""
        self.redraw()
        app, folder, provider, model = self.app, self.values["workdir"], self.values["provider"], self.values["model"]

        def _work() -> None:
            try:
                result = au.draft_automation(messages, folder, provider, model, current=now)
            except Exception as exc:
                result = {"error": str(exc)}
            try:
                app.call_from_thread(self._edited, messages, now, result)
            except RuntimeError:
                pass  # The app closed while the model was thinking.

        threading.Thread(target=_work, daemon=True, name="cmdai-automation-edit").start()

    def _edited(self, messages: List[Dict[str, str]], before: Dict[str, Any], result: Dict[str, Any]) -> None:
        if not self.is_attached:
            return
        self.busy = False
        self.redraw()
        if result.get("error"):
            self._complain(result["error"])
            return
        if result.get("question"):
            asked = str(result["question"])

            def _answered(answer: Optional[str]) -> None:
                if answer:
                    self._send(messages + [{"role": "assistant", "content": asked}, {"role": "user", "content": answer}])

            self.open_over(_RequestModal("CMDAI CODE asks", asked), _answered)
            return
        change = {key: value for key, value in result.items() if key in before and value != before[key]}
        if not change:
            self.note = "CMDAI CODE changed nothing."
        elif self._store(change):
            if "name" in change:
                self.query_one("#f-name", Input).value = change["name"]
            if "prompt" in change:
                self.query_one("#f-prompt", TextArea).text = change["prompt"]
            if "schedule" in change:
                self.when = split_schedule(change["schedule"])
            self.values.update({k: v for k, v in change.items() if k != "schedule"})
            self.touched.update(change)
            names = {"name": "name", "prompt": "task", "schedule": "time", "access": "what it may do",
                     "apply": "what happens when it finishes"}
            self.note = f"Changed by CMDAI CODE: {', '.join(names[key] for key in change)}."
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
            if self.values["where"] == "github":
                cloud.cron_for(schedule)
        except ValueError as exc:
            self._complain(exc)
            return
        name = " ".join(self.query_one("#f-name", Input).value.split())[:60] or " ".join(prompt.split())[:40]
        self.dismiss({**self.values, "name": name, "prompt": prompt, "schedule": schedule})


class AutomationNoticeModal(_ListModal):
    """What finished while CMDAI CODE was closed. The highlighted run unfolds."""

    def __init__(self, runs: List[au.Run]) -> None:
        super().__init__()
        self.runs = runs
        self._open = -1

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="automations-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("[bold white]While you were away[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield OptionList(*[Option(self._line(r, False), id=r.id) for r in self.runs], id="modal-list")
            yield Static(Text("↑↓ select   Enter open chat   Esc later", style=_DIM), id="automations-info")

    def on_mount(self) -> None:
        self.listing.focus()
        self.listing.highlighted = 0
        self._unfold(0)

    @staticmethod
    def _line(run: au.Run, unfolded: bool) -> Text:
        line = Text()
        line.append(f"{'▾' if unfolded else '▸'} {run.name[:40]:<42}", style="bold")
        line.append(f"{au.format_when(run.started_at):<16}{au.format_duration(run.seconds)}")
        if unfolded:
            if run.changes:
                line.append("\n    What changed")
                for change in run.changes:
                    line.append(f"\n    - {change}")
            line.append(f"\n    {au.outcome_text(run)}")
        return line

    def _unfold(self, index: int) -> None:
        if index == self._open:
            return
        if 0 <= self._open < len(self.runs):
            self.listing.replace_option_prompt_at_index(self._open, self._line(self.runs[self._open], False))
        self._open = index
        self.listing.replace_option_prompt_at_index(index, self._line(self.runs[index], True))

    @on(OptionList.OptionHighlighted)
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        self._unfold(event.option_index)

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(self.runs[event.option_index].automation_id)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)
