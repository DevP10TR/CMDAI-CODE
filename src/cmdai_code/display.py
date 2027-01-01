"""A ready look for a terminal: the start line, tools and the space between them.

There is no input here. A program asks its own way and passes the events on:

    display.start("CMDAI CODE SDK")
    result = display.show(code.sessions.stream(session.id, text))

To change how tools look, give your own function. It gets the tool and returns the
text to print:

    def my_line(name, target, ok, error):
        return f"-> {name} {target}"

    display.show(events, tool_line=my_line)
"""

from __future__ import annotations

import ast
import os
import sys
from typing import IO, Callable, Iterable, Optional

from cmdai.sdk import SDKEvent, TextDelta, ToolEnd, ToolStart, TurnComplete

NAMES = {"read": "Read", "ls": "List", "glob": "Find", "search": "Search", "code_search": "Search",
         "command": "Command", "write": "Write", "edit": "Edit", "multi_edit": "Edit",
         "git_status": "Git status", "git_diff": "Git diff"}
_RED, _GRAY, _BOLD, _OFF = "\033[91m", "\033[90m", "\033[1m", "\033[0m"


def _output(out: Optional[IO[str]]) -> IO[str]:
    os.system("") if os.name == "nt" else None  # turns colours on in the Windows console
    out = out or sys.stdout
    try:
        "●└".encode(getattr(out, "encoding", None) or "utf-8")
    except (UnicodeEncodeError, LookupError):
        # Output sent to a file or a pipe in an older Windows code page.
        if hasattr(out, "reconfigure"):
            out.reconfigure(encoding="utf-8", errors="replace")
    return out


def _target(args: str) -> str:
    """The file, pattern or command a tool works on."""
    try:
        values = ast.literal_eval(args)
        for key in ("path", "file_path", "pattern", "query", "cmd", "command"):
            if values.get(key):
                return " ".join(str(values[key]).split())[:90]
    except (ValueError, SyntaxError, AttributeError):
        pass
    return ""


def start(title: str, note: str = "", out: Optional[IO[str]] = None) -> None:
    """The line a program begins with, and one empty line."""
    out = _output(out)
    out.write(f"{_BOLD}{title}{_OFF}  {_GRAY}{note}{_OFF}\n\n")
    out.flush()


def tool_line(name: str, target: str, ok: bool, error: str) -> str:
    """The usual look of a tool: one grey line, and the error under it."""
    line = f"{_GRAY}● {name}({target}){_OFF}"
    if not ok:
        line += f"\n{_GRAY}  └{_OFF} {_RED}{error[:120]}{_OFF}"
    return line


def show(
    events: Iterable[SDKEvent],
    out: Optional[IO[str]] = None,
    tool_line: Callable[[str, str, bool, str], str] = tool_line,
) -> Optional[TurnComplete]:
    """Print text and tools as they come, one empty line apart. Returns the result."""
    out = _output(out)
    last, space = "", ""  # `space` is written only when something follows it
    running: list = []
    result = None

    def block(kind: str, text: str) -> None:
        nonlocal last, space
        if kind != "text" or last != "text":
            text = text.lstrip("\n")
            space = "\n\n" if last else ""
        body = text.rstrip()
        if body:
            out.write(space + body)
            out.flush()
            space, last = text[len(body):], kind
        else:
            space += text

    for event in events:
        if isinstance(event, TextDelta):
            block("text", event.delta)
        elif isinstance(event, ToolStart):
            running.append(event)
        elif isinstance(event, ToolEnd):
            # The name and the error stay together, also when several tools run at once.
            begun = next((s for s in running if s.tool == event.tool), None)
            if begun:
                running.remove(begun)
            block("tool", tool_line(NAMES.get(event.tool, event.tool), _target(begun.args if begun else ""),
                                    event.ok, event.error))
        elif isinstance(event, TurnComplete):
            result = event
            if not event.ok:
                block("error", f"{_RED}{event.error or 'The agent did not finish.'}{_OFF}")
    out.write("\n\n" if last else "")
    out.flush()
    return result
