"""SessionRuntime for CMDAI CODE.

Encapsulates autonomous agent session state, message history, transcripts,
tool execution loop, and provides headless execution (e.g. `cmdai code --run <prompt>`)
independent of the Textual UI.
"""

import os
import sys
import time
import itertools
import json
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from .settings import SettingsManager
from ..agent.tools import AgentContext
from ..agent.runner import (
    AgentRunner,
    _strip_xml_tool_calls_clean,
    get_agent_system_prompt,
    has_open_steps,
    mcp_server_names,
    strip_tool_result_hint,
)
from ..agent.tool_specs import get_native_tool_schemas
from .auto_tests import AutoTests
from .agent_loop import append_tool_turn_messages, execute_tool_batch
from .history_trim import trim_for_request
from .providers import stream_chat_completion


class SessionRuntime:
    """Manages an autonomous agent session, its state, and execution loop."""

    def __init__(
        self,
        workdir: str = ".",
        provider: str = "",
        model: str = "",
        mode: str = "auto",
        api_key: str = "",
        settings_manager: Optional[SettingsManager] = None,
        ask_handler: Optional[Callable[[str, List[str], Optional[Dict[str, Any]]], str]] = None,
    ):
        self.workdir = os.path.abspath(workdir)
        self.settings = settings_manager or SettingsManager(self.workdir)

        cfg = self.settings.config
        self.current_provider = provider or cfg.get("default_provider", "openrouter")
        self.current_model_id = model or cfg.get("default_model", "")
        self.mode = mode or cfg.get("agent", {}).get("mode", "auto")
        self.api_key = api_key or self.settings.get_api_key(self.current_provider) or ""

        self.messages: List[Dict[str, Any]] = []
        self.transcript: List[Dict[str, Any]] = []
        self.abort_requested = False
        self._rule_paths: Dict[str, bool] = {}
        self._prompt_key = uuid.uuid4().hex
        # Sent with every model request; the prompt cache only works while it stays the same.
        self.session_id = uuid.uuid4().hex

        self.agent_ctx = AgentContext(workdir=self.workdir)
        self.agent_ctx.mode = self.mode
        self.agent_ctx.is_aborted = lambda: self.abort_requested
        self.agent_ctx.permissions = cfg.get("permissions")

        # Set by hosts whose chat draws ![caption](path) as a picture.
        self.shows_images = False
        self.agent_runner = AgentRunner(
            ctx=self.agent_ctx,
            ask_handler=ask_handler,
        )

    def _subagent_target(self) -> Tuple[str, str]:
        """Resolve (provider, model) for subagents from settings.subagent_model/subagent_provider."""
        raw = str(self.settings.config.get("subagent_model") or "").strip()
        sub_prov = str(self.settings.config.get("subagent_provider") or "").strip()
        if raw:
            if ":" in raw:
                p, m = raw.split(":", 1)
                if p.strip() and m.strip():
                    return p.strip(), m.strip()
            return (sub_prov or self.current_provider), raw
        return (sub_prov or self.current_provider), self.current_model_id

    def run_turn(
        self,
        user_prompt: str,
        on_token: Optional[Callable[[str], None]] = None,
        on_thinking: Optional[Callable[[str], None]] = None,
        on_tool_start: Optional[Callable[[str, str], None]] = None,
        on_tool_finish: Optional[Callable[[str, str, Dict[str, Any]], None]] = None,
        on_tool_stream: Optional[Callable[[str, str, int, str], None]] = None,
        on_subagent_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_shot_captured: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_context: Optional[Callable[[int], None]] = None,
        max_steps: int = 0,
        images: Optional[List[str]] = None,
    ) -> str:
        """Run a full autonomous agent turn for the given prompt. ``max_steps=0`` means no limit."""
        self.abort_requested = False
        if self.agent_runner is not None:
            self.agent_runner.on_shot_captured = on_shot_captured

        saved_paths: List[str] = []
        preview_urls: List[str] = []
        if images:
            from .images import encode_image_data_url, save_data_url_image

            for raw_img in images:
                sp = save_data_url_image(str(raw_img or ""))
                if sp:
                    saved_paths.append(sp)
                    prev = encode_image_data_url(sp, max_dim=512)
                    if prev:
                        preview_urls.append(prev)
                else:
                    s_raw = str(raw_img or "").strip()
                    if s_raw.lower().startswith("data:image/"):
                        saved_paths.append(s_raw)
                        prev = encode_image_data_url(s_raw, max_dim=512)
                        if prev:
                            preview_urls.append(prev)

        user_msg: Dict[str, Any] = {"role": "user", "content": user_prompt}
        if saved_paths:
            user_msg["images"] = list(saved_paths)
        self.messages.append(user_msg)

        user_tr: Dict[str, Any] = {"kind": "user", "text": user_prompt}
        if preview_urls:
            user_tr["images"] = list(preview_urls)
        self.transcript.append(user_tr)

        gen_params = {**(self.settings.config.get("generation") or {}), "session_id": self.session_id}
        final_answer = ""
        if not hasattr(self, "_session_start_hook_ctx"):
            self._session_start_hook_ctx = ""
            try:
                from .custom_extensions import run_session_start_hooks
                self._session_start_hook_ctx = run_session_start_hooks(self.workdir)
            except Exception:
                self._session_start_hook_ctx = ""
        stop_nudged = False
        checklist_open = has_open_steps(self.agent_ctx)
        auto_tests = AutoTests(
            self.workdir, self.settings.config, lambda: self.abort_requested,
            on_start=lambda cmd: on_tool_start("command", str({"cmd": cmd})) if on_tool_start else None,
            on_finish=lambda cmd, res: on_tool_finish("command", str({"cmd": cmd}), res) if on_tool_finish else None,
            may_run=lambda cmd: self.agent_runner.may_run_command(cmd, ask=False),
        )

        for step in range(max_steps) if max_steps else itertools.count():
            if self.abort_requested:
                break

            if on_context:
                # What the conversation takes before this request, results included.
                from .resource_limits import estimate_token_count
                on_context(estimate_token_count(self.messages))
            native_provider = self.current_provider not in ("local_gguf", "localllmapi")
            request_messages, _ = trim_for_request(
                self.messages, self.current_provider, self.settings.config
            )

            # Build system prompt with tools, AGENTS.md rules, and inline vision handling
            has_attached_images = any(
                isinstance(m, dict) and bool(m.get("images"))
                for m in self.messages
            )
            try:
                from .rules import extract_candidate_paths
                for _p in extract_candidate_paths(self.messages, workdir=self.workdir):
                    self._rule_paths[_p] = True
                _active_paths = list(self._rule_paths)
            except Exception:
                _active_paths = None
            sys_prompt = get_agent_system_prompt(
                self.workdir,
                mode=self.mode,
                vision=not has_attached_images,
                active_paths=_active_paths,
                native_tools=native_provider,
                session_key=self._prompt_key,
                can_ask=self.agent_runner.ask_handler is not None,
                mcp_servers=mcp_server_names(self.agent_runner.mcp),
                checklist=checklist_open,
            )
            if self.shows_images:
                sys_prompt += (
                    "\n\nSHOWING IMAGES:\n"
                    "The user's chat shows pictures. To show one (a screenshot, a chart, a design or any image file "
                    "in the project), write it in your reply on a line of its own: ![short caption](path/to/image.png). "
                    "Do this when the picture is the result or proves it, not for every screenshot you take to check "
                    "your own work. Only local image files work, and the file must already exist."
                )
            if self._session_start_hook_ctx:
                sys_prompt += f"\n\n[SESSION START HOOK CONTEXT]\n{self._session_start_hook_ctx}"
            if has_attached_images:
                sys_prompt += (
                    "\n\nATTACHED IMAGES: the user's images are already in this conversation and you can see them. "
                    "Answer from them directly; the vision tool is not needed for them."
                )

            payload_messages: List[Dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
            if has_attached_images:
                from .images import build_multimodal_content

                img_max_dim = 1024 if self.current_provider in ("localllmapi", "local_gguf") else 1600
                for wm in request_messages:
                    if isinstance(wm, dict) and wm.get("role") == "user" and wm.get("images"):
                        mm_msg = dict(wm)
                        img_list = list(wm.get("images") or [])
                        if self.current_provider == "local_gguf":
                            mm_msg["content"] = str(wm.get("content") or "") + "\n[Attached image file(s): " + ", ".join(str(p) for p in img_list) + "]"
                        else:
                            mm_msg["content"] = build_multimodal_content(
                                str(wm.get("content") or ""),
                                img_list,
                                max_dim=img_max_dim,
                            )
                        payload_messages.append(mm_msg)
                    else:
                        payload_messages.append(wm)
            else:
                payload_messages.extend(request_messages)

            native_tools = get_native_tool_schemas(
                mode=self.mode, can_ask=self.agent_runner.ask_handler is not None,
            ) if native_provider else None

            step_chunks: List[str] = []
            import re as _re
            _tool_open_re = _re.compile(r'<(?:tool:(\w+)|\|tool_call>call:(\w+)|tool_call>(?:call:)?(\w+))', _re.IGNORECASE)
            _partial_tag_re = _re.compile(r'<(?:t(?:o(?:o(?:l(?::\w*|_c(?:a(?:l(?:l)?)?)?)?)?)?)?|\|(?:t(?:o(?:o(?:l(?:_c(?:a(?:l(?:l(?:>(?:c(?:a(?:l(?:l(?::\w*)?)?)?)?)?)?)?)?)?)?)?)?)?)?)?$', _re.IGNORECASE)
            _path_re = _re.compile(r'(?:path|file_path|target_file|cmd|command)\s*[:=]\s*(?:<\|"\|>|["\'])?([^"\'<>,}\r\n]+)', _re.IGNORECASE)
            _in_tool_tag = False
            _last_stream_emit = 0.0
            _emitted_prose_len = 0

            def _step_token(token: str):
                nonlocal _in_tool_tag, _last_stream_emit, _emitted_prose_len
                step_chunks.append(token)
                joined = "".join(step_chunks)
                m = _tool_open_re.search(joined)
                if m:
                    # Flush any clean prose strictly before the tool tag
                    if not _in_tool_tag and on_token and m.start() > _emitted_prose_len:
                        on_token(joined[_emitted_prose_len:m.start()])
                        _emitted_prose_len = m.start()
                    _in_tool_tag = True
                    if on_tool_stream:
                        now = time.time()
                        if now - _last_stream_emit >= 0.12 or "\n" in token:
                            _last_stream_emit = now
                            t_name = (m.group(1) or m.group(2) or m.group(3) or "tool").lower()
                            tail = joined[m.start():]
                            pm = _path_re.search(tail)
                            t_target = pm.group(1).strip() if pm else ""
                            gt_idx = tail.find(">")
                            brace_idx = tail.find("{")
                            body_start = max(gt_idx, brace_idx)
                            body_preview = tail[body_start + 1:] if body_start >= 0 else ""
                            body_preview = body_preview.replace('<|"|>', '"')
                            lines_list = body_preview.splitlines()
                            line_count = len(lines_list)
                            clipped = "\n".join(lines_list[-16:])[-1400:]
                            on_tool_stream(t_name, t_target, line_count, clipped)
                    return
                if not _in_tool_tag and on_token:
                    # Hold back any trailing partial `<tool:` / `<|tool_call` prefix so it never leaks into chat
                    pm_part = _partial_tag_re.search(joined[_emitted_prose_len:])
                    safe_end = (_emitted_prose_len + pm_part.start()) if pm_part else len(joined)
                    if safe_end > _emitted_prose_len:
                        on_token(joined[_emitted_prose_len:safe_end])
                        _emitted_prose_len = safe_end

            step_usage: Dict[str, Any] = {}
            try:
                if self.current_provider == "local_gguf":
                    from .engine import SimpleGGUFLoader
                    loader = SimpleGGUFLoader()
                    ok, err = loader.ensure_loaded(self.current_model_id)
                    if not ok:
                        raise RuntimeError(err or f"Failed to load local GGUF model: {self.current_model_id}")
                    for chunk in loader.stream_chat(payload_messages, max_tokens=int(gen_params.get("max_tokens") or 2048)):
                        if self.abort_requested:
                            break
                        _step_token(chunk)
                    resp, think = "".join(step_chunks), ""
                else:
                    resp, think = stream_chat_completion(
                        provider_id=self.current_provider,
                        model_id=self.current_model_id,
                        messages=payload_messages,
                        api_key=self.api_key,
                        generation_params=gen_params,
                        tools=native_tools,
                        on_token=_step_token,
                        on_thinking=on_thinking,
                        on_usage=step_usage.update,
                        is_aborted=lambda: self.abort_requested,
                        on_tool_call=self.agent_runner.early_tools(),
                    )
                    from .providers import is_retryable_api_error_text, parse_fallback_model
                    fb = parse_fallback_model(
                        str(self.settings.config.get("fallback_model") or ""), self.current_provider
                    )
                    if (
                        fb
                        and fb != (self.current_provider, self.current_model_id)
                        and not self.abort_requested
                        and is_retryable_api_error_text(resp)
                    ):
                        step_chunks.clear()
                        step_usage.clear()
                        _emitted_prose_len = 0
                        _in_tool_tag = False
                        if on_token:
                            on_token(f"\n[Fallback] Primary model failed — retrying with {fb[0]}:{fb[1]}\n")
                        resp, think = stream_chat_completion(
                            provider_id=fb[0],
                            model_id=fb[1],
                            messages=payload_messages,
                            api_key=self.settings.get_api_key(fb[0]) or "",
                            generation_params=gen_params,
                            tools=native_tools,
                            on_token=_step_token,
                            on_thinking=on_thinking,
                            on_usage=step_usage.update,
                            is_aborted=lambda: self.abort_requested,
                        )
            except Exception as e:
                err_msg = f"Error during model completion: {e}"
                if on_token:
                    on_token(f"\n{err_msg}\n")
                return err_msg

            streamed_text = "".join(step_chunks)
            # CRITICAL: stream_chat_completion returns `resp` containing BOTH streamed text
            # AND synthesized XML tags for native OpenAI tool_calls (e.g. LocalLLMAPI / Gemma 4).
            # Never discard `resp` just because `streamed_text` is non-empty!
            if resp and len(resp) >= len(streamed_text):
                full_resp = resp
            else:
                full_resp = streamed_text or resp or ""
            self.transcript.append({"kind": "assistant", "text": full_resp})
            final_answer = full_resp

            # Check if assistant invoked tools (XML or synthesized native tool_calls)
            tool_calls = self.agent_runner.parse_xml_tool_calls(full_resp)
            if not tool_calls:
                self.messages.append({"role": "assistant", "content": full_resp})
                if not self.abort_requested and not stop_nudged:
                    try:
                        from .custom_extensions import run_stop_hooks
                        stop_res = run_stop_hooks(self.workdir, summary=final_answer)
                        if stop_res.get("blocked"):
                            stop_nudged = True
                            self.messages.append({
                                "role": "user",
                                "content": f"Stop hook requires action before finishing: {stop_res.get('reason', '')}",
                            })
                            continue
                    except Exception:
                        pass
                feedback = auto_tests.finish()
                if feedback:
                    self.messages.append({"role": "user", "content": feedback})
                    continue
                # No more tools called -> turn completed!
                break
            auto_tests.before_tools(tool_calls)

            # Execute consecutive read-only tools in parallel via shared agent_loop
            from .agent_loop import READ_ONLY_TOOLS
            if len(tool_calls) > 1 and all(t_name in READ_ONLY_TOOLS for t_name, _ in tool_calls):
                batch_res = execute_tool_batch(
                    self.agent_runner,
                    tool_calls,
                    ctx=self.agent_ctx,
                    on_tool_start=on_tool_start,
                    on_tool_finish=on_tool_finish,
                    ask=False,
                    is_aborted=lambda: self.abort_requested,
                )
                for t_name, _t_args, tool_res in batch_res:
                    self.transcript.append({"kind": "tool_result", "name": t_name, "result": tool_res})
                append_tool_turn_messages(
                    self.messages,
                    full_resp,
                    step_usage.get("native_tool_calls"),
                    batch_res,
                    strip_fn=_strip_xml_tool_calls_clean,
                    format_fn=self.agent_runner.format_tool_result_for_llm,
                )
            else:
                native_tcs = list(step_usage.get("native_tool_calls") or [])
                if len(native_tcs) == len(tool_calls):
                    self.messages.append({
                        "role": "assistant",
                        "content": _strip_xml_tool_calls_clean(full_resp).strip(),
                        "tool_calls": native_tcs,
                    })
                else:
                    native_tcs = []
                    self.messages.append({"role": "assistant", "content": full_resp})

                def _add_result(name: str, text: str, first: int, count: int = 1) -> None:
                    """Store the result of calls first..first+count-1 (a subagent batch shares one)."""
                    if not native_tcs:
                        self.messages.append({"role": "user", "content": text})
                        return
                    for pos in range(first, first + count):
                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": str(native_tcs[pos].get("id") or f"call_{pos}"),
                            "name": name,
                            "content": strip_tool_result_hint(text) if pos == first
                            else "Included in the combined result above.",
                        })

                idx_tc = 0
                while idx_tc < len(tool_calls):
                    if self.abort_requested:
                        break
                    t_name, t_args = tool_calls[idx_tc]

                    if t_name == "subagent":
                        # Batch consecutive <tool:subagent> calls exactly like CLI worker_mixin.py
                        batch = [t_args]
                        j_tc = idx_tc + 1
                        while j_tc < len(tool_calls) and tool_calls[j_tc][0] == "subagent":
                            batch.append(tool_calls[j_tc][1])
                            j_tc += 1
                        first_tc, idx_tc = idx_tc, j_tc

                        from ..agent.tasks import BackgroundTaskManager
                        from ..agent.runner import expand_subagent_calls
                        bg_mgr = BackgroundTaskManager.get_instance()
                        batch = expand_subagent_calls([a if isinstance(a, dict) else {} for a in batch])
                        sid_by_role: Dict[str, str] = {}
                        for n_idx, call_args in enumerate(batch, start=1):
                            r_name = str(call_args.get("role") or "Subagent")
                            g_text = str(call_args.get("goal") or "")
                            sid = f"sub_{int(time.time() * 1000) % 100000}_{step + 1}_{n_idx}"
                            call_args["_sid"] = sid
                            if not call_args.get("workdir"):
                                call_args["workdir"] = self.workdir
                            sid_by_role[r_name] = sid
                            bg_mgr.register_subagent(sid, role=r_name, task=g_text, session_id=str(getattr(self.agent_ctx, "session_id", "") or "web"))
                            if on_subagent_event:
                                on_subagent_event({
                                    "phase": "start",
                                    "id": sid,
                                    "name": r_name,
                                    "role": r_name,
                                    "goal": g_text,
                                    "status": "running",
                                    "tool": "",
                                    "arg": "",
                                    "summary": g_text[:220] or "Starting subagent...",
                                })

                        sub_provider, sub_model = self._subagent_target()
                        is_local_sub = sub_provider in ("local_gguf", "local", "llama_cpp", "ollama")

                        def _serialize_sub_events(ev_list: Any) -> List[Dict[str, Any]]:
                            out_evs: List[Dict[str, Any]] = []
                            for ev in (ev_list or []):
                                if not isinstance(ev, dict):
                                    continue
                                e_type = str(ev.get("type") or "")
                                t_nm = str(ev.get("tool") or ev.get("name") or "")
                                raw_arg = ev.get("arg") if ev.get("arg") is not None else ev.get("args")
                                if isinstance(raw_arg, dict):
                                    t_arg = str(raw_arg.get("path") or raw_arg.get("cmd") or raw_arg.get("query") or raw_arg.get("file_path") or "")
                                else:
                                    t_arg = str(raw_arg or "")
                                    if t_arg.startswith("{") and t_arg.endswith("}"):
                                        try:
                                            import ast as _ast
                                            parsed_a = _ast.literal_eval(t_arg)
                                            if isinstance(parsed_a, dict):
                                                t_arg = str(parsed_a.get("path") or parsed_a.get("cmd") or parsed_a.get("query") or parsed_a.get("file_path") or t_arg)
                                        except Exception:
                                            pass
                                t_res = ev.get("result")
                                if isinstance(t_res, dict):
                                    res_txt = str(
                                        t_res.get("content")
                                        or t_res.get("output")
                                        or t_res.get("stdout")
                                        or t_res.get("error")
                                        or json.dumps(t_res, ensure_ascii=False)[:3000]
                                    )
                                    ok_flag = bool(t_res.get("success", True)) and "error" not in t_res
                                else:
                                    res_txt = str(ev.get("output") or ev.get("content") or (t_res if t_res is not None else ""))
                                    ok_flag = bool(ev.get("success", True))
                                out_evs.append({
                                    "type": e_type or ("tool" if t_nm else "text"),
                                    "tool": t_nm,
                                    "arg": t_arg[:300],
                                    "output": res_txt[:6000],
                                    "success": ok_flag,
                                })
                            return out_evs[-40:]

                        def _on_sub_progress(prog: Any) -> None:
                            p_role = str(getattr(prog, "role", "") or "Subagent")
                            p_sid = sid_by_role.get(p_role, "")
                            cur_t = str(getattr(prog, "current_tool", "") or "")
                            cur_a = str(getattr(prog, "tool_arg", "") or "")
                            p_stat = str(getattr(prog, "status", "") or "running")
                            p_thought = str(getattr(prog, "thought", "") or "")
                            p_events = _serialize_sub_events(getattr(prog, "events", None))
                            if p_sid and cur_t:
                                bg_mgr.update_subagent_tool(p_sid, cur_t, cur_a)
                            if on_subagent_event:
                                detail = f"{cur_t} {cur_a}".strip() if cur_t else p_thought[:180]
                                on_subagent_event({
                                    "phase": "progress",
                                    "id": p_sid or p_role,
                                    "name": p_role,
                                    "role": p_role,
                                    "status": p_stat,
                                    "tool": cur_t,
                                    "arg": cur_a,
                                    "summary": detail or "Working...",
                                    "events": p_events,
                                })

                        def _sub_model_call(history: List[Dict[str, Any]], task: Any = None) -> str:
                            task_sid = (getattr(task, "context", {}) or {}).get("subagent_id", "") if task and isinstance(getattr(task, "context", None), dict) else ""
                            is_aborted_fn = lambda: (
                                self.abort_requested
                                or getattr(task, "abort_requested", False)
                                or (bool(task_sid) and bg_mgr.is_subagent_cancelled(task_sid))
                            )
                            if is_aborted_fn():
                                return ""
                            sub_params = dict(gen_params)
                            sub_params["is_subagent"] = True
                            if sub_provider == "local_gguf":
                                from .engine import SimpleGGUFLoader
                                loader = SimpleGGUFLoader()
                                ok_l, err_l = loader.ensure_loaded(sub_model)
                                if not ok_l:
                                    return f"Error loading local subagent model: {err_l}"
                                parts_l: List[str] = []
                                for ch in loader.stream_chat(history, max_tokens=int(sub_params.get("max_tokens") or 2048)):
                                    if is_aborted_fn():
                                        break
                                    parts_l.append(ch)
                                return "".join(parts_l)
                            sub_key = (
                                self.api_key
                                if sub_provider == self.current_provider
                                else (self.settings.get_api_key(sub_provider) or "")
                            )
                            txt, _ = stream_chat_completion(
                                provider_id=sub_provider,
                                model_id=sub_model,
                                messages=history,
                                api_key=sub_key,
                                generation_params=sub_params,
                                is_aborted=is_aborted_fn,
                            )
                            return txt or ""

                        try:
                            tool_res = self.agent_runner.execute_subagents(
                                batch,
                                on_progress=_on_sub_progress,
                                is_local=is_local_sub,
                                model_call=_sub_model_call,
                            )
                        except Exception as exc_sub:
                            tool_res = {"success": False, "error": str(exc_sub), "subagents": []}

                        sub_results = tool_res.get("subagents") or []
                        for call_args, ag in zip(batch, sub_results + [{}] * max(0, len(batch) - len(sub_results))):
                            r_name = str(call_args.get("role") or ag.get("role") or "Subagent")
                            sid = str(call_args.get("_sid") or ag.get("subagent_id") or sid_by_role.get(r_name, ""))
                            res_sum = str(ag.get("summary") or tool_res.get("error") or "")
                            ok_st = str(ag.get("status") or ("finished" if tool_res.get("success", True) else "failed"))
                            final_st = "finished" if ok_st in ("completed", "finished") else "failed"
                            if sid:
                                bg_mgr.finish_subagent(sid, status=final_st, result=res_sum)
                            if on_subagent_event:
                                on_subagent_event({
                                    "phase": "finish",
                                    "id": sid or r_name,
                                    "name": r_name,
                                    "role": r_name,
                                    "status": final_st,
                                    "tool": "",
                                    "arg": "",
                                    "summary": res_sum[:260] or ("Completed" if final_st == "finished" else "Failed"),
                                    "output": res_sum,
                                    "events": _serialize_sub_events(ag.get("events")),
                                    "elapsed": float(ag.get("elapsed") or 0.0),
                                })

                        if on_tool_finish:
                            roles_lbl = ", ".join(str(c.get("role") or "Subagent") for c in batch)
                            on_tool_finish("subagent", roles_lbl, tool_res)

                        formatted_res = self.agent_runner.format_tool_result_for_llm("subagent", tool_res)
                        _add_result("subagent", formatted_res, first_tc, j_tc - first_tc)
                        self.transcript.append({"kind": "tool_result", "name": "subagent", "result": tool_res})
                        continue

                    idx_tc += 1
                    if on_tool_start:
                        on_tool_start(t_name, str(t_args))

                    tool_res = self.agent_runner.execute_tool(t_name, t_args)

                    if on_tool_finish:
                        on_tool_finish(t_name, str(t_args), tool_res)

                    formatted_res = self.agent_runner.format_tool_result_for_llm(t_name, tool_res)
                    _add_result(t_name, formatted_res, idx_tc - 1)
                    self.transcript.append({"kind": "tool_result", "name": t_name, "result": tool_res})

        auto_tests.finish()  # a step limit can end the loop right after a change
        if auto_tests.summary:
            if on_token:
                on_token(f"\n\n{auto_tests.summary}")
            final_answer = f"{final_answer}\n\n{auto_tests.summary}"
            self.transcript.append({"kind": "assistant", "text": auto_tests.summary})

        try:
            from ..browser import get_browser_engine
            eng = get_browser_engine()
            if eng.running and not eng.take_control:
                eng.close()
        except Exception:
            pass

        return final_answer
