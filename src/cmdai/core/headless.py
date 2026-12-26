"""Headless (non-TUI) CLI runner for CMDAI CODE (`cmdai code --run` / `-p`)."""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..agent.runner import AgentRunner, _strip_xml_tool_calls_clean, get_agent_system_prompt
from ..agent.tool_specs import get_native_tool_schemas
from ..agent.tools import AgentContext
from .agent_loop import append_tool_turn_messages, call_model_step, execute_tool_batch
from .resource_limits import estimate_token_count
from .sessions import SessionManager, clean_title_from_prompt
from .settings import get_settings
from .system_prompts import with_active_prompt


def combine_prompt_and_stdin(prompt: str, stdin_text: str) -> str:
    """Combine `-p` prompt text and piped stdin input cleanly."""
    p = (prompt or "").strip()
    s = (stdin_text or "").strip()
    if p and s:
        return f"{p}\n\n<stdin>\n{s}\n</stdin>"
    return p or s


def _attach_files_to_prompt(prompt: str, files: Optional[List[str]], workdir: str) -> str:
    """Inline attached `--file` contents into the prompt."""
    if not files:
        return prompt
    blocks: List[str] = []
    for raw_path in files:
        p = str(raw_path or "").strip()
        if not p:
            continue
        full = p if os.path.isabs(p) else os.path.join(workdir, p)
        if not os.path.isfile(full):
            blocks.append(f'<attached_file path="{p}" error="File not found" />')
            continue
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read(120_000)
            blocks.append(f'<attached_file path="{p}">\n{content}\n</attached_file>')
        except Exception as exc:
            blocks.append(f'<attached_file path="{p}" error="{exc}" />')
    if not blocks:
        return prompt
    return f"{prompt}\n\n" + "\n\n".join(blocks)


