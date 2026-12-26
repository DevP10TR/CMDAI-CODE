"""Bridge endpoints for CLI features the web UI could not reach before.

Covers `/side`, `/worktree`, `/verify`, `/oauth` and the Orchestrator presets
from `/models`. Everything delegates to the same core modules the TUI uses, so
both front ends share one behaviour and one config file.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field


class SideStreamReq(BaseModel):
    messages: List[Dict[str, Any]] = Field(default_factory=list)
    main_context: List[Dict[str, Any]] = Field(default_factory=list)
    provider: str = ""
    model: str = ""
    thinking_level: str = "off"


class WorktreeReq(BaseModel):
    name: str = ""


class VerifyReq(BaseModel):
    command: str


class OrchestratorReq(BaseModel):
    id: str = ""
    name: str = ""
    planner_provider: str
    planner_model: str
    coder_provider: str
    coder_model: str


def _main_chat_context(turns: List[Dict[str, Any]]) -> str:
    """Same budget as the TUI side chat: last 4 turns, 550 chars each, 2000 total."""
    lines: List[str] = []
    total = 0
    for m in turns[-4:]:
        role = str(m.get("role") or "")
        content = str(m.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        entry = f"[{role.upper()}]: {content[:550]}{'…' if len(content) > 550 else ''}"
        if total + len(entry) > 2000:
            break
        lines.append(entry)
        total += len(entry)
    if not lines:
        return ""
    return "MAIN CHAT CONTEXT (read-only snapshot for awareness):\n" + "\n".join(lines)


def _run_side_chat(
    req: SideStreamReq,
    workdir: str,
    provider: str,
    model: str,
    api_key: str,
    emit: Callable[[str, Dict[str, Any]], None],
    aborted: Callable[[], bool],
) -> None:
    """Read-only agent loop behind the side chat. Never touches the main session."""
    from cmdai.agent.runner import AgentRunner, get_agent_system_prompt
    from cmdai.agent.tool_specs import get_native_tool_schemas
    from cmdai.agent.tools import AgentContext
    from cmdai.core.providers import stream_chat_completion
    from cmdai.tui.widgets.side_chat import _SIDE_BLOCKED_TOOLS, _SIDE_MAX_STEPS

    ctx = AgentContext(workdir=workdir)
    ctx.mode = "plan"
    runner = AgentRunner(ctx)

    system = get_agent_system_prompt(
        workdir=workdir, mode="side", native_tools=provider not in ("local_gguf", "localllmapi")
    )
    main_ctx = _main_chat_context(req.main_context)
    if main_ctx:
        system = f"{system}\n\n{main_ctx}"

    messages: List[Dict[str, Any]] = [{"role": "system", "content": system}]
    for m in req.messages:
        role = str(m.get("role") or "")
        content = str(m.get("content") or "")
        images = [
            u for u in (m.get("images") or [])
            if isinstance(u, str) and u.startswith("data:image/")
        ] if role == "user" else []
        if images:
            messages.append({"role": role, "content": [
                {"type": "text", "text": content or "Describe the attached image."},
                *({"type": "image_url", "image_url": {"url": u}} for u in images),
            ]})
        elif role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})

    params: Dict[str, Any] = {}
    if req.thinking_level and req.thinking_level.lower() != "off":
        params["thinking_level"] = req.thinking_level

    # Allow-list: only what the model is offered in plan mode, minus the side
    # chat's own blocked set. Anything else the model names is refused below.
    tools = [
        s for s in get_native_tool_schemas(mode="plan")
        if str((s.get("function") or {}).get("name", "")).lower() not in _SIDE_BLOCKED_TOOLS
    ]
    allowed = {str((s.get("function") or {}).get("name", "")).lower() for s in tools}

    def _turn(offer_tools: bool) -> str:
        chunks: List[str] = []

        def _on_token(tok: str) -> None:
            if tok and not aborted():
                chunks.append(tok)
                emit("text", {"text": runner.strip_xml_tool_calls("".join(chunks))})

        text, _ = stream_chat_completion(
            provider,
            model,
            messages,
            api_key=api_key,
            generation_params=params,
            on_token=_on_token,
            on_thinking=lambda _t: emit("thinking", {}),
            is_aborted=aborted,
            tools=tools if offer_tools else None,
        )
        return (text or "".join(chunks)).strip()

    for _step in range(_SIDE_MAX_STEPS):
        raw = _turn(True)
        if aborted():
            return
        calls = runner.parse_xml_tool_calls(raw)
        if not calls:
            prose = runner.strip_xml_tool_calls(raw).strip()
            if prose:
                emit("final", {"text": prose})
                return
            break
        messages.append({"role": "assistant", "content": raw})
        outputs: List[str] = []
        for name, args in calls:
            if aborted():
                return
            low = str(name or "").lower().strip()
            args = args if isinstance(args, dict) else {}
            target = str(args.get("path") or args.get("pattern") or args.get("query") or "")
            emit("tool", {"name": low, "target": target[:160]})
            if low not in allowed:
                res: Dict[str, Any] = {"error": f"Tool '{low}' is disabled in Side Chat (read-only)."}
            else:
                try:
                    res = runner.execute_tool(
                        low, {str(k): str(v) for k, v in args.items()}, ctx=ctx, ask=False, notify=False
                    )
                except Exception as exc:
                    res = {"error": str(exc)}
            body = res.get("content") or res.get("result") or res.get("error") or json.dumps(res, default=str)
            outputs.append(f'<tool_response name="{low}">\n{str(body)[:12000]}\n</tool_response>')
        messages.append({"role": "user", "content": "\n\n".join(outputs)})

    messages.append({
        "role": "user",
        "content": "Summarize what you found from the tools above and answer the user's question "
                   "concisely without calling more tools.",
    })
    emit("final", {"text": runner.strip_xml_tool_calls(_turn(False)).strip() or "(empty response)"})


def register_cli_parity(
    app: FastAPI,
    state: Dict[str, Any],
    resolved_root: Path,
    load_settings: Callable[[Path, Path], Any],
) -> None:
    def _settings() -> Any:
        return load_settings(state["workdir"], resolved_root)

    def _refresh_model_catalog() -> None:
        # The terminal app does this when /models opens. Without it the web UI
        # knows no thinking levels, vision or context size for cloud models.
        try:
            from cmdai.core import capabilities, model_catalog

            if model_catalog.is_stale() and model_catalog.refresh():
                capabilities.forget_uncached_capabilities()
        except Exception:
            pass

    threading.Thread(target=_refresh_model_catalog, name="model-catalog", daemon=True).start()

    # ── /side ───────────────────────────────────────────────────────────────

    @app.post("/api/side/stream")
    async def side_stream(req: SideStreamReq, request: Request):
        mgr = _settings()
        cfg = mgr.config or {}
        provider = req.provider or str(cfg.get("default_provider") or "")
        model = req.model or str(cfg.get("default_model") or "")
        if not provider or not model:
            raise HTTPException(status_code=400, detail="No model selected")
        api_key = str((cfg.get("api_keys") or {}).get(provider) or "") or mgr.get_api_key(provider)
        workdir = str(state["workdir"])
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()
        abort = threading.Event()

        def _emit(kind: str, payload: Dict[str, Any]) -> None:
            loop.call_soon_threadsafe(q.put_nowait, {"type": kind, **payload})

        def _worker() -> None:
            try:
                _run_side_chat(req, workdir, provider, model, api_key, _emit, abort.is_set)
            except Exception as exc:
                _emit("error", {"error": str(exc)})
            finally:
                _emit("done", {})

        async def _events():
            threading.Thread(target=_worker, daemon=True).start()
            try:
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=1.0)
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            return
                        continue
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    if ev["type"] == "done":
                        return
            finally:
                abort.set()

        return StreamingResponse(_events(), media_type="text/event-stream")

    # ── /worktree ───────────────────────────────────────────────────────────

    def _repo_base() -> str:
        from cmdai.core.worktree import _common_repo_root
        root = _common_repo_root(str(state["workdir"]))
        return str(root) if root else str(state["workdir"])

    @app.get("/api/worktrees")
    def worktrees_list() -> Dict[str, Any]:
        from cmdai.core.worktree import is_git_repo, list_worktrees
        wd = str(state["workdir"])
        cur = os.path.normcase(os.path.abspath(wd))
        items = [
            {**wt, "active": os.path.normcase(os.path.abspath(wt["path"])) == cur}
            for wt in list_worktrees(wd)
        ]
        return {"ok": True, "is_git": is_git_repo(wd), "worktrees": items}

    @app.post("/api/worktrees/create")
    def worktrees_create(req: WorktreeReq) -> Dict[str, Any]:
        from cmdai.core.worktree import create_worktree
        return create_worktree(str(state["workdir"]), req.name.strip() or "session")

    def _leave_worktree() -> str:
        """Step back to the main checkout before merging or removing, as the TUI does."""
        base = _repo_base()
        wd = os.path.normcase(os.path.abspath(str(state["workdir"])))
        if wd != os.path.normcase(os.path.abspath(base)):
            state["workdir"] = Path(base).resolve()
        return base

    @app.post("/api/worktrees/merge")
    def worktrees_merge(req: WorktreeReq) -> Dict[str, Any]:
        from cmdai.core.worktree import merge_worktree
        if not req.name.strip():
            raise HTTPException(status_code=400, detail="Worktree name required")
        return {**merge_worktree(_leave_worktree(), req.name.strip()), "workdir": str(state["workdir"])}

    @app.post("/api/worktrees/remove")
    def worktrees_remove(req: WorktreeReq) -> Dict[str, Any]:
        from cmdai.core.worktree import remove_worktree
        if not req.name.strip():
            raise HTTPException(status_code=400, detail="Worktree name required")
        return {**remove_worktree(_leave_worktree(), req.name.strip()), "workdir": str(state["workdir"])}

    # ── /verify ─────────────────────────────────────────────────────────────

    @app.get("/api/verify/commands")
    def verify_commands() -> Dict[str, Any]:
        from cmdai.agent.verifier import detect_verify_commands
        return {"ok": True, "commands": detect_verify_commands(str(state["workdir"]))}

    @app.post("/api/verify/run")
    async def verify_run(req: VerifyReq) -> Dict[str, Any]:
        from cmdai.agent.verifier import run_verify_command
        return await asyncio.to_thread(run_verify_command, str(state["workdir"]), req.command, 300)

    # ── /oauth ──────────────────────────────────────────────────────────────

    @app.get("/api/oauth/accounts")
    def oauth_accounts() -> Dict[str, Any]:
        from cmdai.core.oauth import OAUTH_PROVIDER_SPECS, get_oauth_manager
        return {
            "ok": True,
            "accounts": [a.to_public_dict() for a in get_oauth_manager().list_accounts()],
            "providers": [
                {"id": pid, "name": str(s.get("name") or pid), "flow": str(s.get("flow") or "")}
                for pid, s in OAUTH_PROVIDER_SPECS.items()
            ],
        }

    @app.post("/api/oauth/connect")
    async def oauth_connect(payload: Dict[str, Any]) -> Dict[str, Any]:
        """Runs the same flow as `/oauth` in the TUI; sign-in opens on this PC."""
        from cmdai.core.oauth import OAUTH_PROVIDER_SPECS, get_oauth_manager
        pid = str(payload.get("provider") or "")
        if pid not in OAUTH_PROVIDER_SPECS:
            raise HTTPException(status_code=404, detail="Unknown OAuth provider")
        mgr = get_oauth_manager()
        if pid == "openrouter_oauth":
            acc, err = await asyncio.to_thread(mgr.start_openrouter_pkce_flow)
            if not acc:
                return {"ok": False, "error": err or "OpenRouter login failed"}
            from cmdai.core.providers import load_custom_providers
            load_custom_providers()
            return {"ok": True, "message": f"Connected: {acc.label}"}
        if pid == "github_copilot":
            data, err = await asyncio.to_thread(mgr.start_github_copilot_device_flow)
            if not data:
                return {"ok": False, "error": err or "GitHub Copilot login failed"}
            return {
                "ok": True,
                "user_code": str(data.get("user_code") or ""),
                "verification_uri": str(data.get("verification_uri") or ""),
            }
        return {"ok": False, "error": "This provider has no completed sign-in flow in CMDAI CODE yet."}

    @app.post("/api/oauth/remove")
    def oauth_remove(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.oauth import get_oauth_manager
        return {"ok": get_oauth_manager().remove_account(str(payload.get("id") or ""))}

    # ── /models → Orchestrator ──────────────────────────────────────────────

    @app.get("/api/orchestrator/presets")
    def orchestrator_list() -> Dict[str, Any]:
        return {"ok": True, "presets": _settings().get_orchestrator_presets()}

    @app.post("/api/orchestrator/presets")
    def orchestrator_save(req: OrchestratorReq) -> Dict[str, Any]:
        if not (req.planner_model.strip() and req.coder_model.strip()):
            raise HTTPException(status_code=400, detail="Pick both a planner and a coder model")
        mgr = _settings()
        entry = mgr.save_orchestrator_preset(req.model_dump())
        return {"ok": True, "preset": entry, "presets": mgr.get_orchestrator_presets()}

    @app.delete("/api/orchestrator/presets/{preset_id}")
    def orchestrator_delete(preset_id: str) -> Dict[str, Any]:
        mgr = _settings()
        ok = mgr.delete_orchestrator_preset(preset_id)
        return {"ok": ok, "presets": mgr.get_orchestrator_presets()}
