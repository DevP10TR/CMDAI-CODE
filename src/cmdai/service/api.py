"""HTTP interface of the SDK server."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Callable, Dict, List

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..core import sandbox
from ..core.local_auth import foreign_request_reason, token_from_headers, tokens_match
from .conversations import Conversation, ConversationManager, ServiceError

_MAX_BODY = 4_000_000


def create_app(
    manager: ConversationManager,
    settings: Any,
    token: str,
    owner_token: str,
    local_only: bool = True,
    on_shutdown: Callable[[], None] = lambda: None,
    touched: Callable[[], None] = lambda: None,
) -> FastAPI:
    """``token`` is for other programs. Only ``owner_token`` changes settings or closes the server."""
    if not token or not owner_token or token == owner_token:
        raise ValueError("The server needs two different tokens.")
    app = FastAPI(title="CMDAI CODE SDK", version="1")

    @app.middleware("http")
    async def gate(request: Request, call_next: Any) -> Any:
        reason = foreign_request_reason(request.headers, local_only=local_only)
        if reason:
            return JSONResponse({"error": reason}, 403)
        given = token_from_headers(request.headers)
        owner = tokens_match(given, owner_token)
        if not owner and not tokens_match(given, token):
            return JSONResponse({"error": "Unauthorized"}, 401)
        try:
            size = int(request.headers.get("content-length") or 0)
        except ValueError:
            size = _MAX_BODY + 1
        if size > _MAX_BODY:
            return JSONResponse({"error": "The request is too large."}, 413)
        request.state.owner = owner
        touched()
        return await call_next(request)

    @app.exception_handler(ServiceError)
    async def failed(_request: Request, exc: ServiceError) -> Any:
        return JSONResponse({"error": str(exc)}, exc.status)

    def owner_only(request: Request) -> None:
        if not request.state.owner:
            raise ServiceError("Only the owner of this server can do that.", 403)

    async def body(request: Request) -> Dict[str, Any]:
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise ServiceError("The body must be a JSON object.")
        return data

    def word(data: Dict[str, Any], key: str, default: str = "") -> str:
        value = data.get(key)
        return value if isinstance(value, str) and value else default

    def start(data: Dict[str, Any]) -> Conversation:
        folders = settings()["folders"]
        workdir = word(data, "workdir", folders[0] if folders else "")
        return manager.create(workdir, word(data, "provider"), word(data, "model"), word(data, "mode", "auto"), word(data, "title"))

    @app.get("/api/v1/health")
    def health() -> Any:
        return {"ok": True, "service": "cmdai-code", "api": 1, "sandbox": sandbox.active(), "busy": manager.busy()}

    @app.get("/api/v1/conversations")
    def conversations() -> Any:
        return {"conversations": manager.list()}

    @app.post("/api/v1/conversations")
    async def create(request: Request) -> Any:
        data = await body(request)
        conv = start(data)
        run = manager.send(conv.id, data["prompt"], data) if data.get("prompt") else 0
        return {**conv.info(), "sent_run": run}

    @app.get("/api/v1/conversations/{cid}")
    def one(cid: str) -> Any:
        return manager.get(cid).info()

    @app.patch("/api/v1/conversations/{cid}")
    async def change(cid: str, request: Request) -> Any:
        return manager.update(cid, await body(request)).info()

    @app.delete("/api/v1/conversations/{cid}")
    def delete(cid: str) -> Any:
        manager.delete(cid)
        return {"ok": True}

    @app.post("/api/v1/conversations/{cid}/messages")
    async def message(cid: str, request: Request) -> Any:
        data = await body(request)
        return {"run": manager.send(cid, word(data, "prompt"), data)}

    @app.post("/api/v1/conversations/{cid}/stop")
    def stop(cid: str) -> Any:
        return {"ok": manager.stop(cid)}

    @app.post("/api/v1/conversations/{cid}/answer")
    async def answer(cid: str, request: Request) -> Any:
        data = await body(request)
        manager.answer(cid, word(data, "question"), word(data, "answer"))
        return {"ok": True}

    async def stream(request: Request, cid: str, after: int, until_run: int = 0) -> Any:
        quiet = time.monotonic()
        while not manager.closed:
            try:
                events = manager.events(cid, after)
            except ServiceError:
                return
            for event in events:
                after = event["seq"]
                yield f"id: {after}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                if until_run and event["type"] == "result" and event["run"] >= until_run:
                    return
            if events:
                quiet = time.monotonic()
            elif time.monotonic() - quiet > 10:
                touched()
                quiet = time.monotonic()
                yield ": ping\n\n"
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.05)

    @app.get("/api/v1/conversations/{cid}/events")
    async def events(cid: str, request: Request, after: int = 0, follow: bool = True, until_run: int = 0) -> Any:
        manager.get(cid)
        if not follow:
            return {"events": manager.events(cid, after)}
        return StreamingResponse(stream(request, cid, after, until_run), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/v1/settings")
    def read_settings() -> Any:
        return settings.view()

    @app.patch("/api/v1/settings")
    async def change_settings(request: Request) -> Any:
        owner_only(request)
        return settings.change(await body(request))

    @app.get("/api/v1/connection")
    def connection(request: Request) -> Any:
        owner_only(request)
        return {"token": token}

    @app.post("/api/v1/shutdown")
    def shutdown(request: Request) -> Any:
        owner_only(request)
        on_shutdown()
        return {"ok": True}

    @app.post("/api/v1/run")
    async def run(request: Request) -> Any:
        """One request, one answer. Older clients use it; the work goes on if they disconnect."""
        data = await body(request)
        cid = word(data, "session_id")
        if not cid and data.get("continue_session"):
            here = os.path.normcase(os.path.realpath(word(data, "workdir") or "."))
            cid = next((c["id"] for c in manager.list() if os.path.normcase(c["workdir"]) == here), "")
        conv = manager.get(cid) if cid else start(data)
        after = conv.seq
        number = manager.send(conv.id, word(data, "prompt"), data)
        if data.get("stream"):
            async def old_events() -> Any:
                async for chunk in stream(request, conv.id, after, number):
                    if chunk.startswith(":"):
                        yield chunk
                        continue
                    for event in _old_event(conv.id, json.loads(chunk.split("data: ", 1)[1])):
                        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            return StreamingResponse(old_events(), media_type="text/event-stream")
        async for chunk in stream(request, conv.id, after, number):
            if not chunk.startswith(":"):
                event = json.loads(chunk.split("data: ", 1)[1])
                if event["type"] == "result" and event["run"] >= number:
                    return JSONResponse({**event, "session_id": conv.id}, 200 if event["ok"] else 500)
        raise ServiceError("The server is closing.", 503)

    return app


def _old_event(cid: str, event: Dict[str, Any]) -> List[Dict[str, Any]]:
    kind = event["type"]
    if kind == "delta":
        return [{"type": "text", "delta": event["text"]}]
    if kind == "tool_start":
        return [event]
    if kind == "tool":
        result = event["result"] if isinstance(event["result"], dict) else {}
        return [{"type": "tool_end", "tool": event["tool"], "ok": bool(result.get("success", result.get("ok", True))),
                 "error": str(result.get("error") or "")}]
    if kind == "result":
        return [{**event, "session_id": cid}]
    return []
