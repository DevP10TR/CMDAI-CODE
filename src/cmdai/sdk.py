"""Public Python SDK for CMDAI CODE.

Without an address a prompt runs inside your own program. With one, or with
`CMDAIClient.connect()`, it runs on the server of `cmdai code --sdk`, where
conversations go on when your program ends.
"""

from __future__ import annotations

import http.client
import json
import os
import queue
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Union

from .core.headless import run_headless
from .service.conversations import ServiceError
from .service.server import call, ensure_server


@dataclass
class TextDelta:
    delta: str


@dataclass
class ToolStart:
    tool: str
    args: str = ""


@dataclass
class ToolEnd:
    tool: str
    ok: bool = True
    error: str = ""
    seconds: float = 0.0


@dataclass
class TurnComplete:
    ok: bool
    session_id: str
    response: str
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    cost_usd: float = 0.0
    structured_output: Any = None
    error: Optional[str] = None


SDKEvent = Union[TextDelta, ToolStart, ToolEnd, TurnComplete]


def _turn(data: Dict[str, Any], session_id: str = "") -> TurnComplete:
    return TurnComplete(
        ok=bool(data.get("ok", True)),
        session_id=session_id or str(data.get("session_id") or ""),
        response=str(data.get("response") or ""),
        tool_calls=list(data.get("tool_calls") or []),
        cost_usd=float(data.get("cost_usd") or 0.0),
        structured_output=data.get("structured_output"),
        error=data.get("error"),
    )


def _dict_to_event(ev: Dict[str, Any]) -> Optional[SDKEvent]:
    etype = ev.get("type")
    if etype == "text":
        return TextDelta(delta=str(ev.get("delta") or ""))
    if etype == "tool_start":
        return ToolStart(tool=str(ev.get("tool") or ""), args=str(ev.get("args") or ""))
    if etype == "tool_end":
        return ToolEnd(tool=str(ev.get("tool") or ""), ok=bool(ev.get("ok", True)), error=str(ev.get("error") or ""))
    if etype == "result":
        return _turn(ev)
    return None


def sdk_events(events: Iterable[Dict[str, Any]], run: int, session_id: str,
               answer: Callable[[Dict[str, Any]], Any]) -> Iterator[SDKEvent]:
    """The events of one run as SDK events; the last one is a `TurnComplete`."""
    shown = ""
    started: List[str] = []
    for event in events:
        if event["run"] < run:
            continue
        kind = event["type"]
        if kind == "delta":
            shown += event["text"]
            yield TextDelta(event["text"])
        elif kind == "message":
            # Pieces can be gone already; the whole message comes then.
            text = event["text"]
            if not shown or text.startswith(shown):
                if text[len(shown):]:
                    yield TextDelta(text[len(shown):])
            shown = ""
        elif kind == "tool_start":
            started.append(event["tool"])
            yield ToolStart(event["tool"], str(event.get("args") or ""))
        elif kind == "tool":
            result = event["result"] if isinstance(event["result"], dict) else {}
            # A quick tool can end before its start was read.
            if event["tool"] in started:
                started.remove(event["tool"])
            else:
                yield ToolStart(event["tool"], str(event.get("args") or ""))
            yield ToolEnd(event["tool"], bool(result.get("success", result.get("ok", True))),
                          str(result.get("error") or ""), float(event.get("seconds") or 0.0))
        elif kind == "question":
            answer(event)
        elif kind == "result":
            yield _turn(event, session_id)


