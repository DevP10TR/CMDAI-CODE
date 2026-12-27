"""Public Python SDK for CMDAI CODE (local headless or remote `cmdai code --serve`)."""

from __future__ import annotations

import json
import os
import queue
import threading
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Union

from .core.headless import run_headless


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


def _dict_to_event(ev: Dict[str, Any]) -> Optional[SDKEvent]:
    etype = ev.get("type")
    if etype == "text":
        return TextDelta(delta=str(ev.get("delta") or ""))
    if etype == "tool_start":
        return ToolStart(tool=str(ev.get("tool") or ""), args=str(ev.get("args") or ""))
    if etype == "tool_end":
        return ToolEnd(tool=str(ev.get("tool") or ""), ok=bool(ev.get("ok", True)), error=str(ev.get("error") or ""))
    if etype == "result":
        return TurnComplete(
            ok=bool(ev.get("ok", True)),
            session_id=str(ev.get("session_id") or ""),
            response=str(ev.get("response") or ""),
            tool_calls=list(ev.get("tool_calls") or []),
            cost_usd=float(ev.get("cost_usd") or 0.0),
            structured_output=ev.get("structured_output"),
            error=ev.get("error"),
        )
    return None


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

    def _headers(self) -> Dict[str, str]:
        hdrs = {"Content-Type": "application/json"}
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        return hdrs

    def health(self) -> Dict[str, Any]:
        if not self.base_url:
            return {"ok": True, "mode": "local", "workdir": self.workdir}
        req = urllib.request.Request(f"{self.base_url}/api/v1/health", headers=self._headers(), method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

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
            payload = {
                "prompt": prompt,
                "workdir": self.workdir,
                "provider": self.provider,
                "model": self.model,
                "session_id": session_id,
                "continue_session": continue_session,
                "files": files or [],
                "allowed_tools": allowed_tools or [],
                "disallowed_tools": disallowed_tools or [],
                "max_turns": max_turns,
                "max_budget_usd": max_budget_usd,
                "json_schema": json_schema,
                "stream": False,
            }
            req = urllib.request.Request(
                f"{self.base_url}/api/v1/run",
                data=json.dumps(payload).encode("utf-8"),
                headers=self._headers(),
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return TurnComplete(
                ok=bool(data.get("ok", True)),
                session_id=str(data.get("session_id") or ""),
                response=str(data.get("response") or ""),
                tool_calls=list(data.get("tool_calls") or []),
                cost_usd=float(data.get("cost_usd") or 0.0),
                structured_output=data.get("structured_output"),
                error=data.get("error"),
            )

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
        return TurnComplete(
            ok=bool(res.get("ok", True)),
            session_id=str(res.get("session_id") or ""),
            response=str(res.get("response") or ""),
            tool_calls=list(res.get("tool_calls") or []),
            cost_usd=float(res.get("cost_usd") or 0.0),
            structured_output=res.get("structured_output"),
            error=res.get("error"),
        )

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
            payload = {
                "prompt": prompt,
                "workdir": self.workdir,
                "provider": self.provider,
                "model": self.model,
                "session_id": session_id,
                "continue_session": continue_session,
                "files": files or [],
                "allowed_tools": allowed_tools or [],
                "disallowed_tools": disallowed_tools or [],
                "max_turns": max_turns,
                "max_budget_usd": max_budget_usd,
                "json_schema": json_schema,
                "stream": True,
            }
            req = urllib.request.Request(
                f"{self.base_url}/api/v1/run",
                data=json.dumps(payload).encode("utf-8"),
                headers=self._headers(),
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=300) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].strip())
                    except Exception:
                        continue
                    mapped = _dict_to_event(ev)
                    if mapped is not None:
                        yield mapped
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
                q.put(TurnComplete(
                    ok=bool(res.get("ok", True)),
                    session_id=str(res.get("session_id") or ""),
                    response=str(res.get("response") or ""),
                    tool_calls=list(res.get("tool_calls") or []),
                    cost_usd=float(res.get("cost_usd") or 0.0),
                    structured_output=res.get("structured_output"),
                    error=res.get("error"),
                ))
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
