"""The chat of `cmdai code --sdk`: the look of Tiny, with several conversations at once.

It only shows what the server does. Closing it stops nothing.
"""

from __future__ import annotations

import asyncio
import os
import queue
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from prompt_toolkit.application import Application, run_in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout.containers import ConditionalContainer, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.layout import Layout
from prompt_toolkit.layout.processors import AfterInput, BeforeInput, ConditionalProcessor
from prompt_toolkit.styles import Style, merge_styles
from prompt_toolkit.utils import get_cwidth
from rich.align import Align
from rich.console import Console
from rich.markup import escape
from rich.padding import Padding
from rich.text import Text

from ..agent.runner import _strip_xml_tool_calls_clean
from ..core.branding import get_hero_logo, get_plain_logo
from ..core.capabilities import clean_model_name
from ..core.releases import get_display_version
from ..core.settings import get_settings
from ..core.tiny_cli import (
    _INLINE_STYLE,
    TinySession,
    _build_finished_tool_renderable,
    _format_short_dir,
    _format_tool_target_summary,
    _get_inline_matches,
    _list_workspace_files,
    _parse_tool_args_dict,
)
from ..core.tiny_pickers import pick_mode_inline, pick_model_inline
from ..sdk import CMDAIClient, Conversation
from .conversations import APPROVAL, MODES, ServiceError

COMMANDS: List[Tuple[str, str]] = [
    ("/new", "Start another chat"),
    ("/sessions", "All chats on this server"),
    ("/stop", "Stop this chat"),
    ("/models", "Select provider and model"),
    ("/mode", "Switch agent mode (auto / plan / code)"),
    ("/connect", "Address and token for your own programs"),
    ("/mcp", "Turn MCP servers, browser and subagents on or off"),
    ("/folders", "Folders agents may work in (/folders <path> adds one)"),
    ("/sandbox", "Show whether commands run isolated"),
    ("/shutdown", "Stop the server and every chat"),
    ("/exit", "Leave; running chats go on"),
]
_PICKERS = {"/sessions", "/models", "/mode", "/mcp", "/folders", "/exit", "/shutdown"}
_BUSY = ("working", "waiting", "queued")
_MARKS = {
    "working": ("●", "class:mode-auto", "working"), "waiting": ("?", "class:mode-plan", "needs you"),
    "queued": ("○", "class:meta-dim", "queued"), "done": ("✓", "class:mode-auto", "done"),
    "failed": ("✖", "class:bad", "failed"), "stopped": ("■", "class:meta-dim", "stopped"),
    "idle": ("○", "class:meta-dim", "new"),
}
_STYLE = merge_styles([_INLINE_STYLE, Style.from_dict({
    "bad": "#ff7b72 bold", "tab": "bg:#1c2430 #79c0ff bold",
    # The input panel, the same flat one as on the main screen.
    "box": "bg:#161b22", "model": "#58a6ff",
    "key": "#e6edf3 bold",
})])
_HINTS = (("shift+tab", "mode"), ("ctrl+n", "new chat"), ("/", "commands"))


def _cut(text: str, width: int) -> str:
    """The text in exactly `width` columns or fewer; wide letters count as two."""
    text = " ".join(str(text).split())
    if get_cwidth(text) <= width:
        return text
    while text and get_cwidth(text) > width - 1:
        text = text[:-1]
    return text + "…"


def _pad(text: str, width: int) -> str:
    text = _cut(text, width)
    return text + " " * (width - get_cwidth(text))