def _extract_json_value(text: str) -> Any:
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Empty response")
    fenced = re.search(r"```(?:json)?\s*\n(.*?)```", raw, re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()
    return json.loads(raw)


def _validate_against_schema(value: Any, schema: Dict[str, Any]) -> Optional[str]:
    if not isinstance(schema, dict):
        return None
    expected_type = schema.get("type")
    if expected_type == "object" and not isinstance(value, dict):
        return f"Expected JSON object, got {type(value).__name__}"
    if expected_type == "array" and not isinstance(value, list):
        return f"Expected JSON array, got {type(value).__name__}"
    if expected_type == "string" and not isinstance(value, str):
        return f"Expected string, got {type(value).__name__}"
    if isinstance(value, dict):
        required = schema.get("required") or []
        for req in required:
            if req not in value:
                return f"Missing required key: {req}"
    return None


def _estimate_step_cost_usd(step_usage: Dict[str, Any], messages: List[Dict[str, Any]], resp_text: str) -> float:
    """Estimate USD cost for a single turn from usage metadata or token estimate."""
    if isinstance(step_usage, dict):
        explicit = step_usage.get("cost_usd") or step_usage.get("total_cost")
        if explicit is not None:
            try:
                return max(0.0, float(explicit))
            except (TypeError, ValueError):
                pass
        pt = int(step_usage.get("prompt_tokens") or step_usage.get("input_tokens") or 0)
        ct = int(step_usage.get("completion_tokens") or step_usage.get("output_tokens") or 0)
    else:
        pt, ct = 0, 0
    if pt == 0 and ct == 0:
        pt = estimate_token_count(messages)
        ct = max(1, len(resp_text or "") // 4)
    # Conservative blended fallback rate ($3 / 1M input, $15 / 1M output)
    return (pt * 3.0 + ct * 15.0) / 1_000_000.0


def run_headless(
    prompt: str,
    workdir: str = ".",
    provider: str = "",
    model: str = "",
    continue_session: bool = False,
    session_id: str = "",
    title: str = "",
    files: Optional[List[str]] = None,
    output_format: str = "text",
    max_turns: int = 12,
    allowed_tools: Optional[List[str]] = None,
    disallowed_tools: Optional[List[str]] = None,
    max_budget_usd: float = 0.0,
    json_schema: Optional[Dict[str, Any]] = None,
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    completion_fn: Optional[Callable[..., Tuple[str, str]]] = None,
) -> Dict[str, Any]:
    """Execute a headless agent run and return a structured result dict."""
    abs_workdir = os.path.abspath(workdir or ".")
    settings = get_settings()
    prov = provider or settings.config.get("default_provider", "local_gguf")
    mod = model or settings.config.get("default_model", "")
    api_key = settings.get_api_key(prov)
    gen_params = settings.config.get("generation", {}) or settings.config.get("generation_params", {})

    def _emit(event_type: str, **payload: Any) -> None:
        if on_event is not None:
            try:
                on_event({"type": event_type, **payload})
            except Exception:
                pass

    sm = SessionManager()
    active_sid = (session_id or "").strip() or str(uuid.uuid4())[:8]
    messages: List[Dict[str, Any]] = []

    if session_id:
        loaded = sm.load_session(active_sid)
        if loaded and isinstance(loaded.get("messages"), list):
            messages = [
                m for m in loaded["messages"]
                if isinstance(m, dict) and m.get("role") in ("user", "assistant", "system")
            ]
    elif continue_session:
        recent = sm.list_sessions(current_dir=abs_workdir)
        if recent:
            latest_id = recent[0].get("id", "")
            loaded = sm.load_session(latest_id) if latest_id else None
            if loaded and isinstance(loaded.get("messages"), list):
                active_sid = latest_id
                messages = [
                    m for m in loaded["messages"]
                    if isinstance(m, dict) and m.get("role") in ("user", "assistant", "system")
                ]

    sys_prompt = with_active_prompt(settings.config, get_agent_system_prompt(
        workdir=abs_workdir, mode="auto", vision=False,
        native_tools=completion_fn is None and prov not in ("local_gguf", "localllmapi"),
    ))
    if json_schema:
        sys_prompt += (
            "\n\nFINAL OUTPUT REQUIREMENT: Your final response MUST be valid JSON matching this JSON Schema "
            f"(no extra prose outside JSON):\n{json.dumps(json_schema, ensure_ascii=False)}"
        )

    if not messages or messages[0].get("role") != "system":
        messages.insert(0, {"role": "system", "content": sys_prompt})
    else:
        messages[0] = {"role": "system", "content": sys_prompt}

    full_prompt = _attach_files_to_prompt(prompt, files, abs_workdir)
    messages.append({"role": "user", "content": full_prompt})

    ctx = AgentContext(workdir=abs_workdir)
    ctx.mode = "auto"
    mcp_manager = None
    try:
        from ..mcp.client import MCPManager
        mcp_manager = MCPManager()
        mcp_manager.load_config()
    except Exception:
        mcp_manager = None
    runner = AgentRunner(ctx=ctx, mcp_client=mcp_manager)

    allowed_set = {t.strip().lower() for t in (allowed_tools or []) if str(t).strip()}
    disallowed_set = {t.strip().lower() for t in (disallowed_tools or []) if str(t).strip()}

    native_tools = get_native_tool_schemas()
    if allowed_set or disallowed_set:
        filtered: List[Dict[str, Any]] = []
        for spec in native_tools:
            fn_name = str(((spec.get("function") or {}).get("name") or "")).strip().lower()
            if allowed_set and fn_name not in allowed_set:
                continue
            if fn_name in disallowed_set:
                continue
            filtered.append(spec)
        native_tools = filtered

    executed_tools: List[Dict[str, Any]] = []
    final_text = ""
    structured_output: Any = None
    error_msg: Optional[str] = None
    total_cost_usd = 0.0
    budget_exceeded = False

    def _filter_calls(raw_calls: List[Tuple[str, Dict[str, Any]]]) -> Tuple[List[Tuple[str, Dict[str, Any]]], List[Tuple[str, Dict[str, Any]]]]:
        permitted: List[Tuple[str, Dict[str, Any]]] = []
        blocked: List[Tuple[str, Dict[str, Any]]] = []
        for t_name, t_args in raw_calls:
            low = str(t_name or "").strip().lower()
            if (allowed_set and low not in allowed_set) or (low in disallowed_set):
                blocked.append((t_name, t_args))
            else:
                permitted.append((t_name, t_args))
        return permitted, blocked

    try:
        for turn_idx in range(max(1, int(max_turns))):
            _emit("turn_start", turn=turn_idx + 1, session_id=active_sid)
            resp_text, _thinking, step_usage = call_model_step(
                prov,
                mod,
                messages,
                api_key=api_key,
                gen_params=gen_params,
                native_tools=native_tools,
                on_token=(lambda tok: _emit("text", delta=tok)) if on_event else None,
                completion_fn=completion_fn,
            )
            total_cost_usd += _estimate_step_cost_usd(step_usage, messages, resp_text)
            tool_calls = runner.parse_xml_tool_calls(resp_text)
            clean_text = _strip_xml_tool_calls_clean(resp_text).strip()
            if clean_text:
                final_text = clean_text

            if not tool_calls:
                messages.append({"role": "assistant", "content": resp_text})
                _emit("turn_end", turn=turn_idx + 1, cost_usd=round(total_cost_usd, 6))
                if json_schema:
                    try:
                        parsed = _extract_json_value(final_text)
                        err = _validate_against_schema(parsed, json_schema)
                        if err:
                            raise ValueError(err)
                        structured_output = parsed
                    except Exception as schema_exc:
                        if turn_idx + 1 < max(1, int(max_turns)):
                            messages.append({
                                "role": "user",
                                "content": f"Your previous output did not match the required JSON Schema ({schema_exc}). Return ONLY valid JSON matching the schema.",
                            })
                            continue
                        error_msg = f"JSON schema validation failed: {schema_exc}"
                break

            permitted_calls, blocked_calls = _filter_calls(tool_calls)
            tool_results: List[Tuple[str, Dict[str, Any], Any]] = []
            for b_name, b_args in blocked_calls:
                err_res = {"success": False, "error": f"Tool '{b_name}' is not allowed by CLI policy."}
                executed_tools.append({"tool": b_name, "args": b_args, "ok": False})
                tool_results.append((b_name, b_args, err_res))
                _emit("tool_end", tool=b_name, ok=False, error=err_res["error"])

            if permitted_calls:
                batch_res = execute_tool_batch(
                    runner,
                    permitted_calls,
                    ctx=ctx,
                    ask=False,
                    on_tool_start=(lambda n, a: _emit("tool_start", tool=n, args=a)) if on_event else None,
                    on_tool_finish=(lambda n, a, r: _emit("tool_end", tool=n, ok=bool(r.get("success", r.get("ok", True))) if isinstance(r, dict) else True)) if on_event else None,
                )
                for t_name, t_args, res in batch_res:
                    executed_tools.append({
                        "tool": t_name,
                        "args": t_args,
                        "ok": bool(res.get("success", res.get("ok", True))) if isinstance(res, dict) else True,
                    })
                tool_results.extend(batch_res)

            append_tool_turn_messages(
                messages,
                resp_text,
                step_usage.get("native_tool_calls") if isinstance(step_usage, dict) else None,
                tool_results,
                strip_fn=_strip_xml_tool_calls_clean,
                format_fn=runner.format_tool_result_for_llm,
            )
            _emit("turn_end", turn=turn_idx + 1, cost_usd=round(total_cost_usd, 6))

            if max_budget_usd and float(max_budget_usd) > 0 and total_cost_usd >= float(max_budget_usd):
                budget_exceeded = True
                error_msg = f"Budget limit exceeded (${total_cost_usd:.4f} >= ${float(max_budget_usd):.4f})."
                _emit("error", error=error_msg)
                break

        sm.save_session(
            session_id=active_sid,
            messages=messages,
            model_id=mod or prov,
            title=(title or "").strip() or clean_title_from_prompt(prompt),
            workdir=abs_workdir,
            agent_mode="auto",
        )
    except Exception as exc:
        error_msg = str(exc)
        _emit("error", error=error_msg)

    result: Dict[str, Any] = {
        "ok": error_msg is None,
        "session_id": active_sid,
        "provider": prov,
        "model": mod,
        "response": final_text,
        "tool_calls": executed_tools,
        "cost_usd": round(total_cost_usd, 6),
        "budget_exceeded": budget_exceeded,
        "error": error_msg,
    }
    if json_schema is not None:
        result["structured_output"] = structured_output
    _emit("done", ok=result["ok"], session_id=active_sid, cost_usd=result["cost_usd"])
    return result


def print_headless_result(result: Dict[str, Any], output_format: str = "text") -> int:
    """Print headless result to stdout/stderr and return exit code."""
    fmt = (output_format or "text").strip().lower()
    if fmt == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif fmt in ("stream-json", "stream_json", "ndjson"):
        # Streaming events were emitted live via on_event; print final summary event.
        print(json.dumps({"type": "result", **result}, ensure_ascii=False))
    else:
        if result.get("response"):
            print(result["response"])
        if result.get("error"):
            print(f"Error: {result['error']}", file=sys.stderr)
    return 0 if result.get("ok") else 1
