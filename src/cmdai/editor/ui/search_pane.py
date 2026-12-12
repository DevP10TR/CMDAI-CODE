"""Panel SEARCH - wyszukiwanie w calym projekcie z wlasnym polem.

Zakladka jest samodzielna: ma wlasny pasek wyszukiwania na gorze i liste
wynikow pod nim. Wczesniej po kliknieciu SEARCH widac bylo tylko hint
"type in the search field", choc w panelu nie bylo zadnego pola - teraz
Enter w polu uruchamia skan, a pasek Ctrl+F nadal synchronizuje zapytanie.

Wyniki sa plikami z trafieniami; klik w plik rozwija, klik w trafienie
otwiera plik i stawia kursor. Skanowanie leci w watku, bo
`find_in_project` czyta pliki i blokuje UI na czas rzedu setek
milisekund - przy wiekszym projekcie to widoczne szarpniecie.
"""
from __future__ import annotations

import asyncio
import os
from typing import List, Optional

from rich.text import Text
from textual import on
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Input, Static

from ..core.search import FileHits, Options, SearchError, find_in_project
from ..icons.registry import icons
from .clickable import MouseActivatable

CHEVRON_CLOSED = "\u25f8"
CHEVRON_OPEN = "\u25be"
FILE_FG = "#58a6ff"
MATCH_FG = "#d29922"
DIM_FG = "#6e7681"
HIT_BG = "#3a2d0d"


class SearchFileHeader(MouseActivatable, Static):
    """One file with its hit count; click toggles the group."""

    DEFAULT_CSS = """
    SearchFileHeader {
        width: 100%;
        height: 1;
        padding: 0 1;
        background: transparent;
        color: #c9d1d9;
    }
    SearchFileHeader:hover {
        background: #21262d;
    }
    """

    class Clicked(Message):
        def __init__(self, path: str) -> None:
            super().__init__()
            self.path = path

    def __init__(self, path: str, name: str, count: int,
                 collapsed: bool, **kwargs):
        super().__init__(self._build(path, name, count, collapsed), **kwargs)
        self.path = path

    @staticmethod
    def _build(path: str, name: str, count: int, collapsed: bool) -> Text:
        text = Text()
        text.append(CHEVRON_CLOSED if collapsed else CHEVRON_OPEN,
                    style=DIM_FG)
        text.append(" ")
        text.append_text(Text.from_markup(icons.get_file_icon(path)))
        text.append(name, style=f"bold {FILE_FG}")
        text.append(f"   {count}", style=DIM_FG)
        return text

    def on_activate(self) -> None:
        self.post_message(self.Clicked(self.path))


class SearchHitRow(MouseActivatable, Static):

    DEFAULT_CSS = """
    SearchHitRow {
        width: 100%;
        height: 1;
        padding: 0 1 0 5;
        background: transparent;
        color: #c9d1d9;
    }
    SearchHitRow:hover {
        background: #21262d;
    }
    """

    class Clicked(Message):
        def __init__(self, path: str, row: int, col: int) -> None:
            super().__init__()
            self.path = path
            self.row = row
            self.col = col

    def __init__(self, path: str, row: int, col: int, preview: str,
                 needle: str, **kwargs):
        super().__init__(self._build(row, preview, needle), **kwargs)
        self.path = path
        self.row = row
        self.col = col

    @staticmethod
    def _build(row: int, preview: str, needle: str) -> Text:
        text = Text()
        text.append(f"{row + 1:>4}: ", style=DIM_FG)
        # Highlight the needle inside the preview so the eye lands on it.
        start = preview.find(needle) if needle else -1
        if start < 0 and needle:
            start = preview.lower().find(needle.lower())
        if start < 0:
            text.append(preview, style="#c9d1d9")
            return text
        text.append(preview[:start], style="#c9d1d9")
        text.append(preview[start:start + len(needle)], style=f"bold {MATCH_FG}")
        text.append(preview[start + len(needle):], style="#c9d1d9")
        return text

    def on_activate(self) -> None:
        self.post_message(self.Clicked(self.path, self.row, self.col))


