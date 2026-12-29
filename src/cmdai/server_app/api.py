"""FastAPI application for the standalone CMDAI CODE Server."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import __version__
from .auth import verify_bearer_token
from .store import RunnerFn, SessionStore


class RunRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    workdir: str = "."
    provider: str = ""
    model: str = ""
    max_turns: int = 0
    files: Optional[List[str]] = None
    stream: bool = False


class CreateSessionRequest(BaseModel):
    workdir: str = "."
    provider: str = ""
    model: str = ""


class MessageRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    files: Optional[List[str]] = None
    max_turns: int = 0


def create_app(
    token: str,
    store: Optional[SessionStore] = None,
    runner_fn: Optional[RunnerFn] = None,
) -> FastAPI:
    """Create and configure the FastAPI app for cmdai-server."""
    app = FastAPI(title="CMDAI CODE Server", version=__version__)
    session_store = store or SessionStore(runner_fn=runner_fn)

    def _require_auth(authorization: Optional[str] = Header(default=None)) -> None:
        if not verify_bearer_token(authorization, token):
            raise HTTPException(status_code=401, detail="Unauthorized")

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "sessions": len(session_store.list_sessions()),
        }

    def _sse_stream(session_id: str, after: int = 0):
        for idx, ev in session_store.iter_events(session_id, after=after):
            payload = json.dumps({"index": idx, **ev}, ensure_ascii=False)
            yield f"data: {payload}\n\n"

    @app.post("/api/v1/run", dependencies=[Depends(_require_auth)])
    def run_once(body: RunRequest) -> Any:
        rec = session_store.create_session(
            workdir=body.workdir,
            provider=body.provider,
            model=body.model,
        )
        session_store.start_run(
            session_id=rec.id,
            prompt=body.prompt,
            files=body.files,
            max_turns=body.max_turns,
            runner_fn=runner_fn,
        )
        if body.stream:
            return StreamingResponse(
                _sse_stream(rec.id, after=0),
                media_type="text/event-stream",
            )

        rec.done_event.wait()
        res = rec.result or {}
        return {
            "ok": bool(res.get("ok", rec.status == "done")),
            "session_id": rec.id,
            "response": str(res.get("response") or ""),
            "cost_usd": float(res.get("cost_usd") or 0.0),
            "tool_calls": list(res.get("tool_calls") or []),
            "error": res.get("error") or rec.error,
        }

    @app.get("/api/v1/sessions", dependencies=[Depends(_require_auth)])
    def list_sessions() -> Dict[str, Any]:
        return {"sessions": session_store.list_sessions()}

    @app.post("/api/v1/sessions", dependencies=[Depends(_require_auth)])
    def create_session(body: CreateSessionRequest) -> Dict[str, Any]:
        rec = session_store.create_session(
            workdir=body.workdir,
            provider=body.provider,
            model=body.model,
        )
        return {"session": rec.to_dict()}

    @app.post("/api/v1/sessions/{session_id}/messages", dependencies=[Depends(_require_auth)])
    def send_message(session_id: str, body: MessageRequest) -> Dict[str, Any]:
        try:
            rec = session_store.start_run(
                session_id=session_id,
                prompt=body.prompt,
                files=body.files,
                max_turns=body.max_turns,
                runner_fn=runner_fn,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Session not found")
        except RuntimeError:
            raise HTTPException(status_code=409, detail="Session is already running")
        return {"ok": True, "session_id": rec.id, "status": rec.status}

    @app.get("/api/v1/sessions/{session_id}/events", dependencies=[Depends(_require_auth)])
    def stream_events(session_id: str, request: Request, after: int = 0) -> StreamingResponse:
        if session_store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return StreamingResponse(
            _sse_stream(session_id, after=after),
            media_type="text/event-stream",
        )

    @app.post("/api/v1/sessions/{session_id}/stop", dependencies=[Depends(_require_auth)])
    def stop_session(session_id: str) -> Dict[str, Any]:
        if not session_store.stop_session(session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        return {"ok": True, "session_id": session_id}

    return app