def _clock(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600}:{whole % 3600 // 60:02d}:{whole % 60:02d}" if whole >= 3600 else f"{whole // 60:02d}:{whole % 60:02d}"


class Choice:
    """Provider, model and mode for the next chat, in the shape the pickers of Tiny expect."""

    resolve_effective_model = TinySession.resolve_effective_model
    apply_selected_model = TinySession.apply_selected_model

    def __init__(self, provider: str = "", model: str = ""):
        self.settings = get_settings()
        config = self.settings.config
        self.provider = provider or str(config.get("default_provider") or "")
        self.model = model or str(config.get("default_model") or "")
        self.thinking_level = ""
        mode = str((config.get("agent") or {}).get("mode") or "auto").lower()
        self.mode = mode if mode in MODES else "auto"


class Screen:
    """State of the window. Network calls run in threads; only the ticker touches the display."""

    def __init__(self, client: CMDAIClient, console: Optional[Console] = None, choice: Optional[Choice] = None):
        self.client = client
        self.console = console or Console(highlight=False)
        self.choice = choice or Choice(client.provider, client.model)
        self.chats: List[Dict[str, Any]] = []
        self.opened: List[str] = []
        self.active: Optional[Conversation] = None
        self.online = True
        self.notice = ("", 0.0)
        self.closed = False
        self.stream = ""
        self.tool: Optional[Tuple[str, str, float]] = None
        self.question: Optional[Dict[str, Any]] = None
        self.selected = 0
        self.state = "idle"
        self._reader = 0
        self._inbox: Deque[Tuple[int, Dict[str, Any]]] = deque()
        self._jobs: "queue.Queue[Optional[Callable[[], None]]]" = queue.Queue()
        threading.Thread(target=self._work, daemon=True).start()
        threading.Thread(target=self._poll, daemon=True).start()

    # ------------------------------------------------------ background

    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            try:
                job()
            except ServiceError as exc:
                self.say(str(exc))
            except Exception as exc:
                self.say(f"{type(exc).__name__}: {exc}")

    def _poll(self) -> None:
        while not self.closed:
            self.refresh()
            time.sleep(0.7)

    def refresh(self) -> None:
        try:
            self.chats = self.client.conversations()
            self.online = True
        except ServiceError:
            self.online = False

    def _read(self, chat: Conversation, number: int) -> None:
        try:
            for event in chat.events():
                if self._reader != number or self.closed:
                    return
                self._inbox.append((number, event))
        except ServiceError as exc:
            if self._reader == number and not self.closed:
                self.say(str(exc))

    def later(self, job: Callable[[], None]) -> None:
        self._jobs.put(job)

    def say(self, text: str, seconds: float = 5.0) -> None:
        self.notice = (text, time.time() + seconds)

    def close(self) -> None:
        self.closed = True
        self._reader += 1
        self._jobs.put(None)

    # --------------------------------------------------------- actions

    def info(self) -> Dict[str, Any]:
        return next((c for c in self.chats if self.active and c["id"] == self.active.id), {})

    def show(self, chat: Optional[Conversation]) -> None:
        """Switch to a chat and read it from its beginning; None is an empty new chat."""
        self._reader += 1
        self.active = chat
        self.stream, self.tool, self.question, self.state = "", None, None, "idle"
        self._inbox.clear()
        self._inbox.append((self._reader, {"type": "clear"}))
        if chat is not None:
            if chat.id not in self.opened:
                self.opened.append(chat.id)
            threading.Thread(target=self._read, args=(chat, self._reader), daemon=True).start()

    def send(self, text: str) -> None:
        chat = self.active
        if chat is not None:
            if self.state in _BUSY:
                self.say("This message waits until the agent is ready.")
            self.later(lambda: chat.send(text) and None)
            return
        provider, model, _ = self.choice.resolve_effective_model()
        mode, before = self.choice.mode, self._reader

        def create() -> None:
            client = CMDAIClient(self.client.workdir, provider, model, self.client.base_url, self.client.token)
            made = client.create(text, mode=mode)
            self.refresh()
            if self._reader == before:
                self._inbox.append((before, {"type": "open", "chat": made}))
            else:
                self.opened.append(made.id)

        self.say("Starting…")
        self.later(create)

    def stop(self) -> None:
        chat = self.active
        if chat is not None:
            self.say("Stopping…")
            self.later(lambda: chat.stop() and None)

    def reply(self, answer: str) -> None:
        chat, asked = self.active, self.question
        self.question = None
        if chat is not None and asked is not None:
            self.later(lambda: chat._call("/answer", "POST", {"question": asked["id"], "answer": answer}) and None)

    def set_mode(self, mode: str) -> None:
        self.choice.mode = mode
        chat = self.active
        if chat is not None:
            for info in self.chats:
                if info["id"] == chat.id:
                    info["mode"] = mode
            self.later(lambda: chat.change(mode=mode) and None)

    def tabs(self) -> List[Dict[str, Any]]:
        """Chats opened here, then those that work or wait elsewhere."""
        known = {c["id"]: c for c in self.chats}
        mine = [known[i] for i in self.opened if i in known]
        return mine + [c for c in self.chats if c["id"] not in self.opened and c["status"] in _BUSY]

    def switch(self, step: int) -> None:
        ids: List[Optional[str]] = [c["id"] for c in self.tabs()]
        if self.active is None:
            ids.append(None)
        here = ids.index(self.active.id if self.active else None) if (self.active.id if self.active else None) in ids else 0
        if len(ids) > 1:
            target = ids[(here + step) % len(ids)]
            self.show(Conversation(self.client, target) if target else None)

    # --------------------------------------------------------- display

    def drain(self) -> List[Any]:
        """Take the new events; returns what goes above the input, for good."""
        out: List[Any] = []
        while self._inbox:
            number, event = self._inbox.popleft()
            if number != self._reader:
                continue
            kind = event["type"]
            if kind == "open":
                self.notice = ("", 0.0)
                self.show(event["chat"])
            elif kind == "clear":
                out = [None]
            elif kind == "_print":
                out.append(event["item"])
            elif kind == "user":
                self.state, self.stream = "working", ""
                said = Text.from_markup(f"[bold #58a6ff]›[/] [bold white]{escape(event['text'])}[/]")
                out.append(Padding(Padding(said, (1, 3), style="on #161b22"), (1, 2, 0, 2)))
            elif kind == "delta":
                self.stream += event["text"]
            elif kind == "message":
                self.stream = ""
                out.append(Padding(Text(event["text"]), (1, 0, 0, 2)))
            elif kind == "tool_start":
                self.stream = ""
                target = _format_tool_target_summary(event["tool"], _parse_tool_args_dict(event["args"]))
                self.tool = (event["tool"], target, time.time())
            elif kind == "tool":
                self.tool = None
                if event["tool"] != "ask":
                    out.append(_build_finished_tool_renderable(event["tool"], event["args"], event["result"], event["seconds"]))
            elif kind == "question":
                self.tool, self.state, self.selected = None, "waiting", 0
                self.question = event
            elif kind == "answer":
                self.question, self.state = None, "working"
                if event["kind"] == "question":
                    out.append(Text.from_markup(f"  [bold]?[/] {escape(event['text'])}\n    [dim]{escape(event['answer'] or 'no answer')}[/]"))
            elif kind == "notice":
                out.append(Text(f"  {event['text']}", style="#d29922"))
            elif kind == "result":
                self.stream, self.tool, self.question, self.state = "", None, None, event["status"]
                if event.get("error"):
                    out.append(Text.from_markup(f"\n  [bold #f85149]●  {escape(event['error'])}[/]"))
                out.append(Text.from_markup(f"\n  [dim]{event['status']} · {event.get('seconds', 0):.1f}s[/]"))
        return out

    def print(self, items: List[Any]) -> None:
        for item in items:
            if item is None:
                self.console.clear()
                self.header()
            else:
                self.console.print(item)

    def version(self) -> str:
        version = get_display_version() or "v1.0.0"
        return version if version.lower().startswith("v") else f"v{version}"

    def folder(self) -> str:
        return _format_short_dir(self.info().get("workdir") or self.client.workdir)

    def margin(self, cols: int) -> int:
        """A new chat sits in the middle, 80 wide like the main screen; an open one uses the window."""
        return max(2, (cols - min(80, cols - 4)) // 2) if self.active is None else 2

    def header(self) -> None:
        address = f"[#3fb950]●[/] [dim]{self.client.base_url} · /connect shows the token[/]"
        logo = get_hero_logo().strip("\n").splitlines()
        width = max((len(line) for line in get_plain_logo().splitlines()), default=0)
        self.console.print()
        if self.active is None and width and self.console.width >= width + 4:
            # Down towards the middle: the panel follows right below.
            for _ in range(max(0, (self.console.height - 20) // 3)):
                self.console.print()
            left = " " * ((self.console.width - width) // 2)
            for line in logo:
                self.console.print(Text(left) + Text.from_markup(line), overflow="crop", no_wrap=True)
            self.console.print()
            self.console.print(Align.center(Text.from_markup(f"[bold #58a6ff]SDK[/]  {address}")))
            return
        self.console.print("  [#58a6ff]⌬[/]  [bold white]CMDAI[/] [bold #8b949e]CODE[/] [bold #58a6ff]SDK[/]")
        self.console.print(f"     {address}")

    def connection(self) -> None:
        try:
            token = self.client._call("/api/v1/connection")["token"]
        except ServiceError:
            token = self.client.token
        lines = Text.from_markup(
            f"\n  [bold]Address[/]  {self.client.base_url}\n  [bold]Token[/]    {escape(token)}\n\n"
            "  [dim]from cmdai import CMDAIClient[/]\n"
            f"  [dim]client = CMDAIClient(r\"{escape(self.client.workdir)}\", base_url=\"{self.client.base_url}\", token=\"…\")[/]\n"
            "  [dim]print(client.run(\"What does this project do?\").response)[/]\n\n"
            "  [#d29922]Whoever has the token can use your models and run commands here.[/]")
        self._inbox.append((self._reader, {"type": "_print", "item": lines}))

    def render_live(self) -> List[Tuple[str, str]]:
        spin = ("⌬", "✻")[int(time.time() * 4) % 2]
        asked = self.question
        if asked and asked["kind"] == "approval":
            out = [("class:appr-bar", "  │  "), ("class:appr-title", asked["text"]), ("class:appr-sub", f"  {_cut(asked['detail'], 90)}"),
                   ("", "\n"), ("class:appr-bar", "  │  ")]
            for index, (label, style) in enumerate((("Allow (y)", "yes"), ("Always · auto (a)", "always"), ("Deny (n)", "no"))):
                out += [(f"class:appr-btn-{style}" if index == self.selected else "class:appr-btn-dim", f" {label} "), ("", "  ")]
            return [*out, ("class:meta-dim", " ←→ · Enter")]
        if asked:
            out = [("class:appr-bar", "  │  "), ("class:mode-plan", "Question  "), ("class:appr-title", asked["text"])]
            for number, option in enumerate(asked["options"], 1):
                out += [("", "\n"), ("class:appr-bar", "  │  "), ("class:appr-sub", f"{number}. {option}")]
            hint = "Type a number or your own answer · Enter" if asked["options"] else "Type your answer · Enter"
            return [*out, ("", "\n"), ("class:appr-bar", "  │  "), ("class:meta-dim", f"{hint} · Esc skips")]
        if self.tool:
            name, target, start = self.tool
            shown = "Command" if name.lower() in ("command", "bash", "shell") else name.capitalize()
            return [("class:prompt", f"  {'●○'[int(time.time() * 2) % 2]}  "), ("class:meta-model", shown),
                    ("class:meta-think", f"  {time.time() - start:.1f}s"), ("class:meta-dim", f" {_cut(target, 90)}")]
        text = _strip_xml_tool_calls_clean(self.stream).strip()
        if text:
            return [("class:meta-model", "\n".join(f"  {line}" for line in text.splitlines()[-5:]))]
        return [("class:prompt", f"  {spin}  "), ("class:meta-dim", "Thinking…")]

    def render_tabs(self, width: int) -> List[Tuple[str, str]]:
        tabs = self.tabs()
        here = next((i for i, c in enumerate(tabs) if self.active and c["id"] == self.active.id), 0)
        labels = [f"{_MARKS.get(c['status'], _MARKS['idle'])[0]} {_cut(c['title'], 22)}" for c in tabs]
        first = 0
        # Narrow window: drop tabs from the left until the current one fits.
        while first < here and sum(get_cwidth(label) + 4 for label in labels[first:here + 1]) > width - 20:
            first += 1
        out: List[Tuple[str, str]] = [("", "  ")]
        used = 14
        for index in range(first, len(tabs)):
            used += get_cwidth(labels[index]) + 4
            if used > width and index > here:
                out.append(("class:meta-dim", f"+{len(tabs) - index}  "))
                break
            if self.active and tabs[index]["id"] == self.active.id:
                out += [("class:tab", f" {labels[index]} "), ("", "  ")]
            else:
                _, style, _ = _MARKS.get(tabs[index]["status"], _MARKS["idle"])
                out += [(style, f" {labels[index][0]}"), ("class:meta-dim", f"{labels[index][1:]}   ")]
        return [*out, ("class:meta-dim", "+ ctrl+n")]

    def mode(self) -> str:
        return self.info().get("mode") or self.choice.mode

    def render_meta(self) -> List[Tuple[str, str]]:
        """Inside the panel: mode, model and provider of this chat."""
        info, mode = self.info(), self.mode()
        if info.get("model"):
            name = clean_model_name(info["model"])
        else:
            name = self.choice.resolve_effective_model()[2]
        return [("class:model", f"   {name}"), ("class:meta-dim", "  ·  "), (f"class:mode-{mode}", mode)]

    def render_hints(self, width: int) -> List[Tuple[str, str]]:
        """Below the panel: what happens now on the left, keys on the right."""
        info, side = self.info(), self.margin(width)
        inner = width - 2 * side
        left: List[Tuple[str, str]] = []
        if self.state in _BUSY or info.get("status") == "queued":
            left += [("class:prompt", f"{('⌬', '✻')[int(time.time() * 4) % 2]}  ")]
        if self.notice[1] > time.time():
            left += [("class:meta-think", _cut(self.notice[0], max(10, inner - 4)))]
        elif info.get("status") == "queued":
            left += [("class:meta-think", "queued · esc cancel")]
        elif self.state in _BUSY:
            left += [("class:key", "esc"), ("class:meta-dim", " interrupt")]
        right: List[Tuple[str, str]] = []
        for number, (key, what) in enumerate(_HINTS):
            right += [("", "   " if number else ""), ("class:key", key), ("class:meta-dim", f" {what}")]
        gap = inner - sum(get_cwidth(text) for _, text in left + right)
        return [("", " " * side), *left, *([("", " " * gap), *right] if gap > 0 else [])]

    def render_footer(self, width: int) -> List[Tuple[str, str]]:
        """The folder under the panel, the connection and version in the corner."""
        side = self.margin(width)
        folder = _cut(self.folder(), max(10, width - 2 * side))
        state = "SDK" if self.online else "offline"
        tail = f" {state}  {self.version()}  "
        return [("", " " * max(0, width - side - get_cwidth(folder))), ("class:meta-dim", folder),
                ("", "\n\n" + " " * max(0, width - len(tail) - 1)),
                ("class:mode-auto" if self.online else "class:bad", "●"), ("class:meta-dim", tail)]


def _matches(text: str, files: Callable[[], List[str]]) -> Tuple[str, int, List[Tuple[str, str]]]:
    if text.startswith("/"):
        return ("cmd", len(text), [(c, d) for c, d in COMMANDS if c.startswith(text.lower())]) if " " not in text else ("", 0, [])
    return _get_inline_matches(text, files()) if "@" in text else ("", 0, [])


def build_app(screen: Screen, history: Optional[InMemoryHistory] = None, pt_input: Any = None, pt_output: Any = None) -> Application:
    """The input with its tabs. It ends with a command that needs the whole window, or None."""
    buf = Buffer(history=history or InMemoryHistory(), multiline=False)
    state = {"sel": 0}
    files: Dict[str, Any] = {"at": 0.0, "items": []}

    def workspace_files() -> List[str]:
        if time.time() - files["at"] > 5:
            files.update(at=time.time(), items=_list_workspace_files(screen.client.workdir))
        return files["items"]

    def matches() -> Tuple[str, int, List[Tuple[str, str]]]:
        text = buf.document.text_before_cursor
        # An answer to the agent may hold "@", but a command stays a command.
        return ("", 0, []) if screen.question and not text.startswith("/") else _matches(text, workspace_files)

    def reset(_buffer: Any) -> None:
        state["sel"] = 0

    buf.on_text_changed += reset
    keys = KeyBindings()
    approving = Condition(lambda: bool(screen.question and screen.question["kind"] == "approval" and not buf.text))

    def approve(index: int) -> None:
        screen.reply(APPROVAL[index])
        if index == 1:
            screen.choice.mode = "auto"

    for key, index in (("y", 0), ("a", 1), ("n", 2)):
        keys.add(key, filter=approving)(lambda _event, index=index: approve(index))

    @keys.add("left", filter=approving)
    def _left(_event: Any) -> None:
        screen.selected = (screen.selected - 1) % 3

    @keys.add("right", filter=approving)
    def _right(_event: Any) -> None:
        screen.selected = (screen.selected + 1) % 3

    @keys.add("c-n")
    def _new(_event: Any) -> None:
        screen.show(None)

    @keys.add("c-left")
    def _previous(_event: Any) -> None:
        screen.switch(-1)

    @keys.add("c-right")
    def _next(_event: Any) -> None:
        screen.switch(1)

    @keys.add("s-tab")
    def _mode(_event: Any) -> None:
        current = screen.info().get("mode") or screen.choice.mode
        screen.set_mode(MODES[(MODES.index(current) + 1) % len(MODES)])

    @keys.add("up")
    def _up(_event: Any) -> None:
        items = matches()[2]
        if items:
            state["sel"] = (state["sel"] - 1) % len(items)
        else:
            buf.history_backward()

    @keys.add("down")
    def _down(_event: Any) -> None:
        items = matches()[2]
        if items:
            state["sel"] = (state["sel"] + 1) % len(items)
        else:
            buf.history_forward()

    @keys.add("tab")
    def _complete(_event: Any) -> None:
        _, length, items = matches()
        if items:
            chosen = items[state["sel"] % len(items)][0]
            buf.delete_before_cursor(length)
            buf.insert_text(f"{chosen} ")

    @keys.add("enter")
    def _enter(event: Any) -> None:
        asked = None if buf.text.startswith("/") else screen.question
        if asked and asked["kind"] == "approval":
            approve(screen.selected)
            return
        if asked:
            text = buf.text.strip()
            if text:
                buf.reset()
                options = asked["options"]
                screen.reply(options[int(text) - 1] if text.isdecimal() and 0 < int(text) <= len(options) else text)
            return
        kind, length, items = matches()
        text = buf.text.strip()
        if items:
            chosen = items[state["sel"] % len(items)][0]
            if kind == "file":
                buf.delete_before_cursor(length)
                buf.insert_text(f"{chosen} ")
                return
            text = chosen
        if not text:
            return
        buf.append_to_history()
        buf.reset()
        if not text.startswith("/"):
            screen.send(text)
            return
        name, _, rest = text.partition(" ")
        if name == "/new":
            screen.show(None)
        elif name == "/stop":
            screen.stop()
        elif name == "/connect":
            screen.later(screen.connection)
        elif name == "/sandbox":
            screen.later(lambda: screen.say(_sandbox_text(screen.client.health().get("sandbox") or ""), 12))
        elif name == "/folders" and rest.strip():
            path = os.path.abspath(os.path.join(screen.client.workdir, os.path.expanduser(rest.strip().strip('"'))))
            screen.later(lambda: (screen.client._call("/api/v1/settings", "PATCH", {"add_folder": path}), screen.say(f"Added {path}")) and None)
        elif name in _PICKERS:
            event.app.exit(result=name)
        else:
            screen.say(f"Unknown command {name}")

    @keys.add("escape", eager=False)
    def _escape(_event: Any) -> None:
        asked = screen.question
        if asked:
            screen.reply(APPROVAL[2] if asked["kind"] == "approval" else "")
        elif screen.state in _BUSY or screen.info().get("status") == "queued":
            screen.stop()
        else:
            buf.reset()

    @keys.add("c-c")
    def _interrupt(event: Any) -> None:
        if buf.text:
            buf.reset()
        else:
            event.app.exit(result="/exit")

    @keys.add("c-d")
    def _leave(event: Any) -> None:
        if not buf.text:
            event.app.exit(result="/exit")

    def dropdown() -> List[Tuple[str, str]]:
        items = matches()[2]
        chosen = state["sel"] % len(items) if items else 0
        start = max(0, chosen - 5)
        out: List[Tuple[str, str]] = []
        for index, (label, about) in enumerate(items[start:start + 6], start):
            on = "-sel" if index == chosen else ""
            out += [("", "\n" if out else ""), (f"class:dd{on}-cmd", f"    {label:<12}"), (f"class:dd{on}-desc", f" {about:<54}")]
        return out

    live = Condition(lambda: screen.question is not None or screen.state in _BUSY)

    def side() -> Dimension:
        return Dimension.exact(screen.margin(app.output.get_size().columns))

    line = Window(height=1, char=" ")
    app: Application = Application(
        layout=Layout(HSplit([
            ConditionalContainer(HSplit([
                line,
                Window(FormattedTextControl(screen.render_live), height=Dimension(min=1, max=8), wrap_lines=True, dont_extend_height=True),
            ]), filter=live),
            line,
            ConditionalContainer(HSplit([
                Window(FormattedTextControl(lambda: screen.render_tabs(app.output.get_size().columns)), height=1, dont_extend_height=True),
                line,
            ]), filter=Condition(lambda: bool(screen.tabs()))),
            VSplit([
                Window(width=side, char=" "),
                HSplit([
                    Window(height=1, char=" "),
                    Window(
                        BufferControl(buf, input_processors=[
                            BeforeInput([("", "   ")]),
                            ConditionalProcessor(
                                AfterInput([("class:placeholder", "Type a message, / for commands, @ for files…")]),
                                Condition(lambda: not buf.text)),
                        ]),
                        height=Dimension(min=1, max=6), wrap_lines=True, dont_extend_height=True),
                    Window(height=1, char=" "),
                    Window(FormattedTextControl(screen.render_meta), height=1),
                    Window(height=1, char=" "),
                ], style="class:box"),
                Window(width=side, char=" "),
            ], height=Dimension(min=5, max=10)),
            ConditionalContainer(Window(FormattedTextControl(dropdown), height=Dimension(min=1, max=6), dont_extend_height=True),
                                 filter=Condition(lambda: bool(matches()[2]))),
            Window(FormattedTextControl(lambda: screen.render_hints(app.output.get_size().columns)),
                   height=1, dont_extend_height=True),
            Window(FormattedTextControl(lambda: screen.render_footer(app.output.get_size().columns)),
                   height=3, dont_extend_height=True),
        ])),
        key_bindings=keys, style=_STYLE, full_screen=False, erase_when_done=True, input=pt_input, output=pt_output,
    )
    app.ttimeoutlen = 0.05
    app.timeoutlen = 0.1

    async def tick() -> None:
        while app.is_running:
            items = screen.drain()
            if items:
                await run_in_terminal(lambda: screen.print(items))
            app.invalidate()
            await asyncio.sleep(0.08)

    app.pre_run_callables.append(lambda: app.create_background_task(tick()) and None)
    return app


def _sandbox_text(backend: str) -> str:
    if backend:
        return f"Sandbox on ({backend}): commands see only the project. MCP servers still run outside."
    return "Sandbox off. Turn it on: cmdai code --sdk --stop, then cmdai code --sdk --sandbox"


def _pick(
    title: str,
    rows: Callable[[], List[Tuple[Any, List[Tuple[str, str]]]]],
    hint: str,
    actions: Optional[Dict[str, Callable[[Any], None]]] = None,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Any:
    """A list in the style of Tiny. Enter returns the value of a row; `actions` keep the list open."""
    state = {"sel": 0}
    keys = KeyBindings()

    def current() -> Any:
        items = rows()
        return items[min(state["sel"], len(items) - 1)][0] if items else None

    def move(step: int) -> None:
        state["sel"] = (min(state["sel"], max(0, len(rows()) - 1)) + step) % max(1, len(rows()))

    keys.add("up")(lambda _event: move(-1))
    keys.add("down")(lambda _event: move(1))
    keys.add("escape")(lambda event: event.app.exit(result=None))
    keys.add("c-c")(lambda event: event.app.exit(result=None))
    if "enter" not in (actions or {}):
        keys.add("enter")(lambda event: event.app.exit(result=current()))
    for key, action in (actions or {}).items():
        keys.add(key)(lambda _event, action=action: action(current()) if current() is not None else None)

    def draw() -> List[Tuple[str, str]]:
        items, out = rows(), []
        chosen = min(state["sel"], max(0, len(items) - 1))
        start = max(0, chosen - 9)
        for index, (_, parts) in enumerate(items[start:start + 10], start):
            out += [("", "\n" if out else "")]
            out += [("class:dd-sel-cmd", text) for _, text in parts] if index == chosen else parts
        return out or [("class:meta-dim", "    Nothing here yet")]

    return Application(
        layout=Layout(HSplit([
            Window(FormattedTextControl([("class:meta-model", f"\n  {title}\n")]), height=3),
            Window(FormattedTextControl(draw), height=Dimension(min=1, max=10), dont_extend_height=True),
            Window(FormattedTextControl([("class:meta-dim", f"\n  {hint}")]), height=2, dont_extend_height=True),
        ])),
        key_bindings=keys, style=_STYLE, full_screen=False, erase_when_done=True, refresh_interval=0.5,
        input=pt_input, output=pt_output,
    ).run()


def _session_rows(screen: Screen) -> List[Tuple[Any, List[Tuple[str, str]]]]:
    rows = []
    for chat in screen.chats:
        mark, style, word = _MARKS.get(chat["status"], _MARKS["idle"])
        rows.append((chat["id"], [
            (style, f"    {mark}  "), ("class:dd-cmd", _pad(chat["title"], 34)),
            ("class:meta-dim", f"  {_pad(_format_short_dir(chat['workdir']), 20)}  "), (style, _pad(word, 10)),
            ("class:meta-dim", f"{_clock(chat['seconds']):>8}  ")]))
    return rows


def _pick_session(screen: Screen) -> None:
    def stop(cid: str) -> None:
        screen.later(lambda: Conversation(screen.client, cid).stop() and None)

    def new(_cid: str) -> None:
        from prompt_toolkit.application import get_app
        get_app().exit(result="")

    chosen = _pick("Chats", lambda: _session_rows(screen), "↑↓ choose  ·  enter open  ·  s stop  ·  n new  ·  esc back", {"s": stop, "n": new})
    if chosen is not None:
        screen.show(Conversation(screen.client, chosen) if chosen else None)


def _pick_tools(screen: Screen) -> None:
    view = screen.client._call("/api/v1/settings")

    def rows() -> List[Tuple[Any, List[Tuple[str, str]]]]:
        entries = [("browser", "Browser", view["browser"]), ("subagents", "Subagents", view["subagents"])]
        entries += [(f"mcp:{name}", f"MCP: {name}", on) for name, on in view["mcp"].items()]
        return [(key, [("class:mode-auto" if on else "class:meta-dim", f"    [{'x' if on else ' '}]  "), ("class:dd-cmd", _pad(label, 40))])
                for key, label, on in entries]

    def toggle(key: str) -> None:
        name = key[4:]
        change = {"mcp": {name: not view["mcp"][name]}} if key.startswith("mcp:") else {key: not view[key]}

        def save() -> None:
            view.update(screen.client._call("/api/v1/settings", "PATCH", change))

        screen.later(save)

    _pick("What agents may use", rows, "↑↓ choose  ·  space on/off  ·  esc back  ·  add servers with cmdai code --mcp add", {" ": toggle, "enter": toggle})


def _pick_folders(screen: Screen) -> None:
    view = screen.client._call("/api/v1/settings")

    def remove(path: str) -> None:
        def save() -> None:
            view.update(screen.client._call("/api/v1/settings", "PATCH", {"remove_folder": path}))

        screen.later(save)

    _pick("Folders agents may work in", lambda: [(f, [("class:dd-cmd", f"    {f}  ")]) for f in view["folders"]],
          "↑↓ choose  ·  d remove from the list  ·  esc back  ·  /folders <path> adds one", {"d": remove})


def run_screen(client: CMDAIClient, owner: bool = True) -> int:
    screen = Screen(client)
    history = InMemoryHistory()
    screen.refresh()
    screen.header()
    try:
        while True:
            command = build_app(screen, history).run()
            try:
                if command in (None, "/exit"):
                    break
                if command == "/shutdown":
                    if not owner:
                        screen.say("Only the owner of this server can do that.")
                        continue
                    client._call("/api/v1/shutdown", "POST", {})
                    screen.console.print("  [dim]CMDAI CODE SDK stopped.[/]\n")
                    return 0
                if command == "/sessions":
                    _pick_session(screen)
                elif command == "/mcp":
                    _pick_tools(screen)
                elif command == "/folders":
                    _pick_folders(screen)
                elif command == "/mode":
                    mode = pick_mode_inline(screen.choice)
                    if mode:
                        screen.set_mode(mode)
                elif command == "/models":
                    picked = pick_model_inline(screen.choice)
                    if picked:
                        screen.choice.apply_selected_model(picked["provider_id"], picked["model_id"])
                        if screen.active is not None:
                            provider, model, _ = screen.choice.resolve_effective_model()
                            chat = screen.active
                            screen.later(lambda: chat.change(provider=provider, model=model) and None)
            except ServiceError as exc:
                screen.say(str(exc))
        screen.refresh()
        running = sum(c["status"] in _BUSY for c in screen.chats)
        if running and screen.online:
            word = "chat goes" if running == 1 else "chats go"
            screen.console.print(f"  [#3fb950]●[/] {running} {word} on in the background.")
            if owner:
                screen.console.print("    [dim]Come back: cmdai code --sdk   ·   Stop everything: cmdai code --sdk --stop[/]")
        screen.console.print()
        return 0
    finally:
        screen.close()
