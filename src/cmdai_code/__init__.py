"""CMDAI Code as a library: the agent runs inside your program, with no server and no port.

    from cmdai_code import CMDAICode

    with CMDAICode.create() as code:
        session = code.sessions.create(directory=".")
        print(code.sessions.prompt(session.id, "What does this project do?").response)

By default the agent only reads. Give `mode="auto"` to let it write files and run
commands, or `on_approval(tool, target) -> bool` to decide about each change.
"""

from __future__ import annotations

import os
import tempfile
import time
from typing import Any, Callable, Dict, Iterator, List, Optional

from cmdai.core import children
from cmdai.sdk import SDKEvent, TextDelta, ToolEnd, ToolStart, TurnComplete, sdk_events
from cmdai.service.conversations import APPROVAL, Conversation, ConversationManager, ServiceError
from cmdai.service.server import _mcp_names

__all__ = ["CMDAICode", "ServiceError", "TextDelta", "ToolEnd", "ToolStart", "TurnComplete"]

MODES = ("read", "code", "auto")


class Sessions:
    """Chats of this program. Each one remembers what was said before."""

    def __init__(self, code: "CMDAICode") -> None:
        self._code = code

    def create(self, directory: str = ".", title: str = "") -> Conversation:
        code = self._code
        folder = os.path.realpath(directory)
        if folder not in code._folders:
            code._folders.append(folder)
        mode = "plan" if code.mode == "read" else code.mode
        return code._manager.create(folder, code.provider, code.model, mode, title)

    def stream(self, session_id: str, text: str) -> Iterator[SDKEvent]:
        """Events while the agent works: text, tools and at the end a `TurnComplete`."""
        manager = self._code._manager
        after = manager.get(session_id).seq
        run = manager.send(session_id, text)

        def live() -> Iterator[Dict[str, Any]]:
            seen = after
            while True:
                for event in manager.events(session_id, seen):
                    seen = event["seq"]
                    yield event
                    if event["type"] == "result" and event["run"] >= run:
                        return
                time.sleep(0.02)

        finished = False
        try:
            for event in sdk_events(live(), run, session_id, lambda q: self._code._answer(session_id, q)):
                finished = isinstance(event, TurnComplete)
                yield event
        finally:
            if not finished:  # the program left the loop, so the agent stops too
                manager.stop(session_id)

    def prompt(self, session_id: str, text: str) -> TurnComplete:
        """Send a message and wait for the whole answer."""
        for event in self.stream(session_id, text):
            if isinstance(event, TurnComplete):
                return event
        raise ServiceError("The agent ended without a result.", 500)

    def list(self) -> List[Dict[str, Any]]:
        return self._code._manager.list()


class CMDAICode:
    def __init__(
        self,
        provider: str = "",
        model: str = "",
        mode: str = "read",
        on_approval: Optional[Callable[[str, str], bool]] = None,
        on_question: Optional[Callable[[str, List[str]], str]] = None,
        completion_fn: Optional[Callable[..., Any]] = None,
    ) -> None:
        if on_approval and mode == "read":
            mode = "code"
        if mode not in MODES:
            raise ValueError(f"mode must be one of: {', '.join(MODES)}")
        self.provider, self.model, self.mode = provider, model, mode
        self.on_approval, self.on_question = on_approval, on_question
        self._folders: List[str] = []
        self._temp = tempfile.TemporaryDirectory(prefix="cmdai-code-", ignore_cleanup_errors=True)
        self._manager = ConversationManager(self._temp.name, self._settings, completion_fn, max_running=4)
        self.sessions = Sessions(self)

    @classmethod
    def create(cls, **options: Any) -> "CMDAICode":
        """Start the agent inside this program."""
        return cls(**options)

    def _settings(self) -> Dict[str, Any]:
        read_only = self.mode == "read"
        return {"folders": self._folders, "mcp": [] if read_only else _mcp_names(), "browser": not read_only,
                "subagents": not read_only, "read_only": read_only}

    def _answer(self, session_id: str, question: Dict[str, Any]) -> None:
        answer = ""
        try:
            if question.get("kind") == "approval":
                tool = str(question["text"])[len("Allow "):].rstrip("?")
                allowed = bool(self.on_approval and self.on_approval(tool, str(question.get("detail") or "")))
                answer = APPROVAL[0] if allowed else APPROVAL[2]
            elif self.on_question:
                answer = str(self.on_question(str(question["text"]), list(question.get("options") or [])))
        finally:
            # Also when your function fails: the agent must not wait forever.
            self._manager.answer(session_id, question["id"], answer or (APPROVAL[2] if question.get("kind") == "approval" else ""))

    def close(self) -> None:
        self._manager.close()
        children.kill_all()
        self._temp.cleanup()

    def __enter__(self) -> "CMDAICode":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()