class SearchPane(Vertical):
    """Project-wide search: input on top, results below."""

    DEFAULT_CSS = """
    SearchPane {
        width: 100%;
        height: 100%;
        background: #0d1117;
    }
    #project-search-bar {
        width: 100%;
        height: 1;
        background: #161b22;
        border-bottom: solid #21262d;
        padding: 0 1;
    }
    #project-search-input {
        width: 1fr;
        height: 1;
        background: transparent;
        border: none;
        color: #e6edf3;
        padding: 0;
    }
    #project-search-input:focus {
        background: transparent;
        border: none;
    }
    #project-search-input .input--placeholder {
        color: #6e7681;
    }
    #project-search-input .input--cursor {
        background: #ffffff;
        color: #0d1117;
    }
    #project-search-hint {
        width: auto;
        height: 1;
        color: #6e7681;
        padding: 0 1;
    }
    #search-results {
        width: 100%;
        height: 1fr;
        background: #0d1117;
        padding: 0 1;
        scrollbar-size-vertical: 1;
        scrollbar-color: #30363d;
        scrollbar-background: #0d1117;
    }
    """

    class Opened(Message):
        def __init__(self, path: str, row: int, col: int) -> None:
            super().__init__()
            self.path = path
            self.row = row
            self.col = col

    class Scanned(Message):
        """Scan finished - carries the summary line for the tab."""

        def __init__(self, files: int, hits: int, scanned: int,
                     truncated: bool) -> None:
            super().__init__()
            self.files = files
            self.hits = hits
            self.scanned = scanned
            self.truncated = truncated

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._root = "."
        self._pliki: List[FileHits] = []
        self._zwiniete = set()
        self._needle = ""
        self._kolejka = None

    def compose(self):
        with Horizontal(id="project-search-bar"):
            yield Input(
                placeholder="Search in files... (Enter)",
                id="project-search-input",
            )
            yield Static("Enter", id="project-search-hint")
        yield VerticalScroll(id="search-results")

    def set_root(self, root: str) -> None:
        self._root = os.path.abspath(root)

    def _results(self) -> Optional[VerticalScroll]:
        try:
            return self.query_one("#search-results", VerticalScroll)
        except Exception:
            return None

    def _sync_input(self, text: str) -> None:
        try:
            inp = self.query_one("#project-search-input", Input)
        except Exception:
            return
        if inp.value != text:
            inp.value = text

    def focus_input(self) -> None:
        try:
            self.query_one("#project-search-input", Input).focus()
        except Exception:
            pass

    def clear(self) -> None:
        self._pliki = []
        self._needle = ""
        self._sync_input("")
        self.run_worker(self._wypisz(), group="search-render", exclusive=True)

    async def search(self, needle: str, op: Options = Options()) -> None:
        """Run the scan without blocking the UI."""
        self._needle = needle
        self._sync_input(needle)
        if not needle:
            self._pliki = []
            self._zwiniete = set()
            await self._wypisz()
            self.post_message(self.Scanned(0, 0, 0, False))
            return
        await self._skanuj(needle, op)

    async def _skanuj(self, needle: str, op: Options) -> None:
        try:
            pliki, przejrzane, uciete = await asyncio.to_thread(
                find_in_project, self._root, needle, op)
        except SearchError as exc:
            await self._show_message(f"Bad regex: {exc}", error=True)
            self.post_message(self.Scanned(0, 0, 0, False))
            return
        except asyncio.CancelledError:
            raise
        self._pliki = pliki
        self._zwiniete = set()
        await self._wypisz()
        self.post_message(self.Scanned(
            len(pliki), sum(p.count for p in pliki), przejrzane, uciete))

    def _zbuduj(self):
        """Widgets for the current state, or `None` if nothing changed."""
        if not self._needle:
            return [Static(
                Text("Type a query and press Enter to search the whole project.",
                     style=DIM_FG),
                id="search-hint",
            )]
        if not self._pliki:
            return [Static(
                Text(f"No results for '{self._needle}'.", style=DIM_FG),
                id="search-hint",
            )]
        dzieci = []
        for plik in self._pliki:
            nazwa = os.path.relpath(plik.path, self._root)
            zwiniety = plik.path in self._zwiniete
            dzieci.append(SearchFileHeader(plik.path, nazwa, plik.count,
                                           zwiniety))
            if zwiniety:
                continue
            for m in plik.matches:
                dzieci.append(SearchHitRow(plik.path, m.row, m.col,
                                           m.preview, self._needle))
        return dzieci

    async def _show_message(self, message: str, error: bool = False) -> None:
        results = self._results()
        if results is None:
            return
        color = "#f85149" if error else DIM_FG
        await results.remove_children()
        if results.is_attached:
            results.mount(Static(Text(message, style=color), id="search-hint"))

    async def _wypisz(self) -> None:
        """Replace the result list with a freshly built one.

        THE one thing that matters here: `remove_children()` returns an
        `AwaitRemove`, and `Widget.mount` raises `MountError` unless
        the target is attached. We await the removal of the inner
        results container (the pane itself stays mounted even when its
        tab is hidden), then mount.
        """
        dzieci = self._kolejka if self._kolejka is not None else self._zbuduj()
        self._kolejka = None
        if not dzieci:
            return
        results = self._results()
        if results is None:
            self._kolejka = dzieci
            return
        await results.remove_children()
        if results.is_attached:
            results.mount_all(dzieci)
        else:
            self._kolejka = dzieci

    def mount_queued(self) -> None:
        """Mount pending results, for a pane that just became visible."""
        if not self._kolejka:
            return
        results = self._results()
        if results is not None and results.is_attached:
            dzieci, self._kolejka = self._kolejka, None
            results.mount_all(dzieci)

    def on_show(self, event) -> None:
        self.mount_queued()

    @on(Input.Submitted, "#project-search-input")
    def _on_search_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        needle = event.value.strip()
        self.run_worker(self.search(needle), group="project-search",
                        exclusive=True)

    def on_search_file_header_clicked(
        self, event: SearchFileHeader.Clicked
    ) -> None:
        event.stop()
        if event.path in self._zwiniete:
            self._zwiniete.discard(event.path)
        else:
            self._zwiniete.add(event.path)
        self.run_worker(self._wypisz(), group="search-render", exclusive=True)

    def on_search_hit_row_clicked(self, event: SearchHitRow.Clicked) -> None:
        event.stop()
        self.post_message(self.Opened(event.path, event.row, event.col))
