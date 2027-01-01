"""Headless (non-TUI) CLI runner for CMDAI CODE (`cmdai code --run` / `-p`)."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..agent.runner import AgentRunner, _strip_xml_tool_calls_clean, get_agent_system_prompt
from ..agent.tool_specs import get_native_tool_schemas
from ..agent.tools import AgentContext
from ..mcp.client import TOOL_NAME_PREFIX, MCPClient
from .auto_tests import AutoTests
from .agent_loop import append_tool_turn_messages, call_model_step, execute_tool_batch
from .resource_limits import estimate_token_count
from .sessions import SessionManager, clean_title_from_prompt
from .settings import get_settings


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


# The same tool calls returning the same results this many turns in a row means
# the model is stuck. It is told so once, then the run stops.
_STALL_NUDGE = 4
_STALL_STOP = 7

# Providers that run on the user's own hardware: tokens there cost nothing.
_FREE_PROVIDERS = frozenset({"local_gguf", "localllmapi", "ollama", "lmstudio", "vllm"})


def _turn_signature(tool_results: List[Tuple[str, Dict[str, Any], Any]]) -> str:
    raw = json.dumps(
        [[name, args, res] for name, args, res in tool_results],
        sort_keys=True, ensure_ascii=False, default=str,
    )
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def _is_mcp_tool(name: str) -> bool:
    return name == "mcp" or name.startswith(TOOL_NAME_PREFIX)


def _connect_mcp(client: MCPClient, app_root: str, only: Optional[List[str]] = None) -> List[str]:
    """Connect the autostart servers, wait for them, and return what went wrong."""
    problems = client.configure(app_root)
    if client.load_error:
        problems.append(client.load_error)
    if only is not None:
        for name in [n for n in client.servers if n not in only]:
            del client.servers[name]
    servers = [s for s in client.servers.values() if s.enabled and s.autostart]
    if servers:
        with ThreadPoolExecutor(max_workers=min(8, len(servers))) as pool:
            list(pool.map(lambda s: s.connect(), servers))
    problems.extend(f"{s.name}: {s.error or 'could not connect'}" for s in servers if s.status != "connected")
    return problems


_MODEL_ERRORS = ("Connection error:", "⚠ API Error", "Provider error:", "Error: Python 'requests'")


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
    max_turns: int = 0,
    allowed_tools: Optional[List[str]] = None,
    disallowed_tools: Optional[List[str]] = None,
    max_budget_usd: float = 0.0,
    json_schema: Optional[Dict[str, Any]] = None,
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    completion_fn: Optional[Callable[..., Tuple[str, str]]] = None,
    max_seconds: float = 0.0,
    is_aborted: Optional[Callable[[], bool]] = None,
    tool_guard: Optional[Callable[[str, Dict[str, Any]], str]] = None,
    resume_messages: Optional[List[Dict[str, Any]]] = None,
    on_checkpoint: Optional[Callable[[List[Dict[str, Any]], float], None]] = None,
    save_session: bool = True,
    mode: str = "auto",
    ask_handler: Optional[Callable[[str, List[str]], str]] = None,
    approve_fn: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
    on_tool_result: Optional[Callable[[str, str, Any], None]] = None,
    on_messages: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
    runner_guard: Optional[Callable[[str, Dict[str, Any], Any], str]] = None,
    mcp_servers: Optional[List[str]] = None,
    extra_instructions: str = "",
    auto_tests_enabled: bool = True,
) -> Dict[str, Any]:
    """Execute a headless agent run and return a structured result dict.

    ``max_turns``, ``max_budget_usd`` and ``max_seconds`` are off at 0. A run
    without a turn limit still ends when it repeats itself without progress.
    ``tool_guard`` returns a reason to refuse a call, or "" to let it through.
    ``on_checkpoint`` receives the messages after every complete turn; passing
    them back as ``resume_messages`` continues an interrupted run.
    ``ask_handler`` lets the agent ask the user. ``runner_guard`` is like
    ``tool_guard``, but it also covers the tools of subagents.
    ``on_messages`` receives the messages when the run ends, however it ends.
    ``mcp_servers`` limits the run to these servers; None means all of them.
    """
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

    allowed_set = {t.strip().lower() for t in (allowed_tools or []) if str(t).strip()}
    disallowed_set = {t.strip().lower() for t in (disallowed_tools or []) if str(t).strip()}

    # Servers start only when the agent first uses MCP, so other runs do not wait for them.
    mcp_client = MCPClient()
    mcp_offered = (not allowed_set or "mcp" in allowed_set) and "mcp" not in disallowed_set
    mcp_names = sorted(
        n for n, c in mcp_client.load_config(settings.base_dir).items()
        if c.get("enabled", True) and (mcp_servers is None or n in mcp_servers)
    ) if mcp_offered else []
    sys_prompt = get_agent_system_prompt(
        workdir=abs_workdir, mode=mode, vision=False,
        native_tools=completion_fn is None and prov not in ("local_gguf", "localllmapi"),
        can_ask=ask_handler is not None, mcp_servers=mcp_names,
    )
    if extra_instructions:
        sys_prompt += f"\n\n{extra_instructions}"
    if json_schema:
        sys_prompt += (
            "\n\nFINAL ANSWER FORMAT: only valid JSON matching this JSON Schema, with no text around it"
            f":\n{json.dumps(json_schema, ensure_ascii=False)}"
        )

    if not messages or messages[0].get("role") != "system":
        messages.insert(0, {"role": "system", "content": sys_prompt})
    else:
        messages[0] = {"role": "system", "content": sys_prompt}

    if resume_messages:
        messages = [messages[0]] + [
            m for m in resume_messages if isinstance(m, dict) and m.get("role") != "system"
        ]

    full_prompt = _attach_files_to_prompt(prompt, files, abs_workdir)
    messages.append({"role": "user", "content": full_prompt})

    ctx = AgentContext(workdir=abs_workdir)
    ctx.mode = mode
    ctx.session_id = active_sid
    mcp_started = False
    mcp_errors: List[str] = []
    runner = AgentRunner(ctx=ctx, mcp_client=mcp_client, ask_handler=ask_handler)
    runner.guard = runner_guard
    # One id for the whole run: OpenCode routes by it, and a new one per request loses the prompt cache.
    gen_params = {**gen_params, "session_id": active_sid}

    native_tools = get_native_tool_schemas(can_ask=ask_handler is not None)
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
    stop_reason = ""
    turn_limit = max(0, int(max_turns or 0))
    started_at = time.monotonic()
    last_signature = ""
    schema_failures = 0
    repeats = 0

    def _should_stop() -> str:
        if is_aborted is not None and is_aborted():
            return "stopped"
        if max_seconds and time.monotonic() - started_at >= float(max_seconds):
            return "time"
        return ""

    def _filter_calls(raw_calls: List[Tuple[str, Dict[str, Any]]]) -> Tuple[List[Tuple[str, Dict[str, Any]]], List[Tuple[str, Dict[str, Any], str]]]:
        permitted: List[Tuple[str, Dict[str, Any]]] = []
        blocked: List[Tuple[str, Dict[str, Any], str]] = []
        for t_name, t_args in raw_calls:
            low = str(t_name or "").strip().lower()
            # "mcp" in either list covers every tool of every MCP server.
            names = {low, "mcp"} if _is_mcp_tool(low) else {low}
            if (allowed_set and not names & allowed_set) or names & disallowed_set:
                blocked.append((t_name, t_args, f"Tool '{t_name}' is not allowed by CLI policy."))
            elif tool_guard is not None and (why := tool_guard(t_name, t_args)):
                blocked.append((t_name, t_args, why))
            else:
                permitted.append((t_name, t_args))
        return permitted, blocked

    def _tool_finished(name: str, args: str, res: Any) -> None:
        ok = bool(res.get("success", res.get("ok", True))) if isinstance(res, dict) else True
        _emit("tool_end", tool=name, ok=ok)
        if on_tool_result is not None:
            on_tool_result(name, args, res)

    ctx.is_aborted = lambda: bool(_should_stop())
    auto_tests = AutoTests(
        abs_workdir, settings.config, ctx.is_aborted,
        on_start=lambda cmd: _emit("tool_start", tool="tests", args={"cmd": cmd}),
        on_finish=lambda cmd, res: _emit("tool_end", tool="tests", ok=res["success"]),
        may_run=lambda cmd: bool(_filter_calls([("command", {"cmd": cmd})])[0]) and runner.may_run_command(cmd, ask=False),
    )

    auto_tests.enabled = auto_tests.enabled and auto_tests_enabled

    try:
        for turn_idx in (range(turn_limit) if turn_limit else itertools.count()):
            stop_reason = _should_stop()
            if stop_reason:
                break
            _emit("turn_start", turn=turn_idx + 1, session_id=active_sid)
            resp_text, _thinking, step_usage = call_model_step(
                prov,
                mod,
                messages,
                api_key=api_key,
                gen_params=gen_params,
                native_tools=native_tools,
                on_token=(lambda tok: _emit("text", delta=tok)) if on_event else None,
                is_aborted=(lambda: bool(_should_stop())),
                completion_fn=completion_fn,
                on_tool_call=runner.early_tools(lambda name, args: bool(_filter_calls([(name, args)])[0])),
            )
            if completion_fn is not None or prov not in _FREE_PROVIDERS:
                total_cost_usd += _estimate_step_cost_usd(step_usage, messages, resp_text)
            stop_reason = _should_stop()
            if stop_reason:
                # The reply was cut off; running half a tool call is worse than none.
                break
            if resp_text.lstrip().startswith(_MODEL_ERRORS):
                # The model clients return their errors as if they were an answer.
                error_msg = resp_text.strip()
                _emit("error", error=error_msg)
                break
            tool_calls = runner.parse_xml_tool_calls(resp_text)
            clean_text = _strip_xml_tool_calls_clean(resp_text).strip()
            if clean_text:
                final_text = clean_text

            if not tool_calls:
                messages.append({"role": "assistant", "content": resp_text})
                _emit("turn_end", turn=turn_idx + 1, cost_usd=round(total_cost_usd, 6))
                feedback = auto_tests.finish()
                if feedback:
                    messages.append({"role": "user", "content": feedback})
                    continue
                if json_schema:
                    try:
                        parsed = _extract_json_value(final_text)
                        err = _validate_against_schema(parsed, json_schema)
                        if err:
                            raise ValueError(err)
                        structured_output = parsed
                    except Exception as schema_exc:
                        schema_failures += 1
                        if schema_failures <= 5 and (not turn_limit or turn_idx + 1 < turn_limit):
                            messages.append({
                                "role": "user",
                                "content": f"Your previous output did not match the required JSON Schema ({schema_exc}). Return ONLY valid JSON matching the schema.",
                            })
                            continue
                        error_msg = f"JSON schema validation failed: {schema_exc}"
                break

            permitted_calls, blocked_calls = _filter_calls(tool_calls)
            tool_results: List[Tuple[str, Dict[str, Any], Any]] = []
            for b_name, b_args, b_why in blocked_calls:
                err_res = {"success": False, "error": b_why}
                executed_tools.append({"tool": b_name, "args": b_args, "ok": False})
                tool_results.append((b_name, b_args, err_res))
                _emit("tool_end", tool=b_name, ok=False, error=err_res["error"])

            if not mcp_started and any(_is_mcp_tool(str(n or "").strip().lower()) for n, _ in permitted_calls):
                mcp_started = True
                mcp_errors = _connect_mcp(mcp_client, settings.base_dir, mcp_servers)
                for problem in mcp_errors:
                    _emit("mcp_error", error=problem)

            auto_tests.before_tools(permitted_calls)
            if permitted_calls:
                batch_res = execute_tool_batch(
                    runner,
                    permitted_calls,
                    ctx=ctx,
                    ask=False,
                    on_tool_start=(lambda n, a: _emit("tool_start", tool=n, args=a)) if on_event else None,
                    on_tool_finish=_tool_finished if on_event or on_tool_result else None,
                    approve_fn=approve_fn,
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

            signature = _turn_signature(tool_results)
            repeats = repeats + 1 if signature == last_signature else 1
            last_signature = signature
            if repeats == _STALL_NUDGE:
                messages.append({
                    "role": "user",
                    "content": "You have repeated the same tool calls with the same results several times. "
                               "Try a different approach, or finish and report what is blocking you.",
                })
            elif repeats >= _STALL_STOP:
                stop_reason = "stalled"
                break

            if on_checkpoint is not None:
                on_checkpoint(messages, total_cost_usd)

            if max_budget_usd and float(max_budget_usd) > 0 and total_cost_usd >= float(max_budget_usd):
                budget_exceeded = True
                stop_reason = "budget"
                error_msg = f"Budget limit exceeded (${total_cost_usd:.4f} >= ${float(max_budget_usd):.4f})."
                _emit("error", error=error_msg)
                break

        if not stop_reason and error_msg is None:
            auto_tests.finish()  # a turn limit can end the loop right after a change

        if stop_reason and error_msg is None:
            error_msg = {
                "stopped": "Stopped by the user.",
                "time": "Time limit reached.",
                "stalled": "Stopped: the agent kept repeating the same step without progress.",
            }.get(stop_reason, stop_reason)
            _emit("error", error=error_msg)

        if save_session:
            sm.save_session(
                session_id=active_sid,
                messages=messages,
                model_id=mod or prov,
                title=(title or "").strip() or clean_title_from_prompt(prompt),
                workdir=abs_workdir,
                agent_mode=mode,
            )
    except Exception as exc:
        error_msg = str(exc)
        _emit("error", error=error_msg)
    finally:
        mcp_client.stop_all()
        if on_messages is not None:
            on_messages(messages)

    result: Dict[str, Any] = {
        "ok": error_msg is None,
        "session_id": active_sid,
        "provider": prov,
        "model": mod,
        "response": final_text,
        "tool_calls": executed_tools,
        "cost_usd": round(total_cost_usd, 6),
        "budget_exceeded": budget_exceeded,
        "stop_reason": stop_reason,
        "error": error_msg,
    }
    if auto_tests.status:
        result["tests"] = {"status": auto_tests.status, "summary": auto_tests.summary}
    if mcp_errors:
        result["mcp_errors"] = mcp_errors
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
        if result.get("tests"):
            print(result["tests"]["summary"], file=sys.stderr)
        for problem in result.get("mcp_errors") or []:
            print(f"MCP: {problem}", file=sys.stderr)
        if result.get("error"):
            print(f"Error: {result['error']}", file=sys.stderr)
    return 0 if result.get("ok") else 1
