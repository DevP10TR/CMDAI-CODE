"""Shared core agent-loop helpers for headless CLI and Web/Desktop SessionRuntime."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from .history_trim import trim_for_request
from .providers import stream_chat_completion


READ_ONLY_TOOLS = frozenset({
    "read",
    "ls",
    "glob",
    "search",
    "code_search",
    "git_status",
    "git_diff",
    "web_search",
    "fetch_url",
    "grep",
})

MUTATING_TOOLS = frozenset({
    "write",
    "edit",
    "multi_edit",
    "command",
    "shell",
    "bash",
    "terminal",
    "sh",
    "cmd",
    "run_command",
    "exec",
    "powershell",
    "pwsh",
})

_INTENT_PHRASES = (
    "zakładam", "tworzę", "zaczynam", "rozpoczynam", "będę", "zaraz",
    "najpierw", "muszę", "potrzebuję", "zanim", "przygotowuję", "planuję",
    "zrobię", "wdrażam", "dodaję", "sprawdzę", "sprawdzam", "zobaczę",
    "zobaczmy", "sprawdźmy", "przejrzę", "przeszukam", "odczytam", "otworzę",
    "zerknę", "zbadam", "przeanalizuję", "przeanalizujmy", "zacznę",
    "uruchamiam", "wywołuję", "deleguję", "przekazuję", "odpalam",
    "let me check", "let me look", "let me inspect", "let me examine",
    "let's check", "let's inspect", "let's look", "i need to", "first i need",
    "before i can", "i will check", "i'll check", "i will inspect", "i'll inspect",
    "first, i'll", "first, let me", "i will create", "i'll create",
    "i am going to", "i'm going to", "setting up", "creating a", "starting by",
    "checking the", "inspecting the", "exploring the",
)

_ACTION_TRIGGERS = (
    "start", "zrób", "stwórz", "napisz", "dodaj", "todo", "plan", "popraw",
    "napraw", "zmień", "edytuj", "usuń", "znajdź", "przejrzyj", "przejżyj",
    "implement", "create", "make", "fix", "edit", "update", "wywołaj", "uruchom",
    "oceń", "przeanalizuj", "sprawdź", "subagent", "przetestuj", "test", "debug",
)


def is_premature_intent_stop(
    clean_text: str,
    last_user_prompt: str = "",
    *,
    turn: int = 1,
    tools_ran_this_turn: int = 0,
) -> bool:
    """Return True when the model only announced an intent to inspect/act without emitting a tool call."""
    c_str = str(clean_text or "").strip()
    if not c_str:
        return False
    c_low = c_str.lower().lstrip("*-•> \t")
    padded = f" {c_low} "
    has_intent = (
        c_str.endswith(":")
        or any(c_low.startswith(p) or f" {p} " in padded for p in _INTENT_PHRASES)
    )
    if has_intent and len(c_str) <= 750 and c_str.count("\n") <= 10:
        return True
    u_low = str(last_user_prompt or "").lower()
    has_action = bool(u_low and any(t in u_low for t in _ACTION_TRIGGERS))
    if turn == 1 and tools_ran_this_turn == 0 and has_action and len(c_str) < 350:
        return True
    return False


def call_model_step(
    provider_id: str,
    model_id: str,
    messages: List[Dict[str, Any]],
    api_key: str = "",
    gen_params: Optional[Dict[str, Any]] = None,
    *,
    native_tools: Optional[List[Dict[str, Any]]] = None,
    on_token: Optional[Callable[[str], None]] = None,
    on_thinking: Optional[Callable[[str], None]] = None,
    is_aborted: Optional[Callable[[], bool]] = None,
    completion_fn: Optional[Callable[[str, str, List[Dict[str, Any]]], Tuple[str, str]]] = None,
    on_tool_call: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> Tuple[str, str, Dict[str, Any]]:
    """Invoke a single model turn via completion_fn, local_gguf, or HTTP stream_chat_completion."""
    params = dict(gen_params or {})
    step_usage: Dict[str, Any] = {}
    messages, _ = trim_for_request(messages, provider_id)

    if completion_fn is not None:
        resp_text, think_text = completion_fn(provider_id, model_id, messages)
        return str(resp_text or ""), str(think_text or ""), step_usage

    if provider_id == "local_gguf":
        from .engine import SimpleGGUFLoader

        loader = SimpleGGUFLoader()
        ok, err = loader.ensure_loaded(model_id)
        if not ok:
            raise RuntimeError(err or f"Failed to load local GGUF model: {model_id}")
        chunks: List[str] = []
        for chunk in loader.stream_chat(
            messages=messages,
            temperature=float(params.get("temperature", 0.3)),
            max_tokens=int(params.get("max_tokens") or 2048),
            model_filename=model_id,
        ):
            if is_aborted and is_aborted():
                break
            chunks.append(chunk)
            if on_token:
                on_token(chunk)
        return "".join(chunks), "", step_usage

    resp, think = stream_chat_completion(
        provider_id=provider_id,
        model_id=model_id,
        messages=messages,
        api_key=api_key,
        generation_params=params,
        on_token=on_token,
        on_thinking=on_thinking,
        is_aborted=is_aborted,
        on_usage=step_usage.update,
        tools=native_tools if provider_id not in ("local_gguf", "localllmapi") else None,
        on_tool_call=on_tool_call,
    )
    return str(resp or ""), str(think or ""), step_usage


def execute_tool_batch(
    runner: Any,
    tool_calls: List[Tuple[str, Dict[str, Any]]],
    ctx: Any = None,
    *,
    on_tool_start: Optional[Callable[[str, str], None]] = None,
    on_tool_finish: Optional[Callable[[str, str, Any], None]] = None,
    ask: bool = False,
    is_aborted: Optional[Callable[[], bool]] = None,
    approve_fn: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
) -> List[Tuple[str, Dict[str, Any], Any]]:
    """Execute read-only tool batches in parallel, or mutating calls sequentially."""
    results: List[Tuple[str, Dict[str, Any], Any]] = []
    if not tool_calls:
        return results

    def _run_one(name: str, args: Dict[str, Any]) -> Any:
        try:
            return runner.execute_tool(name, args, ctx=ctx, ask=ask, notify=False)
        except TypeError:
            return runner.execute_tool(name, args)

    if len(tool_calls) > 1 and all(t_name in READ_ONLY_TOOLS for t_name, _ in tool_calls):
        for t_name, t_args in tool_calls:
            if on_tool_start:
                on_tool_start(t_name, str(t_args))
        with ThreadPoolExecutor(max_workers=min(6, len(tool_calls))) as pool:
            futures = [(t_name, t_args, pool.submit(_run_one, t_name, t_args)) for t_name, t_args in tool_calls]
            for t_name, t_args, fut in futures:
                if is_aborted and is_aborted():
                    break
                res = fut.result()
                if on_tool_finish:
                    on_tool_finish(t_name, str(t_args), res)
                results.append((t_name, t_args, res))
        return results

    for t_name, t_args in tool_calls:
        if is_aborted and is_aborted():
            break
        if approve_fn is not None and str(t_name or "").lower() in MUTATING_TOOLS:
            if not approve_fn(t_name, t_args):
                res = {"success": False, "error": "Declined by user."}
                if on_tool_finish:
                    on_tool_finish(t_name, str(t_args), res)
                results.append((t_name, t_args, res))
                continue
        if on_tool_start:
            on_tool_start(t_name, str(t_args))
        res = _run_one(t_name, t_args)
        if on_tool_finish:
            on_tool_finish(t_name, str(t_args), res)
        results.append((t_name, t_args, res))
    return results


def append_tool_turn_messages(
    messages: List[Dict[str, Any]],
    resp_text: str,
    native_tool_calls: Optional[List[Dict[str, Any]]],
    tool_results: List[Tuple[str, Dict[str, Any], Any]],
    *,
    strip_fn: Optional[Callable[[str], str]] = None,
    format_fn: Optional[Callable[[str, Any], str]] = None,
) -> None:
    """Append assistant(tool_calls) + role='tool' pairs when native, else XML/user fallback."""
    tcs = list(native_tool_calls or [])
    if tcs and len(tcs) == len(tool_results):
        clean_prose = strip_fn(resp_text).strip() if strip_fn else resp_text.strip()
        messages.append({
            "role": "assistant",
            "content": clean_prose,
            "tool_calls": tcs,
        })
        from ..agent.runner import strip_tool_result_hint

        for idx, (t_name, _t_args, res) in enumerate(tool_results):
            tc_id = str((tcs[idx] or {}).get("id") or f"call_{idx}")
            content_str = (
                strip_tool_result_hint(format_fn(t_name, res))
                if format_fn
                else (json.dumps(res, ensure_ascii=False) if isinstance(res, dict) else str(res))
            )
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "name": t_name,
                "content": content_str,
            })
        return

    messages.append({"role": "assistant", "content": resp_text})
    parts: List[str] = []
    for t_name, _t_args, res in tool_results:
        if format_fn:
            parts.append(format_fn(t_name, res))
        else:
            res_json = json.dumps(res, ensure_ascii=False) if isinstance(res, dict) else str(res)
            parts.append(f'<tool_result name="{t_name}">\n{res_json}\n</tool_result>')
    if parts:
        messages.append({"role": "user", "content": "\n\n".join(parts)})