class Conversation:
    """One conversation on the server. It goes on when this program ends."""

    def __init__(self, client: "CMDAIClient", conversation_id: str) -> None:
        self.client = client
        self.id = conversation_id

    def _call(self, path: str = "", method: str = "GET", data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.client._call(f"/api/v1/conversations/{self.id}{path}", method, data)

    def info(self) -> Dict[str, Any]:
        """Title, folder, model, mode, status and the open question, if any."""
        return self._call()

    def send(self, prompt: str, **options: Any) -> int:
        """Add a message. Returns the number of its run; a busy conversation answers it next."""
        return int(self._call("/messages", "POST", {**options, "prompt": prompt})["run"])

    def stop(self) -> bool:
        return bool(self._call("/stop", "POST", {})["ok"])

    def answer(self, answer: str) -> None:
        """Answer the question the agent is waiting with."""
        question = self.info().get("question")
        if not question:
            raise ServiceError("This conversation does not wait for an answer.", 409)
        self._call("/answer", "POST", {"question": question["id"], "answer": answer})

    def change(self, **changes: str) -> Dict[str, Any]:
        """Set `mode`, `provider`, `model` or `title`."""
        return self._call("", "PATCH", dict(changes))

    def delete(self) -> None:
        self._call("", "DELETE")

    def events(self, after: int = 0, until_run: int = 0) -> Iterator[Dict[str, Any]]:
        """Everything that happens after event number `after`, live.

        A lost connection is opened again where it broke. With `until_run` the
        events end with the result of that run, otherwise they go on.
        """
        failures = 0
        while True:
            request = urllib.request.Request(
                f"{self.client.base_url}/api/v1/conversations/{self.id}/events?after={after}&until_run={until_run}",
                headers=self.client._headers())
            try:
                # The server sends a sign of life every ten seconds.
                with urllib.request.urlopen(request, timeout=40) as reply:
                    for raw in reply:
                        failures = 0
                        if raw.startswith(b"data:"):
                            event = json.loads(raw[5:])
                            after = event["seq"]
                            yield event
                            if until_run and event["type"] == "result" and event["run"] >= until_run:
                                return
            except urllib.error.HTTPError as exc:
                raise ServiceError(f"The server refused the events (HTTP {exc.code}).", exc.code) from None
            except (OSError, ValueError, http.client.HTTPException):
                pass
            failures += 1
            if failures > 8:
                raise ServiceError("The connection to the server is lost.", 0)
            time.sleep(min(0.2 * 2 ** failures, 5.0))

    def wait(self, run: int = 0) -> TurnComplete:
        """Wait for the result of a run, by default the last one."""
        state = self.info()
        number = run or int(state["run"]) + int(state["waiting_messages"])
        for event in self.events(until_run=max(1, number)):
            if event["type"] == "result" and event["run"] >= number:
                return _turn(event, self.id)
        raise ServiceError("The connection to the server is lost.", 0)


class CMDAIClient:
    """Programmatic client for CMDAI CODE (local or attached to `cmdai code --serve`)."""

    def __init__(
        self,
        workdir: str = ".",
        provider: str = "",
        model: str = "",
        base_url: str = "",
        token: str = "",
    ) -> None:
        self.workdir = workdir
        self.provider = provider
        self.model = model
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token = token or os.environ.get("CMDAI_SERVER_TOKEN", "")

    @classmethod
    def connect(cls, workdir: str = ".", provider: str = "", model: str = "") -> "CMDAIClient":
        """A client of the server on this computer. Starts it when it is not running."""
        folder = os.path.abspath(workdir)
        state = ensure_server(folder)
        return cls(folder, provider, model, state["url"], state["token"])

    def _call(self, path: str, method: str = "GET", data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not self.base_url:
            raise ServiceError("This needs a server. Use CMDAIClient.connect() or give base_url.", 0)
        return call(self.base_url, self.token, path, method, data)

    def conversations(self) -> List[Dict[str, Any]]:
        """All conversations on the server, the last used first."""
        return self._call("/api/v1/conversations")["conversations"]

    def conversation(self, conversation_id: str) -> Conversation:
        found = Conversation(self, conversation_id)
        found.info()
        return found

    def create(self, prompt: str = "", *, workdir: str = "", mode: str = "auto", title: str = "", **options: Any) -> Conversation:
        """Start a conversation in the background and return at once."""
        folder = workdir or self.workdir
        data = {**options, "workdir": "" if folder == "." else folder, "provider": self.provider, "model": self.model,
                "mode": mode, "title": title, "prompt": prompt}
        return Conversation(self, self._call("/api/v1/conversations", "POST", data)["id"])

    def _remote(self, prompt: str, session_id: str, continue_session: bool, options: Dict[str, Any]) -> Iterator[Any]:
        """Events of one prompt on the server; the last one is a `TurnComplete`."""
        options = {k: v for k, v in options.items() if v}
        if not session_id and continue_session:
            here = os.path.normcase(os.path.realpath(self.workdir)) if self.workdir != "." else ""
            session_id = next((c["id"] for c in self.conversations()
                               if not here or os.path.normcase(c["workdir"]) == here), "")
        after = 0
        if session_id:
            chat = self.conversation(session_id)
            after = int(chat.info()["last_event"])
            run = chat.send(prompt, **options)
        else:
            chat = self.create(prompt, **options)
            run = 1
        # Nobody watches a single prompt, so the agent has to decide on its own.
        yield from sdk_events(chat.events(after, run), run, chat.id,
                              lambda question: chat._call("/answer", "POST", {"question": question["id"], "answer": ""}))

    def _headers(self) -> Dict[str, str]:
        hdrs = {"Content-Type": "application/json"}
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        return hdrs

    def health(self) -> Dict[str, Any]:
        if not self.base_url:
            return {"ok": True, "mode": "local", "workdir": self.workdir}
        return self._call("/api/v1/health")

    def run(
        self,
        prompt: str,
        *,
        session_id: str = "",
        continue_session: bool = False,
        files: Optional[List[str]] = None,
        allowed_tools: Optional[List[str]] = None,
        disallowed_tools: Optional[List[str]] = None,
        max_turns: int = 0,
        max_budget_usd: float = 0.0,
        json_schema: Optional[Dict[str, Any]] = None,
        completion_fn: Optional[Any] = None,
    ) -> TurnComplete:
        if self.base_url:
            done = None
            for event in self._remote(prompt, session_id, continue_session, {
                "files": files, "allowed_tools": allowed_tools, "disallowed_tools": disallowed_tools,
                "max_turns": max_turns, "max_budget_usd": max_budget_usd, "json_schema": json_schema,
            }):
                done = event
            if not isinstance(done, TurnComplete):
                raise ServiceError("The connection to the server is lost.", 0)
            return done

        res = run_headless(
            prompt=prompt,
            workdir=self.workdir,
            provider=self.provider,
            model=self.model,
            continue_session=continue_session,
            session_id=session_id,
            files=files,
            max_turns=max_turns,
            allowed_tools=allowed_tools,
            disallowed_tools=disallowed_tools,
            max_budget_usd=max_budget_usd,
            json_schema=json_schema,
            completion_fn=completion_fn,
        )
        return _turn(res)

    def stream(
        self,
        prompt: str,
        *,
        session_id: str = "",
        continue_session: bool = False,
        files: Optional[List[str]] = None,
        allowed_tools: Optional[List[str]] = None,
        disallowed_tools: Optional[List[str]] = None,
        max_turns: int = 0,
        max_budget_usd: float = 0.0,
        json_schema: Optional[Dict[str, Any]] = None,
        completion_fn: Optional[Any] = None,
    ) -> Iterator[SDKEvent]:
        if self.base_url:
            yield from self._remote(prompt, session_id, continue_session, {
                "files": files, "allowed_tools": allowed_tools, "disallowed_tools": disallowed_tools,
                "max_turns": max_turns, "max_budget_usd": max_budget_usd, "json_schema": json_schema,
            })
            return

        q: queue.Queue[Optional[SDKEvent]] = queue.Queue()

        def _on_ev(ev: Dict[str, Any]) -> None:
            mapped = _dict_to_event(ev)
            if mapped is not None:
                q.put(mapped)

        def _worker() -> None:
            try:
                res = run_headless(
                    prompt=prompt,
                    workdir=self.workdir,
                    provider=self.provider,
                    model=self.model,
                    continue_session=continue_session,
                    session_id=session_id,
                    files=files,
                    max_turns=max_turns,
                    allowed_tools=allowed_tools,
                    disallowed_tools=disallowed_tools,
                    max_budget_usd=max_budget_usd,
                    json_schema=json_schema,
                    on_event=_on_ev,
                    completion_fn=completion_fn,
                )
                q.put(_turn(res))
            finally:
                q.put(None)

        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        while True:
            item = q.get()
            if item is None:
                break
            yield item


def run_prompt(prompt: str, **kwargs: Any) -> TurnComplete:
    """Convenience helper to run a single prompt and return TurnComplete."""
    client = CMDAIClient(
        workdir=str(kwargs.pop("workdir", ".")),
        provider=str(kwargs.pop("provider", "")),
        model=str(kwargs.pop("model", "")),
        base_url=str(kwargs.pop("base_url", "")),
        token=str(kwargs.pop("token", "")),
    )
    return client.run(prompt, **kwargs)


def stream_prompt(prompt: str, **kwargs: Any) -> Iterator[SDKEvent]:
    """Convenience helper to stream typed SDKEvent objects for a prompt."""
    client = CMDAIClient(
        workdir=str(kwargs.pop("workdir", ".")),
        provider=str(kwargs.pop("provider", "")),
        model=str(kwargs.pop("model", "")),
        base_url=str(kwargs.pop("base_url", "")),
        token=str(kwargs.pop("token", "")),
    )
    return client.stream(prompt, **kwargs)
