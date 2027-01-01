from ...core.children import adopt as adopt_child
import datetime
import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_RE_TOOL_WRAPPER_TAGS = re.compile(r'</?(?:tool_response|tool_call|function_call)[^>]*>', re.IGNORECASE)
_RE_TRAILING_PARTIAL_TOOL = re.compile(
    r'(?:<(?:tool:|\/tool_call:?|tool_call:?|\|tool_call>call:)[a-zA-Z0-9_-]*.*$|```(?:json)?\s*\[?\s*\{.*$|<[a-zA-Z0-9_:|/-]*$)',
    re.DOTALL | re.IGNORECASE,
)
_RE_TRAILING_SERVER_TOOL = re.compile(
    r'(?:<(?:tool:|\/tool_call:?|tool_call:?|\|tool_call>call:)[a-zA-Z0-9_-]+.*$|```(?:json)?\s*\[?\s*\{.*$)',
    re.DOTALL | re.IGNORECASE,
)
_RE_CLOSE_XML_TOOL_TAG = re.compile(r"</(?:tool:)?[a-zA-Z_][a-zA-Z0-9_]*\s*>")

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Static, TextArea

from ...agent.runner import AgentRunner
from ...agent.tools import AgentContext
from ...core.nudges import (
    ANSWER_CUT_OFF,
    EMPTY_AFTER_THINKING,
    EMPTY_AFTER_TOOLS,
    FINAL_ANSWER,
    ONLY_ANNOUNCED,
    PLANNER_HANDOFF,
    RECORD_PLAN,
    REPEATED_CALL,
    REPEATED_CALL_STOP,
    START_SUBAGENT,
    TOOL_CALL_CUT_OFF,
    TOOL_FAILED,
)
from ...core.branding import (
    CMDAI_PARTS as _CMDAI_PARTS,
    CODE_PARTS as _CODE_PARTS,
    LOGO_HERO as _LOGO_HERO,
    get_hero_logo as _get_hero_logo,
)
from ...core.capabilities import (
    ModelCapability,
    clean_model_name,
    cycle_order,
    forget_uncached_capabilities,
    get_model_capability,
    normalize_level,
)
from ...core.context_meter import ContextMeter
from ...core.engine import SimpleGGUFLoader
from ...core.providers import PROVIDERS_CATALOG, stream_chat_completion
from ...core.resource_limits import (
    build_summarization_payload,
    detect_conversation_language,
    estimate_model_memory,
    estimate_token_count,
    format_compacted_handoff,
    get_dynamic_context_limit,
    is_summarization_error_text,
    should_summarize,
)
from ...core.server import BackgroundHTTPServer
from ...core.sessions import SessionManager, transcript_from_messages
from ...core.settings import get_settings
from ...core.notifier import send_desktop_notification
from ...core.exporter import export_session_to_html
from ...core.releases import is_newer as _is_newer
from ...core.custom_extensions import (
    run_notification_hooks,
    run_permission_hooks,
    run_pre_compact_hooks,
    run_session_start_hooks,
    run_stop_hooks,
)
from ...core.handoffs import handoff_allowed, resolve_handoff_limit
from ...core.live_code import canonical_tool_name as _canonical_tool_name
from ...core.providers import TOOL_COMPLETE_PATTERNS, is_stream_tool_or_turn_complete

# Tools that may be called again with the same arguments once something changed.
_REPEATABLE_READS = frozenset({
    "read", "ls", "glob", "search", "code_search", "git_status", "git_diff", "bugs",
})
_REPEATABLE_COMMANDS = frozenset({
    "command", "shell", "bash", "terminal", "sh", "cmd", "run_command",
})

from ..modals.actions import ActionMenuModal
from ..modals.approval import EditInspectModal
from ..modals.ask import AskModal
from ..modals.commit import CommitModal
from ..modals.context import ContextInspectorModal
from ..modals.diff import DiffModal
from ..modals.files import FilePickerModal
from ..modals.plan import PlanModal
from ..modals.help import COMMANDS_DOC, HelpModal, InfoModal
from ..modals.models import ModelSelectModal
from ..modals.thinking import ThinkingModal
from ..modals.params import ParamsModal
from ..modals.sessions import SessionsModal
from ..modals.settings import LoaderModal, SettingsModal
from ..modals.stats import StatsModal
from ..modals.releases import ReleasesModal, UpdateNoticeModal
from ..styles import SWIFT_CSS
from ..widgets import (
    ApprovalBar,
    ApprovalDiffPreview,
    AssistantTurnCard,
    AutoExpandingInput,
    ClickableMessage,
    HintRow,
    ThinkingBlock,
    TodoPreviewBar,
    ToolBlock,
    UserMessageCard,
    SessionTabsBar,
    TimelineRail,
    TimelineDot,
    copy_text_to_clipboard,
)
from ...mcp.client import sanitize_name

# Logo lives in core/branding.py so the CLI can print it without Textual.
CMDAI_PARTS = _CMDAI_PARTS
CODE_PARTS = _CODE_PARTS
get_hero_logo = _get_hero_logo
LOGO_HERO = _LOGO_HERO



def _match_agents_to_calls(
    calls: List[Dict[str, Any]],
    agents: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Pair each <tool:subagent> call with the result it produced."""
    remaining = list(agents or [])
    paired: List[Dict[str, Any]] = []
    for call in (calls or []):
        role = str((call or {}).get("name") or (call or {}).get("role") or "").strip()
        match: Dict[str, Any] = {}
        for i, agent in enumerate(remaining):
            if str(agent.get("role", "")).strip() == role:
                match = agent
                del remaining[i]
                break
        paired.append(match)
    return paired


def _cap_live_text(text: str, limit: int = 6000) -> str:
    """Keep only the tail of a streaming body for the live preview.

    A 1600-line write is ~100 KB. Passing the whole thing to the widget on every
    update rebuilt a huge renderable and blocked the UI thread (the spinner
    looked frozen). The tail is what a user watches anyway.
    """
    s = str(text or "")
    if len(s) <= limit:
        return s
    # Prefer a line boundary so the preview does not start mid-token.
    cut = s[-limit:]
    nl = cut.find("\n")
    if 0 <= nl < 200:
        cut = cut[nl + 1:]
    return "…\n" + cut


class WorkerMixin:
    """Mixin for CMDAICodeTUI."""

    def trigger_summarize(self, auto: bool = False, focus: str = "") -> None:
        if not self.messages:
            return

        chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
        block = ToolBlock("summarizing", "")
        block.styles.padding = (0, 3)
        block.styles.margin = (1, 0, 1, 0)  # apart from the "Done" line above
        block.set_expanded(True)
        block.auto_expanded = True
        chat_scroll.mount(block)
        chat_scroll.scroll_end(animate=False)

        try:
            pre_ctx = run_pre_compact_hooks(self.workdir, message_count=len(self.messages))
            if pre_ctx:
                self.messages.append({"role": "system", "content": f"[PRE-COMPACT HOOK]\n{pre_ctx}"})
        except Exception:
            pass
        self._compacting = True
        self._summarize_worker(block, auto, focus)


    def _summarization_target(self, phase: Optional[str] = None) -> Tuple[str, str]:
        """The model that owns the current phase (planner in plan, coder in exec)."""
        from ...core.model_labels import resolve_runtime_model

        ph = str(phase or getattr(self, "_orch_phase", "plan") or "plan").lower()
        prefer = "coder" if ph == "exec" else "planner"
        prov, mod, _label = resolve_runtime_model(
            self.current_provider, self.current_model_id, self.settings, prefer=prefer
        )
        return prov or self.current_provider, mod or self.current_model_id


    def _summary_state(self) -> Dict[str, Any]:
        """Plan/checklist/phase data that must survive compaction."""
        ctx = getattr(self, "agent_ctx", None)
        todos = list(getattr(ctx, "todo_list", None) or [])
        phase = str(getattr(self, "_orch_phase", "") or "")
        plan_text = str(getattr(self, "_active_plan_text", "") or "")
        next_step = ""
        for item in todos:
            if isinstance(item, dict):
                if item.get("done") or item.get("completed"):
                    continue
                next_step = str(item.get("text") or item.get("step") or "").strip()
            else:
                next_step = str(item or "").strip()
            if next_step:
                break
        if not next_step and phase == "plan":
            polish = False
            try:
                polish = detect_conversation_language(self.messages) == "pl"
            except Exception:
                polish = False
            next_step = "dokończ plan i wywołaj exit_plan_mode" if polish else "finish the plan and call exit_plan_mode"
        return {
            "todo_list": todos,
            "phase": phase,
            "plan_text": plan_text,
            "next_step": next_step,
        }


    def _run_summarization_call(
        self,
        payload: List[Dict[str, str]],
        on_chunk: Optional[Any] = None,
        provider_id: Optional[str] = None,
        model_id: Optional[str] = None,
    ) -> Tuple[str, str]:
        prov = provider_id or self.current_provider
        mod = model_id or self.current_model_id
        if str(prov).lower() == "orchestrator" or str(mod).startswith("orch_"):
            prov, mod = self._summarization_target()
        if str(prov).lower() == "orchestrator" or not prov or not mod:
            return "", "No usable planner/coder model is configured for this Orchestrator preset."
        api_key = self.settings.get_api_key(prov)
        try:
            if prov == "local_gguf":
                resp, _ = self.gguf_loader.stream_chat(
                    messages=payload,
                    temperature=0.3,
                    max_tokens=1536,
                    model_filename=mod,
                    on_token=on_chunk,
                )
            else:
                resp, _ = stream_chat_completion(
                    provider_id=prov,
                    model_id=mod,
                    messages=payload,
                    api_key=api_key,
                    generation_params={"temperature": 0.3, "max_tokens": 1024, "reasoning_level": "off"},
                    on_token=on_chunk,
                )
            return str(resp or ""), ""
        except Exception as exc:
            return "", str(exc)


    @work(thread=True)
    def _summarize_worker(self, tool_block: ToolBlock, auto: bool = False, focus: str = "") -> None:
        try:
            phase = str(getattr(self, "_orch_phase", "plan") or "plan")
            sum_prov, sum_mod = self._summarization_target(phase)
            ctx_limit = self._dynamic_limit(prefer=phase)
            if sum_prov == "local_gguf":
                loaded_n_ctx = int(getattr(self.gguf_loader, "current_n_ctx", 0) or 0)
                if loaded_n_ctx > 0:
                    ctx_limit = min(ctx_limit, loaded_n_ctx)
            state = self._summary_state()
            payload = build_summarization_payload(
                self.messages,
                last_modified_files=getattr(self, "_last_modified_files", None),
                max_budget_tokens=min(12000, max(2500, ctx_limit // 6)),
                todo_list=state["todo_list"],
                phase=state["phase"],
                plan_text=state["plan_text"],
                next_step=state["next_step"],
                focus=focus,
            )

            _sum_buf: List[str] = []
            _last_sum_flush = [0.0]

            def _on_sum_chunk(chunk: str) -> None:
                if not chunk:
                    return
                _sum_buf.append(chunk)
                now_s = time.monotonic()
                if now_s - _last_sum_flush[0] >= 0.04:
                    _last_sum_flush[0] = now_s
                    pending = "".join(_sum_buf)
                    _sum_buf.clear()
                    bus = getattr(self, "_ui_bus", None)
                    if bus is not None:
                        bus.post(lambda p=pending: tool_block.append_summary_chunk(p))
                    else:
                        try:
                            self.call_from_thread(tool_block.append_summary_chunk, pending)
                        except Exception:
                            pass

            summary_text, sum_err = self._run_summarization_call(
                payload,
                on_chunk=_on_sum_chunk,
                provider_id=sum_prov,
                model_id=sum_mod,
            )
            is_err = bool(sum_err) or is_summarization_error_text(summary_text)
            if is_err:
                err_detail = sum_err or (summary_text.strip()[:120] if summary_text else "Model returned empty summary.")
                try:
                    self.call_from_thread(
                        self.notify,
                        f"Summarization fallback used: {err_detail}",
                        title="Summarize",
                        severity="warning",
                        timeout=5.0,
                    )
                except Exception:
                    pass

            handoff_content = format_compacted_handoff(
                summary_text if not is_err else "",
                last_modified_files=getattr(self, "_last_modified_files", None),
                lang=detect_conversation_language(self.messages),
                todo_list=state["todo_list"],
                phase=state["phase"],
                plan_text=state["plan_text"],
                next_step=state["next_step"],
                reason=sum_err,
            )

            init_goal = ""
            if self.messages:
                raw_goal = self.messages[0].get("content", "")
                if isinstance(raw_goal, list):
                    raw_goal = " ".join(
                        str(p.get("text") or p.get("content") or "")
                        for p in raw_goal
                        if isinstance(p, dict)
                    )
                init_goal = str(raw_goal or "")[:300]
            self.messages = [
                {"role": "user", "content": "Poprzednie ustalenia i cel projektu:\n" + init_goal},
                {"role": "assistant", "content": handoff_content.strip()},
            ]
            from ...agent.runner import refresh_session_repo_map
            refresh_session_repo_map(str(getattr(self, "current_session_id", "") or ""))

            def _update_ui():
                try:
                    sum_res = {"success": True, "summary": handoff_content.strip()}
                    tool_block.finish(sum_res)
                    self._record_tool("summarizing", "", sum_res)
                    self._save_current_session()
                    if hasattr(self, "_reset_context_meter_after_compaction"):
                        self._reset_context_meter_after_compaction()
                    chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
                    chat_scroll.scroll_end(animate=False)
                    draft = getattr(self, "_post_summary_prompt", "")
                    if draft:
                        self._post_summary_prompt = ""
                        sel = "#prompt-input" if getattr(self, "in_chat_mode", False) else "#hero-prompt-input"
                        inp = self.query_one(sel, AutoExpandingInput)
                        inp.text = draft
                        inp.focus()
                    if hasattr(self, "_drain_queue_after_turn"):
                        self._compacting = False
                        self._drain_queue_after_turn(
                            str(getattr(self, "current_session_id", "") or "")
                        )
                except Exception:
                    pass

            self.call_from_thread(_update_ui)
        finally:
            self._compacting = False


    def _take_pending_images(self) -> Optional[Dict[str, Any]]:
        """Images from the last tools, as a new message for the end of the chat.

        They used to go into the user's first message. That changed the start of
        the conversation, so the server had to read all of it again.
        """
        pending = list(getattr(self.agent_ctx, "pending_images", []) or [])
        if not pending:
            return None
        try:
            vcap = self._capability()
        except Exception:
            vcap = None
        if not vcap or not vcap.vision:
            # Never block the user's image. Warn once that the model may not
            # accept it; the provider's own error will be shown if it fails.
            try:
                self.call_from_thread(
                    self.notify,
                    "This model may not support vision. Sending the image anyway.",
                    title="Vision",
                    severity="warning",
                    timeout=3.0,
                )
            except Exception:
                pass
        parts: List[Dict[str, Any]] = []
        for entry in pending:
            uri = self._image_to_data_uri(entry.get("path", ""))
            if not uri:
                continue
            q = entry.get("question", "")
            parts.append({"type": "text", "text": f"[image question] {q}".strip()})
            parts.append({"type": "image_url", "image_url": {"url": uri}})
        self.agent_ctx.pending_images.clear()
        return {"role": "user", "content": parts, "internal": True} if parts else None


    @staticmethod
    def _image_to_data_uri(path: str) -> str:
        try:
            if not path or not os.path.exists(path):
                return ""
            import base64
            try:
                from PIL import Image
                import io
                img = Image.open(path).convert("RGB")
                img.thumbnail((1568, 1568))
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=80)
                return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            except ImportError:
                import base64 as _b64
                with open(path, "rb") as f:
                    return "data:image/png;base64," + _b64.b64encode(f.read()).decode("ascii")
        except Exception:
            return ""
        return ""


    def start_generation(self, user_prompt: str, resume_existing: bool = False) -> None:
        if not resume_existing and getattr(self, "_current_assistant_card", None) is not None:
            try:
                self._current_assistant_card.clear_waiting_footer()
            except Exception:
                pass
        self.is_generating = True
        self.abort_requested = False
        try:
            self._update_meta_bars()
        except Exception:
            pass
        ui_cfg = (self.settings.config.get("ui") or {}) if hasattr(self, "settings") else {}
        self.auto_scroll_enabled = str(ui_cfg.get("scroll_on_send", "jump to latest") or "jump to latest").lower() != "keep position"
        self._last_user_scroll_time = 0.0
        self._set_follow_hint(False)

        chat_scroll = self.query_one("#chat-scroll", VerticalScroll)

        cap = self._capability()
        has_thinking_support = bool(cap and cap.thinking)

        if resume_existing:
            if self._current_assistant_card is None:
                try:
                    cards = [c for c in chat_scroll.children if isinstance(c, AssistantTurnCard)]
                    if cards:
                        self._current_assistant_card = cards[-1]
                except Exception:
                    pass

        initial_loading_msg = ""
        if resume_existing and self._current_assistant_card is not None:
            assistant_card = self._current_assistant_card
            assistant_card.resume_turn()
        else:
            assistant_card = AssistantTurnCard(
                self._display_model_name(self.current_model_id, self.current_provider),
                has_thinking=has_thinking_support,
                turn_id=self._turn_counter,
            )
            self._current_assistant_card = assistant_card
            if self.current_provider == "local_gguf":
                loaded_path = getattr(self.gguf_loader, "current_model_path", "") or ""
                active_loader = str(self.settings.config.get("active_loader", "cpu") or "cpu").strip().lower()
                loaded_req_loader = getattr(self.gguf_loader, "requested_loader", None)
                needs_load = (
                    self.gguf_loader.llm is None
                    or os.path.basename(loaded_path) != os.path.basename(self.current_model_id)
                    or (loaded_req_loader is not None and loaded_req_loader != active_loader)
                )
                if needs_load:
                    initial_loading_msg = f"Loading model ({active_loader})…"
                    assistant_card.start_loading(initial_loading_msg)
            _ = has_thinking_support
            # The first token can beat the mount; that is not a finished answer.
            assistant_card._keep_generating_on_mount = True
            chat_scroll.mount(assistant_card)

        self._scroll_chat_to_end_if_enabled(force=True)

        worker_sid = str(getattr(assistant_card, "session_id", "") or self.current_session_id)
        assistant_card.session_id = worker_sid
        self._active_generation_sessions.add(worker_sid)
        assistant_card._worker_messages = list(self.messages)
        assistant_card._worker_transcript = list(self._transcript)
        if not hasattr(self, "_active_generation_data"):
            self._active_generation_data = {}
        self._active_generation_data[worker_sid] = {
            "card": assistant_card,
            "turn_id": int(getattr(assistant_card, "turn_id", self._turn_counter) or self._turn_counter),
            "messages": assistant_card._worker_messages,
            "transcript": assistant_card._worker_transcript,
            "model_id": self.current_model_id,
            "provider_id": self.current_provider,
            "workdir": self.workdir,
            "agent_mode": self.agent_mode,
            "has_thinking": has_thinking_support,
            "started_at": float(getattr(assistant_card, "start_time", time.time()) or time.time()),
            "loading_msg": initial_loading_msg,
            "live_thinking": "",
            "thinking_started_at": 0.0,
            "thinking_finished": False,
            "live_text": "",
            "live_tool_gen": None,
            "running_tool": None,
            "running_subagents": [],
            "title": self.session_title,
            "abort_requested": False,
            "stats": dict(self.stats or {"tokens_in": 0, "tokens_out": 0, "tok_per_sec": 0.0, "tools_run": 0}),
        }

        # The prompt is on disk at once, not only after the first step.
        self._autosave_live_turns()
        self._generation_worker(assistant_card)


    @work(thread=True)
    def _generation_worker(self, assistant_card: AssistantTurnCard) -> None:
        # This run's own record. The next turn registers a new one, which is how
        # the cleanup below knows that it must leave the shared state alone.
        run_sid = str(getattr(assistant_card, "session_id", "") or getattr(self, "current_session_id", ""))
        run_info = getattr(self, "_active_generation_data", {}).get(run_sid)
        try:
            self._generation_worker_impl(assistant_card)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            try:
                worker_sid_err = getattr(assistant_card, "session_id", "")
                if self.current_session_id == worker_sid_err:
                    target_c = getattr(self, "_active_generation_data", {}).get(worker_sid_err, {}).get("card") or assistant_card
                    self.call_from_thread(target_c.update_content, f"**Execution error**: {exc}")
            except Exception:
                pass
        finally:
            superseded = (
                run_info is not None
                and getattr(self, "_active_generation_data", {}).get(run_sid) is not run_info
            )
            try:
                from ...browser import get_browser_engine
                if not superseded:
                    get_browser_engine().end_turn()
            except Exception:
                pass
            worker_sid = getattr(assistant_card, "session_id", None) or getattr(self, "current_session_id", "")
            active_c = assistant_card
            live_info: Dict[str, Any] = {}
            is_still_active_worker = True
            was_aborted = bool(
                (getattr(self, "abort_requested", False) and not superseded)
                or getattr(assistant_card, "abort_requested", False)
            )
            if superseded:
                live_info = run_info
                is_still_active_worker = False
                active_c = run_info.get("card") or assistant_card
            elif hasattr(self, "_active_generation_data") and worker_sid in self._active_generation_data:
                live_info = self._active_generation_data[worker_sid]
                was_aborted = was_aborted or bool(live_info.get("abort_requested", False))
                reg_c = live_info.get("card")
                if reg_c is not None and getattr(reg_c, "turn_id", -1) != getattr(assistant_card, "turn_id", -2):
                    is_still_active_worker = False
                else:
                    active_c = reg_c or assistant_card
                    del self._active_generation_data[worker_sid]
            was_aborted = was_aborted or bool(getattr(active_c, "abort_requested", False))

            if is_still_active_worker and worker_sid and hasattr(self, "_active_generation_sessions"):
                self._active_generation_sessions.discard(str(worker_sid))
            if self.current_session_id == worker_sid:
                if getattr(active_c, "is_generating", False) and is_still_active_worker:
                    self.call_from_thread(active_c.finish, 0.0, 0, 0.0)
                if getattr(assistant_card, "is_generating", False) and assistant_card is not active_c and not superseded:
                    self.call_from_thread(assistant_card.finish, 0.0, 0, 0.0)
            self.call_from_thread(self._update_meta_bars)
            if is_still_active_worker and self.current_session_id == worker_sid:
                self.abort_requested = False
                force_send_now = getattr(self, "_queue_send_now_sid", None) == str(worker_sid)
                if force_send_now:
                    self._queue_send_now_sid = None
                if (not was_aborted or force_send_now) and self._get_prompt_queue(worker_sid):
                    self.call_from_thread(self._drain_queue_after_turn, str(worker_sid))
            if self.current_session_id == worker_sid:
                if not live_info.get("session_saved"):
                    self.call_from_thread(self._save_current_session)
                if is_still_active_worker:
                    self.call_from_thread(self._maybe_auto_name_session)
            else:
                self._save_session_data(
                    session_id=worker_sid,
                    messages=live_info.get("messages") or getattr(assistant_card, "_worker_messages", self.messages),
                    transcript=live_info.get("transcript") or getattr(assistant_card, "_worker_transcript", self._transcript),
                    stats=live_info.get("stats"),
                    model_id=live_info.get("model_id"),
                    workdir=live_info.get("workdir"),
                    agent_mode=live_info.get("agent_mode"),
                )


    def _generation_worker_impl(
        self,
        assistant_card: AssistantTurnCard,
    ) -> None:
        start_time = time.time()
        worker_session_id = str(getattr(assistant_card, "session_id", "") or self.current_session_id)
        assistant_card.session_id = worker_session_id
        if not hasattr(assistant_card, "_worker_messages"):
            assistant_card._worker_messages = list(self.messages)
        if not hasattr(assistant_card, "_worker_transcript"):
            assistant_card._worker_transcript = list(self._transcript)
        worker_messages = assistant_card._worker_messages
        worker_transcript = assistant_card._worker_transcript
        live_state = getattr(self, "_active_generation_data", {}).get(worker_session_id)
        if not isinstance(live_state, dict):
            live_state = {}
        worker_provider = str(live_state.get("provider_id") or self.current_provider)
        worker_model_id = str(live_state.get("model_id") or self.current_model_id)
        worker_workdir = str(live_state.get("workdir") or self.workdir)
        worker_agent_mode = str(live_state.get("agent_mode") or self.agent_mode)
        orch_cfg = dict(self.settings.config.get("orchestrator") or {})
        orch_preset = (
            self.settings.get_orchestrator_preset(worker_model_id)
            if worker_provider == "orchestrator"
            else None
        )
        orch_active = bool(
            orch_preset
            and str(orch_preset.get("planner_model") or "").strip()
            and str(orch_preset.get("coder_model") or "").strip()
        )
        orch_phase = "plan" if orch_active else ""
        if orch_active:
            self._orch_phase = orch_phase or "plan"
        else:
            self._orch_phase = ""
        orch_handoff_count = 0
        orch_max_handoffs = resolve_handoff_limit(orch_preset, orch_cfg)

        def _handoff_allowed() -> bool:
            # 0 / missing means unlimited; a positive value caps the number of
            # Coder → Planner hand-backs within this turn.
            return handoff_allowed(orch_handoff_count, orch_max_handoffs)

        if orch_active and orch_preset:
            worker_provider = str(orch_preset.get("planner_provider") or worker_provider).strip() or worker_provider
            worker_model_id = str(orch_preset.get("planner_model") or worker_model_id).strip()
        worker_stats = live_state.setdefault(
            "stats",
            dict(self.stats or {"tokens_in": 0, "tokens_out": 0, "tok_per_sec": 0.0, "tools_run": 0}),
        )

        def _superseded() -> bool:
            """True once a newer turn of this session has started."""
            cur = getattr(self, "_active_generation_data", {}).get(worker_session_id)
            return bool(live_state) and cur is not live_state

        def is_worker_aborted() -> bool:
            cur_c = live_state.get("card") or assistant_card
            return bool(
                live_state.get("abort_requested", False)
                or getattr(assistant_card, "abort_requested", False)
                or getattr(cur_c, "abort_requested", False)
                or (self.current_session_id == worker_session_id and self.abort_requested and not _superseded())
            )

        def _card() -> AssistantTurnCard:
            target_tid = int(live_state.get("turn_id") or getattr(assistant_card, "turn_id", -2) or -2)
            if (
                self.current_session_id == worker_session_id
                and self._current_assistant_card is not None
                and getattr(self._current_assistant_card, "turn_id", -1) == target_tid
            ):
                return self._current_assistant_card
            active_info = getattr(self, "_active_generation_data", {}).get(worker_session_id)
            if active_info and active_info.get("card") and getattr(active_info.get("card"), "turn_id", -1) == target_tid:
                return active_info["card"]
            return assistant_card

        def _call_card(method_name: str, *args, **kwargs) -> None:
            def _runner():
                if self.current_session_id != worker_session_id:
                    return
                # Text and previews posted earlier belong before this call. Left
                # in the queue they landed in the next step as a duplicate.
                bus = getattr(self, "_ui_bus", None)
                if bus is not None:
                    bus.flush()
                c = _card()
                m = getattr(c, method_name, None)
                if m:
                    try:
                        m(*args, **kwargs)
                    except Exception:
                        pass
            self.call_from_thread(_runner)

        def _post_card(
            method_name: str,
            *args,
            coalesce_key: Optional[str] = None,
            scroll: bool = False,
            **kwargs,
        ) -> None:
            # Staleness is judged here, against this worker's own counter. The
            # card's counter restarts whenever the card is rebuilt or resumed.
            posted_epoch = kwargs.pop("gen_epoch", None)
            bus = getattr(self, "_ui_bus", None)
            if bus is None:
                _call_card(method_name, *args, **kwargs)
                if scroll and self.current_session_id == worker_session_id:
                    self.call_from_thread(self._scroll_chat_to_end_if_enabled)
                return

            def _runner() -> None:
                if self.current_session_id != worker_session_id:
                    return
                if posted_epoch is not None and posted_epoch != tool_gen_epoch[0]:
                    return
                c = _card()
                if not getattr(c, "is_generating", True):
                    return
                m = getattr(c, method_name, None)
                if m:
                    try:
                        m(*args, **kwargs)
                    except Exception:
                        pass
                self._update_bottom_token_bar()

            scroll_fn = (
                (lambda: self._scroll_chat_to_end_if_enabled() if self.current_session_id == worker_session_id else None)
                if scroll and self.current_session_id == worker_session_id
                else None
            )
            bus.post(_runner, coalesce_key=coalesce_key, scroll_fn=scroll_fn)

        def _clear_live_step_state() -> None:
            live_state["live_thinking"] = ""
            live_state["thinking_started_at"] = 0.0
            live_state["thinking_finished"] = False
            live_state["live_text"] = ""
            live_state["live_tool_gen"] = None
            live_state["running_tool"] = None

        # State for the tool call currently being written by the model. It is
        # kept across token deltas so the renderer never has to re-scan the
        # whole (possibly 100 KB) buffer on every token.
        tool_gen_state: Dict[str, Any] = {
            "name": "",
            "target": "",
            "start": -1,
            "body_start": -1,
            "scanned": 0,
            "last_render": 0.0,
            "text_len": -1,
            "is_json": False,
        }

        def _reset_tool_gen_state() -> None:
            tool_gen_state.update({
                "name": "",
                "target": "",
                "start": -1,
                "body_start": -1,
                "scanned": 0,
                "last_render": 0.0,
                "text_len": -1,
                "is_json": False,
                "xml_seq": 0,
                "first_tool_start": -1,
            })

        tool_gen_epoch = [0]

        def _prepare_next_turn() -> None:
            tool_gen_epoch[0] += 1
            _reset_tool_gen_state()
            _clear_live_step_state()
            _call_card("prepare_for_next_turn")

        def _append_to_turn(dest: List[Dict[str, Any]], items: List[Dict[str, Any]]) -> None:
            """Append to the visible history, but never after a newer message.

            A cancelled turn records its partial text a moment later, when the
            next message may already be there.
            """
            pos = len(dest)
            own = int(live_state.get("turn_id") or 0)
            while own > 0:
                newer = next(
                    (
                        i for i, entry in enumerate(dest[:pos])
                        if isinstance(entry, dict) and int(entry.get("turn_id") or 0) > own
                    ),
                    None,
                )
                if newer is None:
                    break
                pos = newer
            dest[pos:pos] = items

        def _add_message(msg: Dict[str, Any]) -> None:
            worker_messages.append(msg)
            if self.current_session_id == worker_session_id and worker_messages is not self.messages:
                if not (self.messages and self.messages[-1] == msg):
                    _append_to_turn(self.messages, [msg])

        def _add_transcript(item: Dict[str, Any]) -> None:
            worker_transcript.append(item)
            if self.current_session_id == worker_session_id and worker_transcript is not self._transcript:
                _append_to_turn(self._transcript, [item])

        def _rec_assistant(t_str: str) -> None:
            new_items: List[Dict[str, Any]] = []
            self._record_assistant_text(t_str, target_transcript=new_items)
            worker_transcript.extend(new_items)
            if self.current_session_id == worker_session_id and worker_transcript is not self._transcript:
                _append_to_turn(self._transcript, new_items)

        def _rec_tool(t_name: str, t_target: str, t_res: Any) -> None:
            new_items: List[Dict[str, Any]] = []
            self._record_tool(t_name, t_target, t_res, target_transcript=new_items)
            worker_transcript.extend(new_items)
            if self.current_session_id == worker_session_id and worker_transcript is not self._transcript:
                _append_to_turn(self._transcript, new_items)

        current_turn_id = int(getattr(assistant_card, "turn_id", -1) or self._turn_counter or 0)
        if current_turn_id > 0:
            self._capture_workspace_snapshot(current_turn_id)
        if hasattr(self, "agent_ctx") and self.agent_ctx is not None:
            saved_todos = list(getattr(self.agent_ctx, "todo_list", []) or [])
            self.agent_ctx.workdir = worker_workdir
            self.agent_ctx.current_cwd = worker_workdir
            self.agent_ctx.session_id = worker_session_id
            self.agent_ctx.is_aborted = is_worker_aborted
            self.agent_ctx.mode = "plan" if (orch_active and orch_phase == "plan") else worker_agent_mode
            if saved_todos:
                self.agent_ctx.todo_list = saved_todos
        if hasattr(self, "agent_runner") and self.agent_runner is not None:
            self.agent_runner.workdir = worker_workdir
        api_key = self.settings.get_api_key(worker_provider)
        gen_params = dict(self.settings.config.get("generation", {}) or {})
        gen_params["workdir"] = worker_workdir
        gen_params["session_id"] = worker_session_id

        meters = getattr(self, "_ctx_meters", None)
        if not isinstance(meters, dict):
            meters = self._ctx_meters = {}
        meter = meters.setdefault(worker_session_id, ContextMeter())
        native_progress_seen = [False]

        def _on_tool_start(tool_name: str, target: str) -> None:
            worker_stats["tools_run"] = worker_stats.get("tools_run", 0) + 1
            if self.current_session_id == worker_session_id:
                self.stats["tools_run"] = worker_stats["tools_run"]
            if tool_name.lower() in ("write", "edit") and target and current_turn_id > 0:
                self._snapshot_file_before_modify(current_turn_id, target.split(" (")[0].strip())
            if self._is_silent_tool_call(tool_name, target):
                # A bare <tool:mcp /> only asks which servers exist. It does
                # no work and its answer is available in the /mcp window, so a
                # card for it was noise in every single MCP turn. The model
                # still receives the full result.
                return
            tool_gen_epoch[0] += 1
            live_state["live_tool_gen"] = None
            live_state["thinking_finished"] = True
            live_state["running_tool"] = {
                "tool": tool_name,
                "target": target,
                "started_at": time.time(),
                "summary_chunks": [],
            }
            _call_card("add_tool", tool_name, target, started_at=float(live_state.get("step_started_at") or 0.0))
            if self.current_session_id == worker_session_id:
                self.call_from_thread(self._scroll_chat_to_end_if_enabled)

        # Reasoning chunks of the current step, joined only when painted.
        thinking_buf: List[List[str]] = [[]]

        def _close_live_thinking() -> None:
            """Paint the last unrendered reasoning and collapse the block."""
            if live_state.get("thinking_finished"):
                return
            live_state["thinking_finished"] = True
            if thinking_buf[0]:
                live_state["live_thinking"] = "".join(thinking_buf[0])
                _post_card(
                    "sync_thinking",
                    live_state["live_thinking"],
                    coalesce_key=f"think:{worker_session_id}",
                )
            _post_card("finish_thinking", coalesce_key=f"fin_think:{worker_session_id}")

        def _on_native_tool_progress(tool_name: str, raw_args: str, call_idx: Optional[int] = None) -> None:
            """Show a native (JSON) tool call while its arguments are streaming.

            OpenAI-compatible and Anthropic providers send tool arguments as
            deltas; before this handler the TUI saw nothing until the stream
            ended, so the card appeared after the fact with a 0.2 s timer.
            """
            name = str(tool_name or "").strip()
            if not name or is_worker_aborted():
                return
            name = _canonical_tool_name(name)
            if self._is_silent_tool_call(name, ""):
                return
            _close_live_thinking()
            args = str(raw_args or "")
            native_progress_seen[0] = True
            meter.set_live(("call", call_idx), len(args))

            target = ""
            # Require the closing quote so a half-streamed path (e.g. "E:\\...\\computer")
            # does not create a truncated target before "_use.py\"" arrives.
            _key_pat = (
                r'"(?:path|file|filePath|filepath|file_path|filename|file_name|'
                r'dest|destination|target|TargetFile|dir|directory|'
                r'cmd|command|commandLine|command_line|query|q|pattern|url)"'
            )
            m = re.search(_key_pat + r'\s*:\s*"((?:\\.|[^"\\])*)"', args, flags=re.IGNORECASE)
            if m is None and args.rstrip().endswith("}"):
                m = re.search(_key_pat + r'\s*:\s*"((?:\\.|[^"\\])*)"?', args, flags=re.IGNORECASE)
            if m:
                try:
                    target = json.loads(f'"{m.group(1)}"').strip()
                except ValueError:
                    target = m.group(1).replace('\\\\', '\\').replace('\\/', '/').strip('"\'\\')
                if (
                    target
                    and name.lower() in ("read", "write", "edit", "multi_edit", "ls", "git_diff")
                    and not os.path.isabs(target)
                ):
                    try:
                        target = os.path.normpath(os.path.join(worker_workdir, target))
                    except Exception:
                        pass

            body = ""
            from ...core.live_code import extract_code_from_tool_args

            extracted = extract_code_from_tool_args(args, is_args=name.lower() in ("write", "edit", "multi_edit"))
            if extracted is not None:
                body = extracted
            if not body:
                # Streaming JSON may not have reached the content key yet.
                # Show a placeholder instead of dumping half a JSON blob; the
                # live widget swaps it for the code as soon as it arrives.
                body = "(writing…)" if args.lstrip().startswith(("{", "[")) else args
            capped = _cap_live_text(body)
            live_state["live_tool_gen"] = (name, target, capped)
            _post_card(
                "set_generating_tool",
                name,
                target,
                capped,
                call_idx=call_idx,
                gen_epoch=tool_gen_epoch[0],
                lines=body.count("\n") + 1,
                coalesce_key=f"tool_gen:{worker_session_id}:{call_idx}",
            )

        def _on_vision_notice(message: str) -> None:
            msg = str(message or "").strip()
            if not msg:
                return
            # Show it on the last vision card; if there is none, a toast is
            # still better than dropping the information.
            _call_card("note_tool_notice", "vision", msg)
            try:
                self.call_from_thread(self._feedback, msg, "Vision", "warning", 6.0)
            except Exception:
                pass

        self._turn_diff_stats = {"added": 0, "deleted": 0}

        def _on_tool_finish(tool_name: str, target: str, res: Dict[str, Any]) -> None:
            # The next call of this answer starts its clock now.
            live_state["step_started_at"] = time.time()
            if self._is_silent_tool_call(tool_name, target):
                # No card was started, so finish_tool must not run either: with
                # nothing running it falls back to the last block and would
                # paint this result onto the previous tool.
                _rec_tool(tool_name, target, res)
                return
            if tool_name in ("write", "edit") and res.get("success"):
                p = res.get("path") or target
                if p:
                    self._last_modified_files.append(p)
                entries = res.get("diff_entries", [])
                adds = sum(1 for e in entries if len(e) > 1 and e[1] == "add")
                dels = sum(1 for e in entries if len(e) > 1 and e[1] == "del")
                if tool_name == "write" and not entries:
                    adds = len(str(res.get("content", "")).splitlines()) or 1
                self._turn_diff_stats["added"] += adds
                self._turn_diff_stats["deleted"] += dels
                if worker_agent_mode == "code" and self.current_session_id == worker_session_id:
                    unique_files = list(dict.fromkeys(self._last_modified_files))
                    cnt = len(unique_files)
                    t_adds = self._turn_diff_stats.get("added", 0)
                    t_dels = self._turn_diff_stats.get("deleted", 0)
                    live_details = {
                        "action": "edit",
                        "path": unique_files[0] if cnt == 1 else f"{cnt} files",
                        "file_count": cnt,
                        "diff_info": f"+{t_adds} -{t_dels} lines" if (t_adds or t_dels) else "",
                        "files": unique_files,
                        "lines_added": t_adds,
                        "lines_deleted": t_dels,
                        "in_progress": True,
                    }
                    def _update_live_bar(d=live_details):
                        self._post_turn_approval_active = True
                        try:
                            bar = self.query_one("#approval-bar", ApprovalBar)
                            bar.show_request(d)
                        except Exception:
                            pass
                    self.call_from_thread(_update_live_bar)
            _rec_tool(tool_name, target, res)
            tool_gen_epoch[0] += 1
            live_state["running_tool"] = None
            _call_card("finish_tool", res, tool_name=tool_name, target=target)
            if self.current_session_id == worker_session_id:
                self.call_from_thread(self._scroll_chat_to_end_if_enabled)

        def _on_shot_captured(cap: Dict[str, Any]) -> None:
            _call_card("add_shot_capture", cap)
            if self.current_session_id == worker_session_id:
                self.call_from_thread(self._scroll_chat_to_end_if_enabled)

        if self.agent_runner:
            self.agent_runner.on_tool_start = _on_tool_start
            self.agent_runner.on_tool_finish = _on_tool_finish
            self.agent_runner.on_shot_captured = _on_shot_captured
            self.agent_runner.ask_handler = self._handle_agent_ask
            self.agent_runner.provider_id = worker_provider
            self.agent_runner.model_id = worker_model_id
            if hasattr(self.agent_runner, "ctx") and self.agent_runner.ctx is not None:
                self.agent_runner.ctx.on_before_file_modify = lambda p, _tid=current_turn_id: self._snapshot_file_before_modify(_tid, p)
                self.agent_runner.ctx.on_file_check = lambda active: _call_card("set_checking_file", active)

        if worker_provider == "local_gguf":
            loaded_path = getattr(self.gguf_loader, "current_model_path", "") or ""
            active_loader = str(self.settings.config.get("active_loader", "cpu") or "cpu").strip().lower()
            loaded_req_loader = getattr(self.gguf_loader, "requested_loader", None)
            needs_load = (
                self.gguf_loader.llm is None
                or os.path.basename(loaded_path) != os.path.basename(worker_model_id)
                or (loaded_req_loader is not None and loaded_req_loader != active_loader)
            )
            if needs_load:
                load_start = time.time()
                target_n_ctx = min(32768, self._dynamic_limit())
                loaded = self.gguf_loader.load_model(worker_model_id, n_ctx=target_n_ctx, loader_type=active_loader)
                load_elapsed = time.time() - load_start
                live_state["loading_msg"] = ""
                if not loaded:
                    err_msg = f"Model '{worker_model_id}' not found or could not be loaded."
                    live_state["live_text"] = f"**Error**: {err_msg}"
                    _call_card("finish_loading", load_elapsed)
                    _call_card("update_content", f"**Error**: {err_msg}")
                    _call_card("finish", load_elapsed, 0, 0.0)
                    self._active_generation_sessions.discard(worker_session_id)
                    return
                _call_card("finish_loading", load_elapsed)
                load_warn = getattr(self.gguf_loader, "last_load_warning", "")
                if load_warn:
                    try:
                        self.call_from_thread(
                            self.notify,
                            load_warn,
                            title="GGUF Loader Fallback",
                            severity="warning",
                            timeout=5.5,
                        )
                    except Exception:
                        pass

        turn = 0
        total_tokens = 0
        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_cached_tokens = 0
        total_reasoning_tokens = 0
        total_gen_time = 0.0
        step_records: List[Dict[str, Any]] = []
        turn_tools_start = int(worker_stats.get("tools_run", 0) or 0)
        turn_msgs_start = len(worker_messages)
        last_tool_failed = [False]
        compactions_this_turn = [0]
        last_compact_step = [-1]
        last_real_prompt_tokens = [0]
        last_real_prompt_msg_count = [0]
        had_api_err = False
        completed_subagent_roles: Dict[str, str] = {}
        tool_call_counts: Dict[str, int] = {}
        history_cleared_upto = [0]
        last_request: List[Dict[str, Any]] = []
        # Read once: the instructions must not change in the middle of a turn, or the provider's cache is lost.
        from ...agent.runner import has_open_steps
        checklist_open = has_open_steps(getattr(self, "agent_ctx", None))

        def _may_compact() -> bool:
            """Any number of times in long work, but not step after step when it no longer helps."""
            since = turn - last_compact_step[0]
            return since > (0 if compactions_this_turn[0] < 8 else 2)

        def _forget_calls(names: Optional[frozenset] = None) -> None:
            """Let these tools, or all but file changes, run again with the same arguments."""
            def _forgets(tool: str) -> bool:
                return tool not in ("write", "edit", "multi_edit") if names is None else tool in names
            for sig in [s for s in tool_call_counts if _forgets(s.split(":", 1)[0].lower())]:
                tool_call_counts.pop(sig, None)

        stop_after_subagent_repeat = [False]
        empty_after_tools_nudged = [False]
        consecutive_nudges = [0]  # messages sent to a model that stopped too early, since its last tool call
        stop_hook_nudged = [False]
        from ...core.auto_tests import AutoTests
        auto_tests = AutoTests(
            worker_workdir, self.settings.config, is_worker_aborted,
            on_start=lambda cmd: _on_tool_start("command", cmd),
            on_finish=lambda cmd, res: _on_tool_finish("command", cmd, res),
            may_run=lambda cmd: self.agent_runner is not None and self.agent_runner.may_run_command(cmd),
        )
        orch_plan_nudged = [False]
        coder_consecutive_errors = [0]
        # Plan mode is read-only for the whole turn: the Planner presents the
        # plan and the Coder is never started, even via exit_plan_mode.
        plan_only = bool(orch_active and worker_agent_mode == "plan")
        plan_delivered = [False]

        def _handoff_to_coder(plan_body: str, tool_call_ack: bool = False) -> bool:
            nonlocal orch_phase, worker_provider, worker_model_id
            p_text = str(plan_body or "").strip() or "Proceed with requested changes."
            if plan_only:
                # Publish the plan and stop. Do not switch models and do not
                # enter the exec phase while the user is in Plan mode.
                _on_tool_start("orchestrator", "Plan ready")
                _on_tool_finish("orchestrator", "Plan ready", {"success": True, "content": p_text})
                if tool_call_ack or p_text:
                    _call_card("append_text_block", p_text)
                    _add_message({"role": "assistant", "content": p_text})
                    _rec_assistant(p_text)
                _call_card("clear_generating_tool")
                plan_delivered[0] = True
                self._active_plan_text = p_text
                if self.current_session_id == worker_session_id:
                    self.call_from_thread(self._scroll_chat_to_end_if_enabled)
                self.call_from_thread(self.refresh)
                return False
            c_prov = str((orch_preset or {}).get("coder_provider") or worker_provider).strip() or worker_provider
            c_mod = str((orch_preset or {}).get("coder_model") or worker_model_id).strip() or worker_model_id
            label = f"Planner → Coder ({c_mod})"
            _on_tool_start("orchestrator", label)
            _on_tool_finish("orchestrator", label, {"success": True, "content": p_text})
            _add_message({
                "role": "user",
                "content": (
                    "<plan>\n"
                    f"{p_text}\n"
                    "</plan>\n\n"
                    "Execute the approved plan above now in Coder phase."
                ),
                "internal": True,
            })
            orch_phase = "exec"
            self._orch_phase = "exec"
            self._active_plan_text = p_text
            coder_consecutive_errors[0] = 0
            worker_provider = c_prov
            worker_model_id = c_mod
            _call_card("clear_generating_tool")
            self.call_from_thread(self.refresh)
            return True

        def _handoff_to_planner(reason_t: str, summary_t: str = "", auto_trigger: bool = False) -> bool:
            nonlocal orch_phase, orch_handoff_count, worker_provider, worker_model_id
            if not (orch_active and orch_preset and _handoff_allowed()):
                return False
            orch_handoff_count += 1
            coder_consecutive_errors[0] = 0
            p_prov = str(orch_preset.get("planner_provider") or worker_provider).strip() or worker_provider
            p_mod = str(orch_preset.get("planner_model") or worker_model_id).strip() or worker_model_id
            label = f"Coder → Planner ({p_mod})"
            _on_tool_start("orchestrator", label)
            detail_t = f"{reason_t}\n\n{summary_t}".strip() if summary_t else reason_t
            _on_tool_finish("orchestrator", label, {"success": True, "content": detail_t})
            header = (
                "[PLAN REVIEW DUE — AUTO HAND-BACK AFTER REPEATED FAILURES]"
                if auto_trigger else
                "[PLAN REVIEW DUE — CODER HANDED BACK]"
            )
            _add_message({
                "role": "user",
                "content": (
                    f"{header}\n"
                    f"Reason: {reason_t}\n"
                    + (f"Summary: {summary_t}\n" if summary_t else "")
                    + "Review what happened and call exit_plan_mode(plan=\"...\") (or <tool:exit_plan_mode>...</tool:exit_plan_mode>) with an updated plan."
                ),
                "internal": True,
            })
            orch_phase = "plan"
            self._orch_phase = "plan"
            orch_plan_nudged[0] = False
            worker_provider = p_prov
            worker_model_id = p_mod
            _call_card("clear_generating_tool")
            self.call_from_thread(self.refresh)
            return True

        while (
            not is_worker_aborted()
            and not stop_after_subagent_repeat[0]
            and not plan_delivered[0]
        ):
            turn += 1
            _reset_tool_gen_state()
            api_key = self.settings.get_api_key(worker_provider)
            if self.agent_runner:
                self.agent_runner.provider_id = worker_provider
                self.agent_runner.model_id = worker_model_id
            if self.agent_ctx is not None:
                self.agent_ctx.mode = (
                    "plan"
                    if (plan_only or (orch_active and orch_phase == "plan"))
                    else ("auto" if (orch_active and orch_phase == "exec" and worker_agent_mode == "plan") else worker_agent_mode)
                )
            if worker_provider == "local_gguf" and orch_active:
                _lp = getattr(self.gguf_loader, "current_model_path", "") or ""
                if self.gguf_loader.llm is None or os.path.basename(_lp) != os.path.basename(worker_model_id):
                    _al = str(self.settings.config.get("active_loader", "cpu") or "cpu").strip().lower()
                    self.gguf_loader.load_model(worker_model_id, n_ctx=min(32768, self._dynamic_limit()), loader_type=_al)
            effective_mode = (
                ("orchestrator_plan" if orch_phase == "plan" else "orchestrator_exec")
                if orch_active
                else worker_agent_mode
            )
            step_chunks: List[str] = []
            step_thinking: List[str] = []
            self._live_step_chunks = step_chunks
            self._live_step_thinking = step_thinking
            live_state["step_chunks"] = step_chunks
            live_state["step_thinking"] = step_thinking
            thinking_buf[0] = step_thinking
            # Recent text only: markers are looked for here, not in the whole
            # answer again on every token.
            marker_tail = [""]
            streamed_chars = [0]
            thinking_chars = [0]
            native_progress_seen[0] = False
            last_token_render = [0.0]
            step_tool_completed = [False]
            plan_forbidden_aborted = [False]
            step_usage: Dict[str, Any] = {}
            first_token_time = [0.0]
            last_token_time = [0.0]

            def _on_step_usage(u: Dict[str, Any]) -> None:
                step_usage.update(u)

            def on_token(chunk: str) -> None:
                now_t = time.time()
                if not first_token_time[0]:
                    first_token_time[0] = now_t
                last_token_time[0] = now_t
                live_state["loading_msg"] = ""
                if live_state.get("live_thinking"):
                    _close_live_thinking()
                if is_worker_aborted() or step_tool_completed[0]:
                    return
                step_chunks.append(chunk)
                streamed_chars[0] += len(chunk)
                recent = marker_tail[0] + chunk
                # The kept part starts mid-text, so a leading "." stops the
                # start-of-text anchor from matching there.
                marker_tail[0] = recent if len(recent) <= 2048 else "." + recent[-2047:]

                if (worker_agent_mode == "plan" or (orch_active and orch_phase == "plan")) and re.search(
                    r"<(?:tool:(?:write|edit|multi_edit|command|subagent|spawn_subagent|task)\b|tool_call[^>]*\b(?:write|edit|multi_edit|command|subagent|spawn_subagent|task)\b)",
                    recent,
                    re.IGNORECASE,
                ):
                    plan_forbidden_aborted[0] = True
                    step_tool_completed[0] = True
                    return

                if is_stream_tool_or_turn_complete(recent):
                    step_tool_completed[0] = True
                if native_progress_seen[0] and chunk.lstrip().startswith("<tool:"):
                    # The finished calls again, as text. Their rows are already
                    # there, and drawing them from here made a second one.
                    return
                meter.set_live("text", streamed_chars[0])

                now = time.time()
                # About 30 fps, a little slower for very long answers. The full
                # text is handed over again when the step ends.
                paint_gap = min(0.15, 0.033 + streamed_chars[0] / 1_000_000)
                paint_due = (now - last_token_render[0]) >= paint_gap or step_tool_completed[0]
                if paint_due:
                    accumulated = "".join(step_chunks)
                if server_tool_running[0]:
                    # Any text delta arriving while a server tool is running is the
                    # buffered tail of the sentence before the tool call.
                    if paint_due:
                        last_token_render[0] = now
                        pre_slice = accumulated[pre_tool_start[0]:]
                        clean_pre = self.agent_runner.strip_xml_tool_calls(pre_slice) if self.agent_runner else pre_slice
                        clean_pre = re.sub(r'</?(?:tool_response|tool_call|function_call)[^>]*>', '', clean_pre, flags=re.IGNORECASE).strip()
                        _post_card(
                            "update_pre_tool_content",
                            clean_pre,
                            coalesce_key=f"pre_tool:{worker_session_id}",
                        )
                        step_rendered[0] = len(accumulated)
                    return

                if server_tools_ran[0] > 0 and chunk.strip():
                    post_tool_text_seen[0] = True

                # Render at ~12 fps. The previous gate compared `now` against
                # a timestamp that was never updated, so every single token
                # re-scanned the whole buffer and rebuilt the preview. During a
                # long write that is quadratic and starves the UI thread: the
                # spinner stops and the card reports a fake 0.2 s.
                if paint_due:
                    last_token_render[0] = now

                    if not tool_gen_state["name"]:
                        # Look for a new tool tag only in the unscanned tail
                        # (small overlap so a tag split across chunks is seen).
                        scan_from = max(0, int(tool_gen_state["scanned"] or 0))
                        tail = accumulated[scan_from:]
                        tl_name, tl_tgt, live_content, rel_start = self._extract_live_tool_stream(
                            tail, want_offset=True
                        )
                        if tl_name:
                            tl_name = _canonical_tool_name(tl_name)
                            if (not tl_tgt) and tl_name.lower() in ("write", "edit", "read"):
                                # A bare tag is most likely an inline mention in
                                # prose, or a header whose path has not arrived
                                # yet. Arm the generation clock without drawing
                                # the live card; the real tag follows.
                                _call_card("set_generating_tool", tl_name, "", "")
                                tool_gen_state["scanned"] = max(0, len(accumulated) - 8192)
                            else:
                                abs_start = scan_from + int(rel_start)
                                if int(tool_gen_state.get("first_tool_start", -1)) < 0:
                                    tool_gen_state["first_tool_start"] = abs_start
                                is_xml_tag = abs_start < len(accumulated) and accumulated[abs_start] == "<"
                                tag_end = accumulated.find(">", abs_start) if is_xml_tag else -1
                                tool_gen_state.update({
                                    "name": tl_name,
                                    "target": tl_tgt,
                                    "start": abs_start,
                                    "body_start": (tag_end + 1) if tag_end != -1 else abs_start,
                                    "is_json": not is_xml_tag,
                                })
                                capped = _cap_live_text(live_content)
                                live_state["live_tool_gen"] = (tl_name, tl_tgt, capped)
                                xml_cidx = f"xml_{int(tool_gen_state.get('xml_seq', 0))}"
                                _post_card(
                                    "set_generating_tool",
                                    tl_name,
                                    tl_tgt,
                                    capped,
                                    call_idx=xml_cidx,
                                    gen_epoch=tool_gen_epoch[0],
                                    coalesce_key=f"tool_gen:{worker_session_id}:{xml_cidx}",
                                )
                        else:
                            # Keep a generous overlap: a fast stream can emit
                            # more than a few hundred characters between two
                            # renders, and losing a tag header here would start
                            # the tool card's clock only after the write.
                            tool_gen_state["scanned"] = max(0, len(accumulated) - 8192)

                    if tool_gen_state["name"]:
                        name = str(tool_gen_state["name"])
                        target = str(tool_gen_state["target"] or "")
                        start_at = int(tool_gen_state["start"])
                        body_start = int(tool_gen_state["body_start"])
                        if not target and start_at >= 0:
                            header = accumulated[start_at:max(start_at, body_start)]
                            _h_name, h_tgt, _h_body, _h_off = self._extract_live_tool_stream(
                                header, want_offset=True
                            )
                            if h_tgt:
                                target = h_tgt
                                tool_gen_state["target"] = h_tgt
                        # The tag header may have been incomplete when the call
                        # was first detected. Once its closing '>' arrives, the
                        # body starts after it (not after the opening '<').
                        tag_end_pos = -1
                        if 0 <= start_at < len(accumulated) and accumulated[start_at] == "<":
                            _te = accumulated.find(">", start_at)
                            if _te != -1:
                                tag_end_pos = _te
                                if body_start < _te + 1:
                                    body_start = _te + 1
                                    tool_gen_state["body_start"] = body_start
                        if (now - float(tool_gen_state["last_render"] or 0.0)) >= 0.1 or step_tool_completed[0]:
                            tool_gen_state["last_render"] = now
                            body = accumulated[body_start:] if body_start >= 0 else ""
                            if tool_gen_state.get("is_json"):
                                _j_name, _j_tgt, j_content, _j_off = self._extract_live_tool_stream(
                                    body, want_offset=True
                                )
                                if j_content:
                                    body = j_content
                            capped = _cap_live_text(body)
                            live_state["live_tool_gen"] = (name, target, capped)
                            xml_cidx = f"xml_{int(tool_gen_state.get('xml_seq', 0))}"
                            _post_card(
                                "set_generating_tool",
                                name,
                                target,
                                capped,
                                call_idx=xml_cidx,
                                gen_epoch=tool_gen_epoch[0],
                                coalesce_key=f"tool_gen:{worker_session_id}:{xml_cidx}",
                            )
                        preview = accumulated[:start_at] if start_at > 0 else ""
                        # If this XML tag has closed, advance scanned past it and reset
                        # so subsequent rapid <tool:...> tags in the same turn stream live too.
                        if not tool_gen_state.get("is_json") and start_at >= 0:
                            closed_end = -1
                            if tag_end_pos > start_at and accumulated[tag_end_pos - 1:tag_end_pos + 1] == "/>":
                                closed_end = tag_end_pos + 1
                            elif body_start > start_at:
                                close_m = _RE_CLOSE_XML_TOOL_TAG.search(
                                    accumulated, body_start
                                )
                                if close_m:
                                    closed_end = close_m.end()
                            if closed_end > start_at:
                                tool_gen_state.update({
                                    "name": "",
                                    "target": "",
                                    "start": -1,
                                    "body_start": -1,
                                    "scanned": closed_end,
                                    "is_json": False,
                                    "xml_seq": int(tool_gen_state.get("xml_seq", 0)) + 1,
                                })
                    else:
                        fts = int(tool_gen_state.get("first_tool_start", -1))
                        if fts >= 0:
                            preview = accumulated[:fts]
                        else:
                            preview = accumulated
                            if live_state.get("live_tool_gen") is not None:
                                live_state["live_tool_gen"] = None
                                _call_card("clear_generating_tool")

                    if len(preview) != int(tool_gen_state["text_len"]):
                        tool_gen_state["text_len"] = len(preview)
                        # The XML/JSON scraper is quadratic on long prose. Only
                        # run it when the text contains something that could be
                        # a tool call; plain answers can be shown as they are.
                        low_preview = preview.lower()
                        looks_like_tool = (
                            "<tool" in low_preview
                            or "|tool_call" in low_preview
                            or '"tool_name"' in low_preview
                            or '"tool"' in low_preview
                            or '"function"' in low_preview
                        )
                        clean_preview = (
                            self.agent_runner.strip_xml_tool_calls(preview)
                            if (self.agent_runner and looks_like_tool) else preview
                        )
                        clean_preview = _RE_TOOL_WRAPPER_TAGS.sub('', clean_preview)
                        clean_preview = _RE_TRAILING_PARTIAL_TOOL.sub('', clean_preview)
                        live_state["live_text"] = clean_preview
                        if int(tool_gen_state.get("first_tool_start", -1)) >= 0 or live_state.get("live_tool_gen") is not None:
                            _post_card(
                                "update_last_body",
                                clean_preview,
                                coalesce_key=f"text:{worker_session_id}",
                                scroll=True,
                            )
                        else:
                            _post_card(
                                "update_content",
                                clean_preview,
                                coalesce_key=f"text:{worker_session_id}",
                                scroll=True,
                            )
                    step_rendered[0] = len(preview) if tool_gen_state["name"] else len(accumulated)

            last_thinking_render = [0.0]
            # How much of the turn has already been rendered into the current
            # text region. A server-side tool call moves the region on, so
            # anything below this point still needs writing; anything above it
            # would be printed twice.
            step_rendered = [0]
            pre_tool_start = [0]
            server_tool_running = [False]
            server_tools_ran = [0]
            post_tool_text_seen = [False]

            def _on_server_tool(name: str, phase: str, detail: str) -> None:
                """A tool the provider ran itself, mid-turn."""
                if str(name or "").lower() == "question":
                    return
                live_state["thinking_finished"] = True
                if phase in ("running", "done", "finished", "failed"):
                    tool_gen_epoch[0] += 1
                _call_card("finish_thinking")
                if phase in ("generating", "running"):
                    accumulated_now = "".join(step_chunks)
                    pending = accumulated_now[step_rendered[0]:]
                    if pending:
                        clean_pending = self.agent_runner.strip_xml_tool_calls(pending) if self.agent_runner else pending
                        clean_pending = _RE_TOOL_WRAPPER_TAGS.sub('', clean_pending)
                        clean_pending = _RE_TRAILING_SERVER_TOOL.sub('', clean_pending)
                        _call_card("update_content", clean_pending)
                        if clean_pending.strip():
                            _rec_assistant(clean_pending.strip())
                            live_state["live_text"] = ""
                    if not server_tool_running[0]:
                        pre_tool_start[0] = step_rendered[0]
                    step_rendered[0] = len(accumulated_now)
                    server_tool_running[0] = True
                _call_card("note_server_tool", name, phase, detail)
                if phase in ("done", "finished", "failed"):
                    server_tool_running[0] = False
                    server_tools_ran[0] += 1
                    post_tool_text_seen[0] = False
                    step_rendered[0] = len("".join(step_chunks))
                    pre_tool_start[0] = step_rendered[0]
                if phase in ("done", "finished"):
                    if name.lower() in ("write", "edit") and detail:
                        tgt_f = detail.splitlines()[0].split(" (")[0].strip()
                        if tgt_f and tgt_f not in ("(no target)", "ok", "done"):
                            self._last_modified_files.append(tgt_f)
                    _rec_tool(name, detail, {"success": True, "content": detail})

            def on_thinking(chunk: str) -> None:
                now_t = time.time()
                if not first_token_time[0]:
                    first_token_time[0] = now_t
                last_token_time[0] = now_t
                if is_worker_aborted():
                    return
                # No gate on the detected capability here, on purpose. A
                # reasoning chunk arriving is the proof; the cache it would be
                # checked against is the very thing that was wrong before. And
                # this runs per delta, so a `get_model_capability` call would be
                # a cache miss on every token for a model detected mid-stream.
                live_state["loading_msg"] = ""
                if not live_state.get("thinking_started_at"):
                    live_state["thinking_started_at"] = now_t
                step_thinking.append(chunk)
                thinking_chars[0] += len(chunk)
                meter.set_live("thinking", thinking_chars[0])
                if live_state.get("thinking_finished") or step_chunks:
                    return
                now = time.time()
                if now - last_thinking_render[0] >= 0.05:
                    last_thinking_render[0] = now
                    full_think = "".join(step_thinking)
                    live_state["live_thinking"] = full_think
                    _post_card(
                        "sync_thinking",
                        full_think,
                        coalesce_key=f"think:{worker_session_id}",
                        scroll=True,
                    )

            has_attached_images = any(
                isinstance(wm, dict) and bool(wm.get("images"))
                for wm in worker_messages
            )
            try:
                has_vision = self._model_supports_vision()
            except Exception:
                has_vision = False
            # Gdy użytkownik już załączył obraz w prompcie ([image 1]), nie pokazuj w narzędziach
            # <tool:vision>, żeby model nie próbował wywoływać go zamiast od razu opisać obraz.
            tools_vision = has_vision and not has_attached_images
            agent_on = self.settings.config.get("agent", {}).get("enabled", True)
            native_provider = worker_provider not in ("local_gguf", "localllmapi")
            sys_content = "" if agent_on else self._build_base_system_prompt(
                vision=tools_vision, list_tools=not native_provider
            )
            if agent_on:
                from ...agent.runner import get_agent_system_prompt, mcp_server_names
                try:
                    from ...core.rules import extract_candidate_paths
                    _extra = list(getattr(self, "pinned_files", {}) or {}) + list(getattr(self, "_last_modified_files", []) or [])
                    # Rules stay on once a file made them apply. They used to drop
                    # out again after a few messages, which lost the rule and
                    # changed the cached prompt in the middle of the task.
                    _sticky = getattr(self, "_rule_paths", None)
                    if not isinstance(_sticky, dict):
                        _sticky = {}
                        self._rule_paths = _sticky
                    _seen_paths = _sticky.setdefault((worker_session_id, worker_workdir), {})
                    for _p in extract_candidate_paths(worker_messages, _extra, workdir=worker_workdir):
                        _seen_paths[_p] = True
                    _active_paths = list(_seen_paths)
                except Exception:
                    _active_paths = None
                prompt_mode = "plan" if (orch_active and orch_phase == "plan") else ("code" if orch_active and worker_agent_mode == "code" else worker_agent_mode)
                sys_content += get_agent_system_prompt(
                    worker_workdir, prompt_mode, vision=tools_vision, active_paths=_active_paths,
                    native_tools=native_provider, session_key=str(worker_session_id),
                    mcp_servers=mcp_server_names(getattr(self.agent_runner, "mcp", None)), checklist=checklist_open,
                )
            ss_cache = getattr(self, "_session_start_hook_cache", None)
            if not isinstance(ss_cache, dict):
                ss_cache = {}
                self._session_start_hook_cache = ss_cache
            ss_key = (worker_session_id, worker_workdir)
            if ss_key not in ss_cache and turn == 1 and len(worker_messages) <= 1:
                try:
                    ss_cache[ss_key] = run_session_start_hooks(worker_workdir)
                except Exception:
                    ss_cache[ss_key] = ""
            ss_ctx = ss_cache.get(ss_key, "")
            if ss_ctx:
                sys_content += f"\n\n[SESSION START HOOK CONTEXT]\n{ss_ctx}"
            if has_attached_images:
                sys_content += (
                    "\n\nATTACHED IMAGES: the user's images are already in this conversation and you can see them. "
                    "Answer from them directly; the vision tool is not needed for them."
                )

            if getattr(self, "pinned_files", None):
                pinned_section = ["\n\nPINNED CONTEXT FILES (/add):"]
                for p_path, p_content in self.pinned_files.items():
                    pinned_section.append(f"--- File: {p_path} ---\n{p_content}\n--- End of {p_path} ---")
                sys_content += "\n".join(pinned_section)
            from ...agent.tasks import BackgroundTaskManager
            bg_notes = BackgroundTaskManager.get_instance().get_finished_notifications(session_id=worker_session_id)
            for note in bg_notes:
                _add_message({"role": "user", "content": note})

            ctx_limit = self._dynamic_limit()
            if worker_provider == "local_gguf":
                loaded_n_ctx = int(getattr(self.gguf_loader, "current_n_ctx", 0) or 0)
                if loaded_n_ctx > 0:
                    ctx_limit = min(ctx_limit, loaded_n_ctx)

            def _extract_goal_text(msg: Dict[str, Any]) -> str:
                raw_c = msg.get("content", "") if isinstance(msg, dict) else ""
                if isinstance(raw_c, list):
                    raw_c = " ".join(
                        str(p.get("text") or p.get("content") or "")
                        for p in raw_c
                        if isinstance(p, dict)
                    )
                return str(raw_c or "")[:300]

            def _build_post_compact_tail(last_m: Optional[Dict[str, Any]], limit_toks: int) -> Dict[str, Any]:
                max_tail_chars = max(1200, (limit_toks // 3) * 4)
                if not isinstance(last_m, dict):
                    return {"role": "user", "content": "Continue the task from the compacted summary above."}
                l_role = str(last_m.get("role") or "user").lower()
                raw_l = last_m.get("content", "")
                if isinstance(raw_l, list):
                    txt_l = " ".join(
                        str(p.get("text") or p.get("content") or "")
                        for p in raw_l
                        if isinstance(p, dict)
                    ).strip()
                else:
                    txt_l = str(raw_l or "")
                if len(txt_l) > max_tail_chars:
                    half = max(400, max_tail_chars // 2 - 40)
                    txt_l = f"{txt_l[:half]}\n... [TRUNCATED ({len(txt_l) - 2 * half} chars)] ...\n{txt_l[-half:]}"
                if l_role == "user" and not isinstance(raw_l, list):
                    return {"role": "user", "content": txt_l or "Continue the task."}
                if l_role == "user" and isinstance(raw_l, list):
                    return {"role": "user", "content": raw_l}
                if l_role == "tool":
                    return {"role": "user", "content": f"[Latest tool result]\n{txt_l}\n\nContinue based on the summary and tool result above."}
                return {"role": "user", "content": "Continue the task from the compacted summary above."}

            def _compact_worker_messages(limit_toks: int, force_last_trim: bool = False) -> bool:
                if len(worker_messages) < 2 and not force_last_trim:
                    return False
                compactions_this_turn[0] += 1
                last_compact_step[0] = turn
                state = self._summary_state()
                live_state["live_tool_gen"] = None
                live_state["thinking_finished"] = True
                live_state["running_tool"] = {"tool": "summarizing", "target": "", "started_at": time.time(), "summary_chunks": []}
                _call_card("add_tool", "summarizing", "")
                if self.current_session_id == worker_session_id:
                    self.call_from_thread(self._scroll_chat_to_end_if_enabled)
                try:
                    history_slice = worker_messages[:-1] if len(worker_messages) > 1 else list(worker_messages)
                    compact_payload = build_summarization_payload(
                        history_slice,
                        last_modified_files=getattr(self, "_last_modified_files", None),
                        max_budget_tokens=min(12000, max(2500, limit_toks // 6)),
                        todo_list=state["todo_list"],
                        phase=state["phase"],
                        plan_text=state["plan_text"],
                        next_step=state["next_step"],
                    )
                    _auto_sum_buf: List[str] = []
                    _last_auto_sum_flush = [0.0]

                    def _on_auto_sum_chunk(chunk: str) -> None:
                        if not chunk:
                            return
                        rt = live_state.get("running_tool")
                        if isinstance(rt, dict) and rt.get("tool") == "summarizing":
                            rt.setdefault("summary_chunks", []).append(chunk)
                        _auto_sum_buf.append(chunk)
                        now_s = time.monotonic()
                        if now_s - _last_auto_sum_flush[0] >= 0.04:
                            _last_auto_sum_flush[0] = now_s
                            pending = "".join(_auto_sum_buf)
                            _auto_sum_buf.clear()
                            _post_card("append_summary_chunk", pending)

                    c_resp, _c_err = self._run_summarization_call(
                        compact_payload,
                        on_chunk=_on_auto_sum_chunk,
                        provider_id=worker_provider,
                        model_id=worker_model_id,
                    )
                    is_err = bool(_c_err) or is_summarization_error_text(c_resp)

                    handoff_content = format_compacted_handoff(
                        c_resp if not is_err else "",
                        last_modified_files=getattr(self, "_last_modified_files", None),
                        lang=detect_conversation_language(worker_messages),
                        todo_list=state["todo_list"],
                        phase=state["phase"],
                        plan_text=state["plan_text"],
                        next_step=state["next_step"],
                        reason=_c_err,
                    )
                except Exception:
                    handoff_content = format_compacted_handoff(
                        "",
                        last_modified_files=getattr(self, "_last_modified_files", None),
                        lang=detect_conversation_language(worker_messages),
                        todo_list=state["todo_list"],
                        phase=state["phase"],
                        plan_text=state["plan_text"],
                        next_step=state["next_step"],
                    )
                init_goal = _extract_goal_text(worker_messages[0]) if worker_messages else ""
                last_msg = worker_messages[-1] if worker_messages else None
                tail_msg = _build_post_compact_tail(last_msg, limit_toks)
                worker_messages[:] = [
                    {"role": "user", "content": "Poprzednie ustalenia i cel projektu:\n" + init_goal},
                    {"role": "assistant", "content": handoff_content.strip()},
                    tail_msg,
                ]
                last_real_prompt_tokens[0] = 0
                meter.forget()
                last_real_prompt_msg_count[0] = 0
                _forget_calls(_REPEATABLE_READS)
                from ...agent.runner import refresh_session_repo_map
                refresh_session_repo_map(str(worker_session_id))
                if self.current_session_id == worker_session_id:
                    self.messages = list(worker_messages)
                sum_res = {"success": True, "summary": handoff_content.strip()}
                live_state["running_tool"] = None
                _call_card("finish_tool", sum_res)
                _rec_tool("summarizing", "", sum_res)
                if self.current_session_id == worker_session_id:
                    self.call_from_thread(self._reset_context_meter_after_compaction)
                    self.call_from_thread(self._scroll_chat_to_end_if_enabled)
                return True

            shots = self._take_pending_images()
            if shots is not None:
                _add_message(shots)
            self._last_system_content = sys_content
            from ...core.history_trim import trim_for_request
            request_messages, cleared_upto = trim_for_request(
                worker_messages, worker_provider, self.settings.config
            )
            if cleared_upto != history_cleared_upto[0]:
                history_cleared_upto[0] = cleared_upto
                # The last measured size predates the clearing, and the model may
                # need to read a cleared file again.
                last_real_prompt_tokens[0] = 0
                sent = last_request + worker_messages[len(last_request):meter.count]
                meter.shrink(sent, request_messages[:len(sent)])
                _forget_calls(_REPEATABLE_READS)

            est_toks = estimate_token_count([{"role": "system", "content": sys_content}] + request_messages)
            effective_toks = est_toks
            if last_real_prompt_tokens[0] > 0:
                new_tail = request_messages[last_real_prompt_msg_count[0]:]
                delta_toks = estimate_token_count(new_tail) if new_tail else 0
                measured_toks = last_real_prompt_tokens[0] + delta_toks
                # Anthropic clears old results on its side, so only the measured
                # size tells how full the context really is.
                effective_toks = measured_toks if worker_provider == "anthropic" else max(est_toks, measured_toks)
            try:
                _sess_cfg = (self.settings.config.get("session") or {}) if getattr(self, "settings", None) else {}
                _thresh_pct = int(_sess_cfg.get("auto_compact_threshold", 85) or 85)
                _thresh_ratio = max(50, min(95, _thresh_pct)) / 100.0
            except Exception:
                _thresh_ratio = None
            if (
                _may_compact()
                and should_summarize(effective_toks, ctx_limit, threshold_ratio=_thresh_ratio)
                and len(worker_messages) > 2
            ):
                _compact_worker_messages(ctx_limit)
                request_messages, history_cleared_upto[0] = trim_for_request(
                    worker_messages, worker_provider, self.settings.config
                )

            last_request = request_messages
            payload_messages = [{"role": "system", "content": sys_content}]
            from ...core.images import build_multimodal_content
            img_max_dim = 0  # No arbitrary downscale; only the model/provider may limit it.
            if has_attached_images and not has_vision:
                try:
                    self.call_from_thread(
                        self.notify,
                        "This model may not support vision. Sending the image anyway.",
                        title="Vision",
                        severity="warning",
                        timeout=3.0,
                    )
                except Exception:
                    pass
            for wm in request_messages:
                if isinstance(wm, dict) and wm.get("role") == "user" and wm.get("images"):
                    mm_msg = dict(wm)
                    mm_msg["content"] = build_multimodal_content(
                        str(wm.get("content") or ""),
                        list(wm.get("images") or []),
                        max_dim=img_max_dim,
                    )
                    payload_messages.append(mm_msg)
                else:
                    payload_messages.append(wm)
            if orch_active and orch_phase == "plan":
                if plan_only:
                    payload_messages.append({
                        "role": "system",
                        "content": (
                            "[PLANNER, PLAN MODE] You can only read; writing, editing and commands are not available.\n"
                            "- Look at what you need, then give the user one concrete plan: files, symbols, changes, how to verify, "
                            "and what would make the plan wrong.\n"
                            "- End with the plan. It is carried out later, when the user switches to Code or Auto mode."
                        ),
                    })
                else:
                    payload_messages.append({
                        "role": "system",
                        "content": (
                            "[PLANNER] You can only read; the Coder model makes the changes from your plan.\n"
                            "- If nothing has to change, just answer the user; no hand-off.\n"
                            "- Otherwise look at what you need, write a concrete plan (files, symbols, changes, how to verify, "
                            "what would make the plan wrong) as short as the task allows, "
                            "and call exit_plan_mode(plan=\"...\") (or <tool:exit_plan_mode plan=\"...\" />) to hand off to the Coder model."
                        ),
                    })
            elif orch_active and orch_phase == "exec":
                payload_messages.append({
                    "role": "system",
                    "content": (
                        "[CODER] Carry out the Planner's <plan> in order.\n"
                        "- Settle small differences, such as a missing import or another path, yourself and go on.\n"
                        + (
                            "- Call enter_plan_mode(reason=\"...\", summary=\"...\") "
                            "(or <tool:enter_plan_mode reason=\"...\">summary</tool:enter_plan_mode>) "
                            "when a check fails twice, the plan turns out to be wrong, "
                            "or a design decision is missing."
                            if _handoff_allowed()
                            else "- You cannot hand the work back any more: finish it, or tell the user exactly what blocks you."
                        )
                    ),
                })
            elif worker_agent_mode == "plan":
                payload_messages.append({
                    "role": "system",
                    "content": (
                        "[PLAN MODE] You can only read, search the web and keep the checklist. End with the plan for the user."
                    ),
                })

            if is_worker_aborted():
                break

            step_stream_start = time.time()
            live_state["step_started_at"] = step_stream_start
            overhead = estimate_token_count([{"role": "system", "content": sys_content}])
            meter.start_step(overhead)
            try:
                if worker_provider == "local_gguf":
                    resp, think = self.gguf_loader.stream_chat(
                        messages=payload_messages,
                        temperature=gen_params.get("temperature", 0.3),
                        max_tokens=gen_params.get("max_tokens", 0),
                        on_token=on_token,
                        on_thinking=on_thinking,
                        model_filename=worker_model_id,
                        is_aborted=lambda: is_worker_aborted() or step_tool_completed[0],
                        on_usage=_on_step_usage,
                    )
                else:
                    from ...agent.tool_specs import get_native_tool_schemas
                    try:
                        # Follow the model actually serving this phase: in
                        # orchestrator mode the planner and coder can differ.
                        _vision_ok: Optional[bool] = bool(self._model_supports_vision())
                    except Exception:
                        _vision_ok = None
                    native_tools = (
                        get_native_tool_schemas(mode=effective_mode, vision=_vision_ok)
                        if worker_provider not in ("local_gguf", "localllmapi")
                        else None
                    )
                    if native_tools:
                        meter.start_step(overhead + len(json.dumps(native_tools, ensure_ascii=False)) // 4)
                    resp, think = stream_chat_completion(
                        provider_id=worker_provider,
                        model_id=worker_model_id,
                        messages=payload_messages,
                        api_key=api_key,
                        generation_params=gen_params,
                        tools=native_tools,
                        on_token=on_token,
                        on_thinking=on_thinking,
                        is_aborted=is_worker_aborted,
                        # Only a server-side-tools provider ever calls this; the
                        # shipped ones ask the model for a text tag and execute it
                        # themselves, so the hook stays silent for them.
                        on_tool=_on_server_tool,
                        on_native_tool=_on_native_tool_progress,
                        on_notice=_on_vision_notice,
                        on_usage=_on_step_usage,
                        on_tool_call=self.agent_runner.early_tools(),
                    )
                    from ...core.providers import is_retryable_api_error_text, parse_fallback_model
                    fb = parse_fallback_model(
                        str(self.settings.config.get("fallback_model") or ""), worker_provider
                    )
                    if (
                        fb
                        and fb != (worker_provider, worker_model_id)
                        and not is_worker_aborted()
                        and is_retryable_api_error_text(resp)
                    ):
                        self.call_from_thread(
                            self.notify,
                            f"Primary model failed — retrying with {fb[0]}:{fb[1]}",
                            title="Fallback Model",
                            severity="warning",
                            timeout=4.0,
                        )
                        step_chunks.clear()
                        marker_tail[0] = ""
                        streamed_chars[0] = 0
                        step_rendered[0] = 0
                        _call_card("update_content", "")
                        resp, think = stream_chat_completion(
                            provider_id=fb[0],
                            model_id=fb[1],
                            messages=payload_messages,
                            api_key=self.settings.get_api_key(fb[0]),
                            generation_params=gen_params,
                            tools=native_tools,
                            on_token=on_token,
                            on_thinking=on_thinking,
                            is_aborted=is_worker_aborted,
                            on_tool=_on_server_tool,
                            on_native_tool=_on_native_tool_progress,
                            on_notice=_on_vision_notice,
                            on_usage=_on_step_usage,
                        )
            except Exception as stream_exc:
                if not step_chunks:
                    err_text = f"⚠ API Error ({worker_provider}): {stream_exc}"
                    _clear_live_step_state()
                    _call_card("update_content", err_text)
                    _call_card("finish", 0.0, 0, 0.0)
                    _rec_assistant(err_text)
                    self.call_from_thread(self.notify, f"{err_text[:120]}...", severity="error", title="API Error", timeout=5.0)
                    had_api_err = True
                break
            step_stream_end = time.time()
            measured = not step_usage.get("estimated")
            meter.finish_step(
                int(step_usage.get("prompt_tokens") or 0) if measured else 0,
                int(step_usage.get("completion_tokens") or 0) if measured else 0,
                len(worker_messages) + 1,
            )

            if first_token_time[0] > 0 and (len(step_chunks) + len(step_thinking)) > 1:
                end_t = last_token_time[0] if last_token_time[0] > first_token_time[0] else step_stream_end
                step_gen_duration = max(0.05, end_t - first_token_time[0])
            else:
                step_gen_duration = max(0.05, step_stream_end - step_stream_start)

            step_think_text = ("".join(step_thinking) or (think if isinstance(think, str) else "") or "").strip()
            tb = getattr(_card(), "thinking_block", None) if self.current_session_id == worker_session_id else None
            t_started = float(live_state.get("thinking_started_at") or 0.0)
            think_el = float(getattr(tb, "elapsed", 0.0) or 0.0) if tb else (max(0.05, time.time() - t_started) if t_started > 0 else 0.0)
            if step_think_text and not getattr(self, "_session_flushed_on_exit", False):
                _add_transcript({"kind": "thinking", "text": step_think_text, "elapsed": think_el})
            live_state["live_thinking"] = ""
            live_state["thinking_started_at"] = 0.0
            live_state["thinking_finished"] = False

            if is_worker_aborted():
                # Keep what was already generated: dropping it left a saved
                # session holding nothing but the user's prompt.
                partial = "".join(step_chunks) or resp or ""
                partial_clean = (self.agent_runner.strip_xml_tool_calls(partial)
                                 if self.agent_runner else partial).strip()
                if partial_clean and not getattr(self, "_session_flushed_on_exit", False):
                    _add_message({"role": "assistant", "content": partial_clean})
                    _rec_assistant(partial_clean)
                _clear_live_step_state()
                break

            _call_card("finish_thinking")

            if plan_forbidden_aborted[0]:
                _clear_live_step_state()
                _call_card("clear_generating_tool")
                if orch_active and orch_phase == "plan":
                    _add_message({
                        "role": "user",
                        "content": (
                            PLANNER_HANDOFF
                        ),
                        "internal": True,
                    })
                else:
                    _add_message({
                        "role": "user",
                        "content": (
                            "PLAN MODE ACTIVE: writing, editing and commands are not available. "
                            "Record the checklist with <tool:todo action=\"set\" ... /> if it is not set yet "
                            "and present the plan to the user."
                        ),
                    })
                _prepare_next_turn()
                continue

            step_text = "".join(step_chunks) or resp or ""
            from ..widgets.helpers import classify_step_api_error
            is_api_err, is_vision_err = classify_step_api_error(step_text)
            if is_api_err:
                low_err = step_text.lower()
                is_overflow_err = any(
                    kw in low_err
                    for kw in (
                        "maximum context length",
                        "more tokens than",
                        "context_length_exceeded",
                        "too many tokens",
                        "prompt is too long",
                        "exceed context window",
                    )
                )
                if is_overflow_err and _may_compact():
                    _clear_live_step_state()
                    _call_card("finish_thinking")
                    _call_card("clear_generating_tool")
                    if _compact_worker_messages(ctx_limit, force_last_trim=True):
                        _prepare_next_turn()
                        continue
                self._active_generation_sessions.discard(worker_session_id)
                _clear_live_step_state()
                _call_card("finish_thinking")
                _call_card("clear_generating_tool")
                if is_vision_err:
                    # Only a notification. The chat keeps the model's previous
                    # answer instead of printing a localised provider error.
                    _call_card("finish", 0.0, 0, 0.0)
                    self.call_from_thread(self._update_meta_bars)
                    self.call_from_thread(
                        self.notify,
                        "This model does not support vision.",
                        title="Vision",
                        severity="warning",
                        timeout=4.0,
                    )
                    had_api_err = True
                    break
                clean_err = step_text.strip()
                if not clean_err.startswith("⚠ API Error"):
                    clean_err = f"⚠ API Error: {clean_err}"
                _call_card("update_content", clean_err)
                _call_card("finish", 0.0, 0, 0.0)
                self.call_from_thread(self._update_meta_bars)
                self.call_from_thread(self.notify, f"{clean_err[:120]}...", severity="error", title="API Error", timeout=6.0)
                _rec_assistant(clean_err)
                had_api_err = True
                break

            raw_p_tok = int(step_usage.get("prompt_tokens") or 0)
            is_est = bool(step_usage.get("estimated", False))
            if raw_p_tok > 0 and not is_est:
                step_p_tok = raw_p_tok
                last_real_prompt_tokens[0] = step_p_tok
                last_real_prompt_msg_count[0] = len(worker_messages)
            else:
                step_p_tok = raw_p_tok if raw_p_tok > 0 else estimate_token_count(payload_messages)

            combined_gen = (step_text + ("\n" + step_think_text if step_think_text else "")).strip()
            raw_c_tok = int(step_usage.get("completion_tokens") or 0)
            if raw_c_tok > 0 and not is_est:
                step_c_tok = raw_c_tok
            else:
                step_c_tok = estimate_token_count([{"content": combined_gen}]) if combined_gen else 0

            step_cached_tok = int(step_usage.get("cached_tokens") or 0)
            step_reas_tok = int(step_usage.get("reasoning_tokens") or 0)

            total_prompt_tokens += step_p_tok
            total_completion_tokens += step_c_tok
            total_cached_tokens += step_cached_tok
            total_reasoning_tokens += step_reas_tok
            total_tokens = total_prompt_tokens + total_completion_tokens
            total_gen_time += step_gen_duration

            step_records.append({
                "provider_id": worker_provider,
                "model_id": worker_model_id,
                "tokens_in": step_p_tok,
                "tokens_out": step_c_tok,
                "tokens_cached": step_cached_tok,
                "tokens_reasoning": step_reas_tok,
            })

            worker_stats["tokens_in"] = worker_stats.get("tokens_in", 0) + step_p_tok
            worker_stats["tokens_out"] = worker_stats.get("tokens_out", 0) + step_c_tok
            worker_stats["tokens_cached"] = worker_stats.get("tokens_cached", 0) + step_cached_tok
            worker_stats["tokens_reasoning"] = worker_stats.get("tokens_reasoning", 0) + step_reas_tok
            worker_stats["total_tokens"] = worker_stats["tokens_in"] + worker_stats["tokens_out"]
            if total_gen_time > 0:
                worker_stats["tok_per_sec"] = total_completion_tokens / total_gen_time
            if self.current_session_id == worker_session_id:
                self.stats.update(worker_stats)

            det_srv = getattr(self.agent_runner, "last_detached_server_tool", None) if self.agent_runner else None
            if det_srv:
                self.agent_runner.last_detached_server_tool = None
                live_state["live_tool_gen"] = None
                _call_card("clear_generating_tool")
                clean_pre_det = (self.agent_runner.strip_xml_tool_calls(step_text) if self.agent_runner else step_text).strip()
                if clean_pre_det:
                    _add_message({"role": "assistant", "content": clean_pre_det})
                    _rec_assistant(clean_pre_det)
                det_feedback = self.agent_runner.format_tool_result_for_llm("subagent", {
                    "success": True,
                    "background": True,
                    "task_id": det_srv.get("task_id", ""),
                    "roles": [det_srv.get("name", "Subagent")],
                })
                _add_message({"role": "user", "content": det_feedback})
                _prepare_next_turn()
                continue

            if not step_text.strip():
                if step_think_text and step_think_text.strip() and consecutive_nudges[0] < 3 and not is_worker_aborted():
                    # Check if the model emitted a tool tag inside reasoning/thinking
                    think_segments = self.agent_runner.parse_chronological_segments(step_think_text) if self.agent_runner else []
                    think_tools = [data for kind, data in think_segments if kind == "tool"]
                    if think_tools:
                        step_text = "\n".join(
                            m.group(0)
                            for m in re.finditer(
                                r'<(?:tool:\w+|tool_call|\|tool_call)[\s\S]*?(?:/>|</(?:tool:)?\w+>|</tool_call>|</\|tool_call>)',
                                step_think_text,
                                flags=re.IGNORECASE,
                            )
                        )
                    if not step_text.strip():
                        consecutive_nudges[0] += 1
                        _add_message({
                            "role": "assistant",
                            "content": f"<think>\n{step_think_text.strip()}\n</think>",
                        })
                        _add_message({
                            "role": "user",
                            "content": (
                                EMPTY_AFTER_THINKING
                            ),
                        })
                        _prepare_next_turn()
                        continue
                if not step_text.strip():
                    if turn == 1 and not is_worker_aborted():
                        live_state["live_text"] = "*(Model returned an empty response. Check model connection or try another model in /models)*"
                        _call_card("update_content", "*(Model returned an empty response. Check model connection or try another model in /models)*")
                    elif (
                        turn > 1
                        and not empty_after_tools_nudged[0]
                        and not is_worker_aborted()
                        and not str(getattr(_card(), "raw_text", "") or live_state.get("live_text") or "").strip()
                    ):
                        empty_after_tools_nudged[0] = True
                        if orch_active and orch_phase == "plan":
                            _add_message({
                                "role": "user",
                                "content": (
                                    PLANNER_HANDOFF
                                ),
                                "internal": True,
                            })
                        else:
                            _add_message({
                                "role": "user",
                                "content": (
                                    EMPTY_AFTER_TOOLS
                                ),
                            })
                        _prepare_next_turn()
                        continue
                    break

            if any(kw in step_text.lower() for kw in ["exceed context window", "context_length_exceeded", "maximum context length", "too many tokens"]) and _may_compact():
                compactions_this_turn[0] += 1
                last_compact_step[0] = turn
                state = self._summary_state()
                init_msg = worker_messages[0] if worker_messages else {"role": "user", "content": ""}
                last_msg = worker_messages[-1] if len(worker_messages) > 1 else {"role": "user", "content": ""}
                handoff = format_compacted_handoff(
                    "",
                    last_modified_files=getattr(self, "_last_modified_files", None),
                    lang=detect_conversation_language(worker_messages),
                    todo_list=state["todo_list"],
                    phase=state["phase"],
                    plan_text=state["plan_text"],
                    next_step=state["next_step"],
                )
                worker_messages[:] = [
                    init_msg,
                    {"role": "assistant", "content": handoff},
                    last_msg,
                ]
                if self.current_session_id == worker_session_id:
                    self.messages = list(worker_messages)
                _call_card("update_last_body", "⚠️ Wykryto przekroczenie limitu kontekstu. Pamięć podręczna została pomyślnie skompresowana i zresetowana. Kontynuuję pracę...")
                _prepare_next_turn()
                continue

            segments = self.agent_runner.parse_chronological_segments(step_text) if self.agent_runner else [("text", step_text)]
            tool_calls = [data for kind, data in segments if kind == "tool"]

            if not tool_calls:
                live_state["live_tool_gen"] = None
                _call_card("clear_generating_tool")
                clean_step = self.agent_runner.strip_xml_tool_calls(step_text) if self.agent_runner else step_text
                # Always hand the complete step to the card. Passing only the
                # unrendered tail overwrote the streamed answer with its last
                # paragraph, which is the "only one line after Done" bug.
                _call_card("update_last_body", clean_step)
                if clean_step.strip():
                    _add_message({"role": "assistant", "content": clean_step})
                    _rec_assistant(clean_step)
                    live_state["live_text"] = ""

                if last_tool_failed[0]:
                    last_tool_failed[0] = False
                    if consecutive_nudges[0] < 3 and not is_worker_aborted():
                        consecutive_nudges[0] += 1
                        _add_message({
                            "role": "user",
                            "content": TOOL_FAILED,
                        })
                        _prepare_next_turn()
                        continue

                # If the response was cut off abruptly mid-sentence, stopped right after
                # server-side tools without any concluding text, stopped right after thinking/unclosed XML,
                # or only stated an intent ("Sprawdzę najpierw..."), auto-continue rather than prematurely stopping:
                c_str = clean_step.strip()
                had_unclosed_tool_tag = bool(
                    not c_str
                    and step_text.strip()
                    and re.search(r'<(?:tool:|tool_call|\|tool_call)', step_text, flags=re.IGNORECASE)
                )
                stopped_empty_after_thinking = bool(
                    not c_str
                    and server_tools_ran[0] == 0
                    and (step_think_text and step_think_text.strip())
                )
                ends_abruptly = (
                    bool(c_str)
                    and len(c_str) > 30
                    and c_str[-1] not in ('.', '!', '?', '`', ':', '"', "'", ')', '}', ']', '>')
                    and not c_str.endswith("```")
                    and not c_str.endswith("\n")
                )
                stopped_after_server_tool = (
                    server_tools_ran[0] > 0 and not post_tool_text_seen[0]
                )
                from ...core.agent_loop import is_premature_intent_stop
                last_user_prompt = ""
                _nudge_prefixes = (
                    "<tool_response",
                    "[system",
                    "twoje poprzednie wywołanie",
                    "w trybie plan musisz",
                    "wywołaj teraz subagenta",
                    "nie zatrzymuj się na samej",
                    "kontynuuj na podstawie wykonanych",
                )
                for m in reversed(worker_messages):
                    if m.get("role") == "user" and not isinstance(m.get("content"), list):
                        cand_u = str(m.get("content", "")).strip()
                        cand_low = cand_u.lower()
                        if cand_u and not any(cand_low.startswith(p) for p in _nudge_prefixes):
                            last_user_prompt = cand_low
                            break

                action_triggers = (
                    "start", "zrób", "stwórz", "napisz", "dodaj", "todo", "plan",
                    "implement", "create", "make", "fix", "wywołaj", "uruchom",
                    "oceń", "przeanalizuj", "sprawdź", "subagent", "przetestuj",
                )
                has_action_trigger = bool(
                    last_user_prompt and any(t in last_user_prompt for t in action_triggers)
                )
                intent_only = is_premature_intent_stop(
                    c_str,
                    last_user_prompt,
                    turn=turn,
                    tools_ran_this_turn=server_tools_ran[0],
                )
                is_short_action_prompt = bool(
                    turn == 1
                    and len(c_str) < 180
                    and has_action_trigger
                    and not completed_subagent_roles
                )

                needs_plan_recording = (
                    self.agent_mode == "plan"
                    and not (orch_active and orch_phase == "plan")
                    and has_action_trigger
                    and "subagent" not in last_user_prompt
                    and not (getattr(self.agent_ctx, "todo_list", None) or [])
                    and turn <= 2
                )

                if (
                    orch_active
                    and orch_phase == "plan"
                    and has_action_trigger
                    and not is_worker_aborted()
                ):
                    if plan_only:
                        # Plan mode: the Planner's plain-text plan is the final
                        # answer. Never nudge toward, or perform, a Coder handoff.
                        if c_str:
                            plan_delivered[0] = True
                            break
                    elif not orch_plan_nudged[0] and turn < 12:
                        orch_plan_nudged[0] = True
                        _add_message({
                            "role": "user",
                            "content": (
                                PLANNER_HANDOFF
                            ),
                            "internal": True,
                            "autonomous_nudge": True,
                        })
                        _prepare_next_turn()
                        continue
                    elif orch_plan_nudged[0] and len(c_str) >= 120:
                        _handoff_to_coder(c_str)
                        _prepare_next_turn()
                        continue

                if (
                    (
                        ends_abruptly
                        or stopped_after_server_tool
                        or had_unclosed_tool_tag
                        or stopped_empty_after_thinking
                        or intent_only
                        or is_short_action_prompt
                        or needs_plan_recording
                    )
                    and consecutive_nudges[0] < 3
                    and not self.abort_requested
                ):
                    consecutive_nudges[0] += 1
                    if had_unclosed_tool_tag or stopped_empty_after_thinking:
                        if step_text.strip() and not clean_step.strip():
                            _add_message({"role": "assistant", "content": step_text.strip()})
                        nudge_content = TOOL_CALL_CUT_OFF
                    elif needs_plan_recording:
                        nudge_content = RECORD_PLAN
                    elif intent_only or is_short_action_prompt:
                        if "subagent" in last_user_prompt:
                            nudge_content = START_SUBAGENT
                        else:
                            nudge_content = ONLY_ANNOUNCED
                    else:
                        nudge_content = ANSWER_CUT_OFF
                    _add_message({
                        "role": "user",
                        "content": nudge_content,
                        "internal": True,
                        "autonomous_nudge": True,
                    })
                    _prepare_next_turn()
                    continue

                try:
                    from ...agent.tasks import BackgroundTaskManager
                    bg_mgr_end = BackgroundTaskManager.get_instance()
                    if bg_mgr_end.has_finished_notifications(session_id=worker_session_id) and not is_worker_aborted():
                        _prepare_next_turn()
                        continue
                except Exception:
                    pass

                if not is_worker_aborted() and not stop_hook_nudged[0]:
                    try:
                        stop_res = run_stop_hooks(worker_workdir, summary=clean_step)
                        if stop_res.get("blocked"):
                            stop_hook_nudged[0] = True
                            _add_message({
                                "role": "user",
                                "content": f"Stop hook blocked completion: {stop_res.get('reason', '')}",
                                "internal": True,
                            })
                            _prepare_next_turn()
                            continue
                    except Exception:
                        pass

                feedback = auto_tests.finish()
                if feedback:
                    _add_message({"role": "user", "content": feedback, "internal": True})
                    _prepare_next_turn()
                    continue
                break
            else:
                auto_tests.before_tools([data for kind, data in segments if kind == "tool"])
                consecutive_nudges[0] = 0
                live_state["live_tool_gen"] = None
                _call_card("announce_generating_tool")
                step_native_tcs = list(step_usage.get("native_tool_calls") or [])
                native_queue: List[Dict[str, Any]] = list(step_native_tcs)
                if step_native_tcs:
                    clean_asst_text = (
                        self.agent_runner.strip_xml_tool_calls(step_text)
                        if self.agent_runner else step_text
                    ).strip()
                    _add_message({
                        "role": "assistant",
                        "content": clean_asst_text,
                        "tool_calls": step_native_tcs,
                    })
                else:
                    _add_message({"role": "assistant", "content": step_text})

                def _pop_native_tc_id(t_name: str) -> str:
                    tl = str(t_name or "").strip().lower()
                    for q_i, q_tc in enumerate(native_queue):
                        q_fn = str(((q_tc.get("function") or {}).get("name")) or "").strip().lower()
                        if q_fn == tl:
                            picked = native_queue.pop(q_i)
                            return str(picked.get("id") or "")
                    if native_queue:
                        picked = native_queue.pop(0)
                        return str(picked.get("id") or "")
                    return ""

                def _add_tool_result_msg(t_name: str, fb_content: str) -> None:
                    tc_id = _pop_native_tc_id(t_name)
                    if tc_id:
                        from ...agent.runner import strip_tool_result_hint
                        _add_message({
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "name": str(t_name),
                            "content": strip_tool_result_hint(fb_content),
                        })
                    else:
                        _add_message({"role": "user", "content": fb_content})

                def _flush_unanswered_native_tcs(reason_msg: str = "Skipped due to handoff or interruption.") -> None:
                    while native_queue:
                        rem = native_queue.pop(0)
                        rid = str(rem.get("id") or "")
                        rname = str(((rem.get("function") or {}).get("name")) or "tool")
                        if rid:
                            _add_message({
                                "role": "tool",
                                "tool_call_id": rid,
                                "name": rname,
                                "content": reason_msg,
                            })

                first_seg = segments[0] if segments else None
                first_text = first_seg[1] if (first_seg and first_seg[0] == "text") else ""
                if first_text:
                    _call_card("update_last_body", first_text)
                    _rec_assistant(first_text)
                    live_state["live_text"] = ""

                remaining_segments = segments[1:] if (first_seg and first_seg[0] == "text") else segments

                idx = 0
                while idx < len(remaining_segments):
                    if is_worker_aborted():
                        break
                    kind, data = remaining_segments[idx]
                    if kind == "text":
                        text_chunk = data
                        if first_text and text_chunk.strip() == first_text.strip():
                            idx += 1
                            continue
                        _call_card("append_text_block", text_chunk)
                        _rec_assistant(text_chunk)
                        live_state["live_text"] = ""
                        if self.current_session_id == worker_session_id:
                            self.call_from_thread(self._scroll_chat_to_end_if_enabled)
                        idx += 1
                    elif kind == "tool":
                        _call_card("finish_thinking")
                        tool_name, args = data
                        if tool_name == "exit_plan_mode" and orch_active and orch_phase == "plan" and orch_preset:
                            plan_text = str(args.get("plan") or args.get("content") or args.get("text") or "").strip() or "Proceed with requested changes."
                            _add_tool_result_msg(
                                "exit_plan_mode",
                                (
                                    "Plan recorded. Plan mode is active — execution stays disabled; "
                                    "switch to Code or Auto mode to run it."
                                )
                                if plan_only else
                                "Plan accepted. Handing off to Coder phase.",
                            )
                            _flush_unanswered_native_tcs()
                            _handoff_to_coder(plan_text)
                            break
                        if tool_name == "enter_plan_mode" and orch_active and orch_phase == "exec" and orch_preset:
                            reason_t = str(args.get("reason") or "Execution needs re-planning.").strip()
                            summary_t = str(args.get("summary") or args.get("content") or args.get("text") or "").strip()
                            if _handoff_allowed():
                                _add_tool_result_msg("enter_plan_mode", "Control handed back to Planner phase.")
                                _flush_unanswered_native_tcs()
                                _handoff_to_planner(reason_t, summary_t=summary_t, auto_trigger=False)
                                break
                        if tool_name == "subagent":
                            # A batch of N <tool:subagent> calls becomes N
                            # markers in the chat, one per subagent, each
                            # clickable into its own chat window.
                            batch = [args]
                            j = idx + 1
                            while (j < len(remaining_segments)
                                   and remaining_segments[j][0] == "tool"
                                   and remaining_segments[j][1][0] == "subagent"):
                                batch.append(remaining_segments[j][1][1])
                                j += 1

                            from ...agent.tasks import BackgroundTaskManager
                            from ...agent.runner import expand_subagent_calls
                            bg_mgr = BackgroundTaskManager.get_instance()
                            if hasattr(self, "agent_runner"):
                                self.agent_runner.workdir = worker_workdir
                            if hasattr(self, "agent_ctx"):
                                self.agent_ctx.workdir = worker_workdir
                            batch = expand_subagent_calls(batch)
                            if worker_provider == "local_gguf" and completed_subagent_roles:
                                prev_reports = [
                                    completed_subagent_roles.get(str(c.get("role") or "Subagent").lower(), "")
                                    for c in batch
                                ]
                                prev_report_text = "\n\n".join(r.strip() for r in prev_reports if r and r.strip())
                                if prev_report_text:
                                    live_state["live_tool_gen"] = None
                                    _call_card("clear_generating_tool")
                                    _call_card("append_text_block", prev_report_text)
                                    _add_message({"role": "assistant", "content": prev_report_text})
                                    _rec_assistant(prev_report_text)
                                    live_state["live_text"] = ""
                                    if self.current_session_id == worker_session_id:
                                        self.call_from_thread(self._scroll_chat_to_end_if_enabled)
                                    stop_after_subagent_repeat[0] = True
                                    break
                            class _HeadlessSubagentState:
                                """Zero-Textual lightweight state for team member subagents."""

                                def __init__(self, sid: str, role: str, goal: str, system: str) -> None:
                                    self.subagent_id = sid
                                    self.subagent_role = role
                                    self.subagent_goal = goal
                                    self.subagent_system = system
                                    self.subagent_live_tool = "Thinking"
                                    self.thinking = ""
                                    self.subagent_events: List[Dict[str, Any]] = []
                                    self.subagent_history: List[Dict[str, Any]] = []
                                    self.subagent_findings: List[str] = []
                                    self.subagent_status = "running"
                                    self.tool_running = True
                                    self.is_backgrounded = False
                                    self.result_data: Dict[str, Any] = {}
                                    self.subagent_stream: Any = None
                                    self.is_mounted = False

                                def set_subagent_progress(self, prog: Any) -> None:
                                    p_stream = getattr(prog, "stream", None)
                                    if p_stream is not None:
                                        self.subagent_stream = p_stream
                                    tool = str(getattr(prog, "current_tool", "") or "").strip()
                                    if tool:
                                        from ..widgets.cards import _format_subagent_activity
                                        self.subagent_live_tool = _format_subagent_activity(tool)
                                    thought = str(getattr(prog, "thought", "") or getattr(prog, "thinking", "") or "")
                                    if thought and tool.lower() in ("thinking", "processing", ""):
                                        self.thinking = thought
                                    evs = getattr(prog, "events", None)
                                    if evs:
                                        self.subagent_events = list(evs)
                                    hist = getattr(prog, "history", None)
                                    if hist:
                                        self.subagent_history = list(hist)
                                    st = str(getattr(prog, "status", "") or "")
                                    if st:
                                        self.subagent_status = st

                                def finish_subagent(self, agent: Dict[str, Any]) -> None:
                                    self.tool_running = False
                                    self.is_backgrounded = False
                                    self.subagent_status = str(agent.get("status") or "completed")
                                    self.subagent_live_tool = "Done"
                                    self.result_data = dict(agent)

                            _teams_enabled = worker_provider not in ("local_gguf", "localllmapi") and bool(
                                getattr(self, "settings", None)
                                and self.settings.config.get("settings", {}).get("enable_teams", True)
                            )
                            by_role: Dict[str, List[Any]] = {}
                            by_sid: Dict[str, Any] = {}
                            _team_groups: Dict[str, List[Any]] = {}
                            for n, call_args in enumerate(batch, start=1):
                                worker_stats["tools_run"] = worker_stats.get("tools_run", 0) + 1
                                if self.current_session_id == worker_session_id:
                                    self.stats["tools_run"] = worker_stats["tools_run"]
                                r_name = call_args.get("role") or "Subagent"
                                g_text = call_args.get("goal") or ""
                                t_nm = str(call_args.get("team") or "").strip() if _teams_enabled else ""
                                # `turn` starts over with every message, so it does not
                                # tell this subagent from one of an earlier message.
                                sid = f"subagent_{turn}_{idx}_{n}_{os.urandom(3).hex()}"
                                call_args["_sid"] = sid
                                if not call_args.get("workdir"):
                                    call_args["workdir"] = worker_workdir
                                bg_mgr.register_subagent(sid, role=r_name, task=g_text, session_id=worker_session_id)
                                live_state.setdefault("running_subagents", []).append({
                                    "subagent_id": sid,
                                    "role": r_name,
                                    "goal": g_text,
                                    "system": call_args.get("system") or "",
                                    "index": n,
                                    "total": len(batch),
                                    "started_at": time.time(),
                                })
                                if t_nm:
                                    # Zero Textual widget for team members: pure lightweight Python state.
                                    blk: Any = _HeadlessSubagentState(sid, r_name, g_text, call_args.get("system") or "")
                                    blk.is_backgrounded = str(call_args.get("background", "")).strip().lower() in ("true", "1", "yes")
                                    _team_groups.setdefault(t_nm, []).append(blk)
                                else:
                                    blk = self._new_subagent_block(
                                        _card(),
                                        role=r_name,
                                        goal=g_text,
                                        system=call_args.get("system") or "",
                                        index=n,
                                        total=len(batch),
                                        subagent_id=sid,
                                    ) if self.current_session_id == worker_session_id else None
                                if blk is not None:
                                    blk.subagent_id = sid
                                    by_role.setdefault(blk.subagent_role, []).append(blk)
                                    by_sid[sid] = blk
                                else:
                                    by_role.setdefault(r_name, [])

                            if _team_groups and self.current_session_id == worker_session_id:
                                for t_nm, m_blocks in _team_groups.items():
                                    def _mount_team_row(_t=t_nm, _m=m_blocks):
                                        t_blk = _card().add_tool("subagent", f"{len(_m)} active", allow_concurrent=True)
                                        if t_blk is not None:
                                            t_blk.subagent_team = _t
                                            t_blk.team_member_blocks = list(_m)
                                            t_blk.subagent_role = f"Team: {_t}"
                                            t_blk.subagent_live_tool = f"{len(_m)} active"
                                            t_blk.subagent_started = time.monotonic()
                                            t_blk.is_backgrounded = any(getattr(mb, "is_backgrounded", False) for mb in _m)
                                            t_blk.update_header()
                                    try:
                                        self.call_from_thread(_mount_team_row)
                                    except Exception:
                                        pass

                            _sub_prog_last_ui: Dict[str, Tuple[float, str]] = {}

                            def _on_sub_progress(prog: Any, _by_role: Dict[str, List[Any]] = by_role) -> None:
                                t_name = getattr(prog, "current_tool", "") or ""
                                t_arg = getattr(prog, "tool_arg", "") or ""
                                p_role = str(getattr(prog, "role", "") or "")
                                p_sid = str(getattr(prog, "subagent_id", "") or "")
                                # Throttle progress updates per subagent so 40+ concurrent
                                # subagents cannot contend on locks or flood Textual's event loop.
                                _now_m = time.monotonic()
                                _k_thr = p_sid or p_role
                                _prev_t, _prev_tool = _sub_prog_last_ui.get(_k_thr, (0.0, ""))
                                _ended = str(getattr(prog, "status", "") or "") in ("completed", "failed", "cancelled")
                                if t_name == _prev_tool and (_now_m - _prev_t) < 0.35 and not _ended:
                                    return
                                _sub_prog_last_ui[_k_thr] = (_now_m, t_name)

                                # O(1) fast path for headless team members: zero UI thread calls,
                                # zero DOM/card scans, zero O(N) loops.
                                if p_sid and p_sid in by_sid:
                                    _direct = by_sid[p_sid]
                                    if not getattr(_direct, "is_mounted", False) and hasattr(_direct, "set_subagent_progress"):
                                        if getattr(_direct, "tool_running", False):
                                            try:
                                                _direct.set_subagent_progress(prog)
                                            except Exception:
                                                pass
                                        if t_name:
                                            bg_mgr.update_subagent_tool(p_sid, t_name, t_arg)
                                        return

                                # Match by identity first. Two subagents can share a
                                # role, and a role-keyed match fed one agent's text
                                # into the other's chat window. Role is only the
                                # fallback for a backend that reports no id.
                                def _is_mine(cand: Any) -> bool:
                                    cand_sid = str(getattr(cand, "subagent_id", "") or "")
                                    if p_sid:
                                        return bool(cand_sid) and cand_sid == p_sid
                                    return (getattr(cand, "subagent_role", "") or "") == p_role

                                if t_name:
                                    for s_ent in live_state.get("running_subagents") or []:
                                        s_sid = str(s_ent.get("subagent_id") or "")
                                        if not s_sid:
                                            continue
                                        if p_sid:
                                            matched = s_sid == p_sid
                                        else:
                                            matched = (s_ent.get("role") or "") == p_role
                                        if matched:
                                            bg_mgr.update_subagent_tool(s_sid, t_name, t_arg)
                                targets = []
                                for cand in (cand for cands in _by_role.values() for cand in cands):
                                    if not _is_mine(cand):
                                        continue
                                    if getattr(cand, "subagent_id", "") and t_name:
                                        bg_mgr.update_subagent_tool(cand.subagent_id, t_name, t_arg)
                                    if not getattr(cand, "is_mounted", False) and getattr(cand, "tool_running", False) and hasattr(cand, "set_subagent_progress"):
                                        # Headless team member: update directly in memory with zero UI thread calls.
                                        try:
                                            cand.set_subagent_progress(prog)
                                        except Exception:
                                            pass
                                        continue
                                    if getattr(cand, "is_mounted", False) and cand not in targets and getattr(cand, "tool_running", False):
                                        targets.append(cand)
                                if self.current_session_id == worker_session_id:
                                    for cand in getattr(_card(), "tool_blocks", []) or []:
                                        if not _is_mine(cand):
                                            continue
                                        if getattr(cand, "tool_running", False) and cand not in targets:
                                            targets.append(cand)
                                bus = getattr(self, "_ui_bus", None)
                                if _ended:
                                    bg_mgr.mark_subagent_done(p_sid)
                                    for tgt in targets:
                                        def _settle(t=tgt, p=prog) -> None:
                                            t.set_subagent_progress(p)
                                            t.settle_subagent(str(p.status), float(p.elapsed or 0.0))
                                        if bus is not None:
                                            bus.post(_settle, coalesce_key=f"sub_prog:{id(tgt)}")
                                        else:
                                            try:
                                                self.call_from_thread(_settle)
                                            except Exception:
                                                pass
                                    return
                                for tgt in targets:
                                    if bus is not None:
                                        bus.post(
                                            lambda t=tgt, p=prog: t.set_subagent_progress(p),
                                            coalesce_key=f"sub_prog:{id(tgt)}",
                                        )
                                    else:
                                        try:
                                            self.call_from_thread(tgt.set_subagent_progress, prog)
                                        except Exception:
                                            pass

                            def _sub_model_call(history: List[Dict[str, Any]], task: Any = None) -> str:
                                task_sid = str((getattr(task, "context", {}) or {}).get("subagent_id", "") if task and isinstance(getattr(task, "context", None), dict) else "")
                                try:
                                    from ...agent.subagents.stream import stream_from_task
                                    sub_stream = stream_from_task(task, task_sid)
                                except Exception:
                                    sub_stream = None
                                _last_cancel_chk = [0.0]
                                _cached_cancelled = [False]

                                def is_aborted_check() -> bool:
                                    if self.abort_requested or getattr(task, "abort_requested", False):
                                        return True
                                    if not task_sid:
                                        return False
                                    if _cached_cancelled[0]:
                                        return True
                                    now_c = time.monotonic()
                                    if (now_c - _last_cancel_chk[0]) >= 0.5:
                                        _last_cancel_chk[0] = now_c
                                        _cached_cancelled[0] = bg_mgr.is_subagent_cancelled(task_sid)
                                    return _cached_cancelled[0]
                                if is_aborted_check():
                                    return ""
                                sub_params = dict(gen_params)
                                workdir_target = (
                                    (getattr(task, "context", {}) or {}).get("workdir")
                                    if task and isinstance(getattr(task, "context", None), dict)
                                    else getattr(self, "workdir", "") or os.getcwd()
                                )
                                sub_params["workdir"] = os.path.abspath(workdir_target)
                                sub_params["is_subagent"] = True
                                sub_provider, sub_model = self._subagent_target()
                                if not sub_provider or not sub_model:
                                    return (
                                        "Subagent failed: no Coder model is configured in the "
                                        "active Orchestrator preset."
                                    )
                                role = str(getattr(task, "role", "") or "Subagent") if task else "Subagent"
                                goal = str(getattr(task, "goal", "") or "") if task else ""
                                sys_prompt = str(getattr(task, "system_prompt", "") or "") if task else ""

                                sub_chunks: List[str] = []
                                pending_sub_delta: List[str] = []
                                last_token_time = [0.0]
                                last_stream_flush = [0.0]
                                from ...agent.render import StreamingMarkupFilter, strip_internal_markup
                                sub_text_filter = StreamingMarkupFilter(keep_thinking=True)

                                def _flush_pending_text_as_event() -> None:
                                    if task is None:
                                        return
                                    pending = "".join(pending_sub_delta)
                                    pending_sub_delta.clear()
                                    clean_p = (sub_text_filter.feed(pending) + sub_text_filter.flush()).strip()
                                    if clean_p:
                                        existing_evs = getattr(task, "events", None)
                                        if isinstance(existing_evs, list):
                                            existing_evs.append({"type": "text", "content": clean_p})
                                        if sub_stream is not None:
                                            try:
                                                sub_stream.append("text_delta", text=clean_p)
                                            except Exception:
                                                pass

                                sub_thinking_chunks: List[str] = []
                                sub_thinking_ended = [False]

                                def _mark_thinking_end() -> None:
                                    """Tell the window this reasoning phase is over.

                                    The mirror of the lead agent's ``finish`` on
                                    the first content token: without this the
                                    window can only guess the boundary from the
                                    next tool/prose event, which arrives after
                                    the model has finished emitting a tool tag.
                                    """
                                    if sub_thinking_ended[0] or not sub_thinking_chunks:
                                        return
                                    sub_thinking_ended[0] = True
                                    if sub_stream is not None:
                                        try:
                                            sub_stream.append("thinking_end")
                                        except Exception:
                                            pass

                                def _on_sub_thinking(chunk: str) -> None:
                                    if is_aborted_check():
                                        return
                                    sub_thinking_chunks.append(chunk)
                                    if sub_stream is not None:
                                        try:
                                            sub_stream.append("thinking_delta", text=chunk)
                                        except Exception:
                                            pass
                                    now_t = time.time()
                                    if now_t - last_token_time[0] >= 0.2:
                                        last_token_time[0] = now_t
                                        full_think = "".join(sub_thinking_chunks)
                                        if task is not None:
                                            setattr(task, "thinking", full_think)
                                            existing_evs = getattr(task, "events", None)
                                            if isinstance(existing_evs, list):
                                                if existing_evs and existing_evs[-1].get("type") == "thinking":
                                                    existing_evs[-1]["content"] = full_think
                                                else:
                                                    existing_evs.append({"type": "thinking", "content": full_think})
                                        try:
                                            from ...agent.subagents.models import SubagentProgress
                                            _on_sub_progress(SubagentProgress(
                                                role=role, status="running",
                                                current_tool="Thinking",
                                                tool_arg="",
                                                goal=goal,
                                                system_prompt=sys_prompt,
                                                history=None if sub_stream is not None else list(history),
                                                events=None if sub_stream is not None else list(getattr(task, "events", []) or []),
                                                stream=sub_stream,
                                                thought=full_think,
                                                subagent_id=task_sid,
                                            ))
                                        except Exception:
                                            pass

                                def _on_sub_token(chunk: str) -> None:
                                    if is_aborted_check():
                                        return
                                    # The first content token after reasoning is
                                    # the reasoning phase's true end.
                                    _mark_thinking_end()
                                    sub_chunks.append(chunk)
                                    pending_sub_delta.append(chunk)
                                    now_t = time.time()

                                    if now_t - last_stream_flush[0] >= 0.04:
                                        last_stream_flush[0] = now_t
                                        stream_delta = "".join(pending_sub_delta)
                                        pending_sub_delta.clear()
                                        if task is not None and stream_delta:
                                            clean_delta = sub_text_filter.feed(stream_delta)
                                            if clean_delta and sub_stream is not None:
                                                try:
                                                    sub_stream.append("text_delta", text=clean_delta)
                                                except Exception:
                                                    pass
                                            try:
                                                p_name, p_arg = sub_text_filter.pending_tool()
                                            except Exception:
                                                p_name, p_arg = "", ""
                                            setattr(task, "_live_xml_tool_name", p_name)
                                            setattr(task, "_live_xml_tool_arg", p_arg)

                                    if now_t - last_token_time[0] >= 0.2:
                                        last_token_time[0] = now_t
                                        try:
                                            from ...agent.subagents.models import SubagentProgress
                                            st_tool = getattr(task, "_live_tool_name", "") or ""
                                            st_arg = getattr(task, "_live_tool_arg", "") or ""
                                            if not st_tool:
                                                st_tool = getattr(task, "_live_xml_tool_name", "") or ""
                                                st_arg = getattr(task, "_live_xml_tool_arg", "") or ""
                                            _on_sub_progress(SubagentProgress(
                                                role=role, status="running",
                                                current_tool=st_tool,
                                                tool_arg=st_arg,
                                                goal=goal,
                                                system_prompt=sys_prompt,
                                                history=None if sub_stream is not None else list(history),
                                                events=None if sub_stream is not None else list(getattr(task, "events", []) or []),
                                                stream=sub_stream,
                                                thought="",
                                                subagent_id=task_sid,
                                            ))
                                        except Exception:
                                            pass

                                def _hook_server_tool(name: str, phase: str, detail: str) -> None:
                                    """Server-side tools into this subagent's stream.

                                    Without this a model that calls native tools
                                    instead of `<tool:...>` tags ran invisibly:
                                    the marker said "starting" until the text
                                    arrived, and the report came with no tool
                                    blocks. Outcomes are recorded on the task so
                                    the result carries them; the live line goes
                                    through the same progress channel as a local
                                    tool, so the marker and its window move.
                                    """
                                    if task is None or name.lower() in ("question", "subagent", "spawn_subagent", "task"):
                                        return
                                    try:
                                        from ...agent.subagents.models import SubagentProgress
                                    except Exception:
                                        return

                                    raw_detail = str(detail or "").strip()
                                    first_line = raw_detail.splitlines()[0].strip() if raw_detail else ""
                                    body_content = raw_detail[len(first_line):].lstrip("\r\n") if raw_detail else ""
                                    clean_target = first_line
                                    if name.lower() == "read":
                                        for prefix in ("read file ", "reading file ", "read ", "reading "):
                                            if clean_target.lower().startswith(prefix):
                                                clean_target = clean_target[len(prefix):].strip()
                                                break

                                    if phase in ("generating", "running"):
                                        _flush_pending_text_as_event()
                                        setattr(task, "_live_tool_name", name)
                                        setattr(task, "_live_tool_arg", clean_target)
                                        setattr(task, "live_text", "")
                                        if sub_stream is not None:
                                            try:
                                                sub_stream.append(
                                                    "tool_start",
                                                    tool_call_id=f"server_{name}_{clean_target}",
                                                    tool=name,
                                                    target=clean_target,
                                                )
                                            except Exception:
                                                pass

                                    if phase not in ("running", "progress", "generating"):
                                        ok = (phase in ("done", "finished"))
                                        res_text = body_content or raw_detail
                                        outcome = {
                                            "tool": name,
                                            "target": clean_target,
                                            "result": (
                                                {"success": True, "content": res_text, "stdout": res_text, "result": res_text}
                                                if ok else
                                                {"success": False, "error": res_text or "failed"}
                                            ),
                                            "ok": ok,
                                        }
                                        try:
                                            existing_evs = getattr(task, "events", None)
                                            if isinstance(existing_evs, list):
                                                if existing_evs and existing_evs[-1].get("type") != "text" and str(existing_evs[-1].get("tool", "")).lower() == name.lower() and str(existing_evs[-1].get("target", "")) == clean_target:
                                                    existing_evs[-1] = outcome
                                                else:
                                                    existing_evs.append(outcome)
                                        except Exception:
                                            pass
                                        if sub_stream is not None:
                                            try:
                                                sub_stream.append(
                                                    "tool_result",
                                                    tool_call_id=f"server_{name}_{clean_target}",
                                                    tool=name,
                                                    target=clean_target,
                                                    result=outcome.get("result"),
                                                    ok=ok,
                                                )
                                            except Exception:
                                                pass
                                        setattr(task, "_live_tool_name", "")
                                        setattr(task, "_live_tool_arg", "")

                                    try:
                                        is_finished_phase = phase not in ("running", "progress", "generating")
                                        _on_sub_progress(SubagentProgress(
                                            role=role, status="running",
                                            current_tool="" if is_finished_phase else name,
                                            tool_arg="" if is_finished_phase else clean_target,
                                            goal=goal,
                                            system_prompt=sys_prompt,
                                            history=list(history),
                                            events=list(getattr(task, "events", []) or []),
                                            stream=sub_stream,
                                            thought="",
                                            subagent_id=task_sid,
                                        ))
                                    except Exception:
                                        pass

                                if sub_provider == "local_gguf":
                                    txt, think_res = self.gguf_loader.stream_chat(
                                        messages=history,
                                        temperature=sub_params.get("temperature", 0.3),
                                        max_tokens=sub_params.get("max_tokens", 0),
                                        model_filename=sub_model,
                                        is_aborted=is_aborted_check,
                                        on_token=_on_sub_token,
                                        on_thinking=_on_sub_thinking,
                                    )
                                else:
                                    sub_key = (api_key if sub_provider == self.current_provider
                                               else self.settings.get_api_key(sub_provider))
                                    txt, think_res = stream_chat_completion(
                                        provider_id=sub_provider,
                                        model_id=sub_model,
                                        messages=history,
                                        api_key=sub_key,
                                        generation_params=sub_params,
                                        is_aborted=is_aborted_check,
                                        on_token=_on_sub_token,
                                        on_thinking=_on_sub_thinking,
                                        on_tool=_hook_server_tool,
                                    )
                                if think_res and task is not None:
                                    setattr(task, "thinking", think_res)
                                    existing_evs = getattr(task, "events", None)
                                    if isinstance(existing_evs, list):
                                        if existing_evs and existing_evs[-1].get("type") == "thinking":
                                            existing_evs[-1]["content"] = think_res
                                        else:
                                            existing_evs.append({"type": "thinking", "content": think_res})
                                _flush_pending_text_as_event()
                                if task is not None:
                                    setattr(task, "live_text", "")
                                return txt or ""

                            sub_res_box: List[Dict[str, Any]] = [{}]
                            is_local_sub = self._subagent_target()[0] in ("local_gguf", "local", "llama_cpp", "ollama")
                            want_bg = (not is_local_sub) and any(
                                str(c.get("background", "")).strip().lower() in ("true", "1", "yes")
                                for c in batch
                            )

                            def _run_sub_batch() -> None:
                                sub_prov, sub_mod = self._subagent_target()
                                use_subproc = (not is_local_sub) and bool(sub_prov and sub_mod) and (bool(_team_groups) or len(batch) >= 2)
                                if use_subproc:
                                    import subprocess as _sp
                                    import tempfile as _tf
                                    proc = None
                                    procs_list = None
                                    stderr_fh = None
                                    try:
                                        job_dir = _tf.mkdtemp(prefix="cmdai_subjob_")
                                        streams_dir = os.path.join(job_dir, "streams")
                                        os.makedirs(streams_dir, exist_ok=True)
                                        stream_links = []
                                        for c_ent in batch:
                                            c_sid = str(c_ent.get("_sid") or "")
                                            blk_ent = by_sid.get(c_sid)
                                            if blk_ent is not None:
                                                stream_links.append((blk_ent, job_dir, os.path.join(streams_dir, f"{c_sid}.jsonl")))
                                        if stream_links:
                                            def _bind_subproc_streams(links=stream_links) -> None:
                                                for blk_e, jd_e, jp_e in links:
                                                    blk_e.job_dir = jd_e
                                                    blk_e.stream_jsonl_path = jp_e
                                                    blk_e.subagent_stream = None
                                            bus = getattr(self, "_ui_bus", None)
                                            if bus is not None:
                                                bus.post(_bind_subproc_streams)
                                            else:
                                                try:
                                                    self.call_from_thread(_bind_subproc_streams)
                                                except Exception:
                                                    pass
                                        sub_key = (
                                            api_key if sub_prov == self.current_provider
                                            else self.settings.get_api_key(sub_prov)
                                        )
                                        job_payload = {
                                            "calls": batch,
                                            "workdir": worker_workdir,
                                            "session_id": worker_session_id,
                                            "mode": getattr(self.agent_ctx, "mode", "auto") if hasattr(self, "agent_ctx") else "auto",
                                            "provider": sub_prov,
                                            "model": sub_mod,
                                            "api_key": sub_key,
                                            "gen_params": gen_params,
                                            "max_turns": None,
                                        }
                                        with open(os.path.join(job_dir, "job.json"), "w", encoding="utf-8") as jfh:
                                            json.dump(job_payload, jfh, ensure_ascii=False)
                                        src_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
                                        env = os.environ.copy()
                                        prev_pp = env.get("PYTHONPATH", "")
                                        env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{prev_pp}" if prev_pp else src_dir
                                        flags = getattr(_sp, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                                        stderr_p = os.path.join(job_dir, "worker_stderr.log")
                                        stderr_fh = open(stderr_p, "w", encoding="utf-8")
                                        proc = adopt_child(_sp.Popen(
                                            [sys.executable, "-m", "cmdai.agent.subagents.worker_proc", job_dir],
                                            cwd=worker_workdir,
                                            env=env,
                                            stdin=_sp.DEVNULL,
                                            stdout=_sp.DEVNULL,
                                            stderr=stderr_fh,
                                            creationflags=flags,
                                        ))
                                        procs_list = getattr(self, "_active_subagent_worker_procs", None)
                                        if not isinstance(procs_list, list):
                                            procs_list = []
                                            self._active_subagent_worker_procs = procs_list
                                        procs_list.append(proc)
                                        status_p = os.path.join(job_dir, "status.json")
                                        result_p = os.path.join(job_dir, "result.json")
                                        status_seen = 0
                                        while proc.poll() is None:
                                            if self.abort_requested:
                                                try:
                                                    proc.terminate()
                                                    try:
                                                        proc.wait(timeout=2.0)
                                                    except Exception:
                                                        proc.kill()
                                                except Exception:
                                                    pass
                                                break
                                            try:
                                                status_now = os.stat(status_p).st_mtime_ns
                                            except OSError:
                                                status_now = 0
                                            if status_now != status_seen:
                                                status_seen = status_now
                                                try:
                                                    with open(status_p, "r", encoding="utf-8") as sfh:
                                                        st_data = json.load(sfh)
                                                    store = getattr(self, "_team_state_store", None)
                                                    if store is not None and isinstance(st_data, dict):
                                                        store.publish_job(job_dir, st_data)
                                                    agents_map = st_data.get("agents") or {}
                                                    from ..widgets.cards import _format_subagent_activity
                                                    bus = getattr(self, "_ui_bus", None)
                                                    updates = []
                                                    for a_sid, a_info in agents_map.items():
                                                        b_obj = by_sid.get(a_sid)
                                                        if b_obj is not None:
                                                            lt = str(a_info.get("live_tool") or "").strip()
                                                            fmt_lt = _format_subagent_activity(lt) if lt else ""
                                                            running_flag = bool(a_info.get("running", True))
                                                            st_val = str(a_info.get("status") or "completed")
                                                            el_val = float(a_info.get("elapsed") or 0.0)
                                                            if not running_flag:
                                                                bg_mgr.mark_subagent_done(a_sid)
                                                            updates.append((b_obj, fmt_lt, running_flag, st_val, el_val))
                                                    if updates:
                                                        def _apply_sub_status(upds=updates) -> None:
                                                            for b_obj, fmt_lt, running_flag, st_val, el_val in upds:
                                                                if not running_flag and hasattr(b_obj, "settle_subagent"):
                                                                    b_obj.settle_subagent(st_val, el_val)
                                                                    continue
                                                                if fmt_lt:
                                                                    b_obj.subagent_live_tool = fmt_lt
                                                                if not running_flag:
                                                                    b_obj.tool_running = False
                                                                    b_obj.subagent_status = st_val
                                                        if bus is not None:
                                                            bus.post(_apply_sub_status, coalesce_key=f"sub_proc_status:{job_dir}")
                                                        else:
                                                            self.call_from_thread(_apply_sub_status)
                                                except Exception:
                                                    pass
                                            time.sleep(0.2)
                                        if os.path.exists(result_p):
                                            with open(result_p, "r", encoding="utf-8") as rfh:
                                                res_b = json.load(rfh)
                                        else:
                                            err_tail = ""
                                            try:
                                                if os.path.exists(stderr_p):
                                                    with open(stderr_p, "r", encoding="utf-8") as efh:
                                                        err_tail = efh.read()[-800:].strip()
                                            except Exception:
                                                pass
                                            res_b = {
                                                "success": False,
                                                "error": f"Subagent worker terminated{': ' + err_tail if err_tail else ''}",
                                                "subagents": [],
                                            }
                                    except Exception as exc_sp:
                                        err_msg = (
                                            f"Subagent worker failed to start: {exc_sp}"
                                            if proc is None
                                            else str(exc_sp)
                                        )
                                        res_b = {"success": False, "error": err_msg, "subagents": []}
                                    finally:
                                        if stderr_fh is not None:
                                            try:
                                                stderr_fh.close()
                                            except Exception:
                                                pass
                                        if proc is not None and procs_list is not None:
                                            try:
                                                if proc in procs_list:
                                                    procs_list.remove(proc)
                                            except Exception:
                                                pass
                                else:
                                    try:
                                        res_b = self.agent_runner.execute_subagents(
                                            batch,
                                            on_progress=_on_sub_progress,
                                            is_local=is_local_sub,
                                            model_call=_sub_model_call,
                                        )
                                    except Exception as exc_b:
                                        res_b = {"success": False, "error": str(exc_b), "subagents": []}
                                sub_res_box[0] = res_b
                                matched_agents = _match_agents_to_calls(batch, res_b.get("subagents", []))
                                batched_finishes = []
                                bg_notifs = []
                                for call_args, agent in zip(batch, matched_agents):
                                    r_key = call_args.get("role") or agent.get("role", "")
                                    sid = call_args.get("_sid") or agent.get("subagent_id")
                                    res_sum = str(agent.get("summary", "") or "")
                                    if r_key and res_sum:
                                        completed_subagent_roles[str(r_key).lower()] = res_sum
                                    st = str(agent.get("status", "finished") or "finished")
                                    if sid:
                                        bg_mgr.finish_subagent(
                                            sid,
                                            status="finished" if st in ("completed", "finished") else "failed",
                                            result=res_sum,
                                        )
                                    finish_targets = []
                                    if sid and sid in by_sid and getattr(by_sid[sid], "is_mounted", False):
                                        finish_targets.append(by_sid[sid])
                                    for c in by_role.get(r_key, []):
                                        if not getattr(c, "is_mounted", False) and hasattr(c, "finish_subagent") and (not sid or getattr(c, "subagent_id", "") == sid):
                                            try:
                                                c.finish_subagent(agent)
                                            except Exception:
                                                pass
                                        elif getattr(c, "is_mounted", False) and c not in finish_targets and (not sid or getattr(c, "subagent_id", "") == sid):
                                            finish_targets.append(c)
                                    if self.current_session_id == worker_session_id:
                                        for c in getattr(_card(), "tool_blocks", []) or []:
                                            c_sid = getattr(c, "subagent_id", "")
                                            c_role = getattr(c, "subagent_role", "")
                                            if c not in finish_targets and ((sid and c_sid == sid) or (c_role == r_key and getattr(c, "tool_running", False))):
                                                finish_targets.append(c)
                                    if not finish_targets:
                                        for cands in by_role.values():
                                            for c in cands:
                                                if getattr(c, "is_mounted", False) and c not in finish_targets and getattr(c, "tool_running", False):
                                                    finish_targets.append(c)
                                    live_subs = live_state.get("running_subagents")
                                    if isinstance(live_subs, list) and sid:
                                        live_subs[:] = [s for s in live_subs if s.get("subagent_id") != sid]
                                    target_cand = finish_targets[0] if finish_targets else None
                                    was_bg = bool(
                                        (target_cand and getattr(target_cand, "is_backgrounded", False))
                                        or want_bg
                                        or (bg_mgr.get_subagent(sid) or {}).get("background")
                                    )
                                    for item in worker_transcript:
                                        if item.get("kind") == "subagent" and (
                                            str(item.get("agent", {}).get("subagent_id", "")) == str(sid)
                                            or (not sid and item.get("role") == r_key)
                                        ):
                                            item["agent"] = dict(agent)
                                            if was_bg:
                                                item["agent"]["is_backgrounded"] = True
                                                item["is_backgrounded"] = True
                                    if self.current_session_id == worker_session_id:
                                        for item in self._transcript:
                                            if item.get("kind") == "subagent" and (
                                                str(item.get("agent", {}).get("subagent_id", "")) == str(sid)
                                                or (not sid and item.get("role") == r_key)
                                            ):
                                                item["agent"] = dict(agent)
                                                if was_bg:
                                                    item["agent"]["is_backgrounded"] = True
                                                    item["is_backgrounded"] = True
                                    for tgt in finish_targets:
                                        batched_finishes.append((tgt, agent))
                                    if was_bg:
                                        bg_notifs.append(r_key)
                                if batched_finishes or bg_notifs:
                                    def _finish_batch_ui(fin_list=batched_finishes, notifs=bg_notifs) -> None:
                                        for tgt_b, ag_b in fin_list:
                                            try:
                                                tgt_b.finish_subagent(ag_b)
                                            except Exception:
                                                pass
                                        for role_n in notifs:
                                            try:
                                                self.notify(
                                                    f"Subagent '{role_n}' completed task in background.\nType /bg to view report.",
                                                    title="Subagent Completed",
                                                    severity="information",
                                                    timeout=4.0,
                                                )
                                            except Exception:
                                                pass
                                    try:
                                        self.call_from_thread(_finish_batch_ui)
                                    except Exception:
                                        pass
                                try:
                                    if self.current_session_id == worker_session_id:
                                        self.call_from_thread(self._save_current_session)
                                    else:
                                        self._save_session_data(
                                            session_id=worker_session_id,
                                            messages=worker_messages,
                                            transcript=worker_transcript,
                                            stats=worker_stats,
                                            model_id=worker_model_id,
                                            workdir=worker_workdir,
                                            agent_mode=worker_agent_mode,
                                        )
                                except Exception:
                                    pass

                            sub_thread = threading.Thread(target=_run_sub_batch, daemon=True)
                            sub_thread.start()

                            detached_to_bg = False
                            if want_bg:
                                detached_to_bg = True
                            else:
                                while sub_thread.is_alive():
                                    if is_worker_aborted():
                                        break
                                    if getattr(self.agent_runner, "detach_requested", False):
                                        self.agent_runner.detach_requested = False
                                        detached_to_bg = True
                                        break
                                    sub_thread.join(timeout=0.1)

                            if detached_to_bg:
                                sids = []
                                roles = []
                                for call_args in batch:
                                    sid = call_args.get("_sid", "")
                                    if sid:
                                        sids.append(sid)
                                        bg_mgr.mark_subagent_background(sid)
                                    roles.append(call_args.get("role") or "Subagent")
                                live_subs = live_state.get("running_subagents")
                                if isinstance(live_subs, list) and sids:
                                    live_subs[:] = [s for s in live_subs if s.get("subagent_id") not in sids]
                                first_sid = sids[0] if sids else ""
                                bg_targets = []
                                for b_list in by_role.values():
                                    for cand in b_list:
                                        if getattr(cand, "is_mounted", False):
                                            bg_targets.append(cand)
                                if self.current_session_id == worker_session_id:
                                    for cand in getattr(_card(), "tool_blocks", []) or []:
                                        is_batch_sub = getattr(cand, "subagent_id", "") in sids
                                        is_batch_team = bool(getattr(cand, "subagent_team", "") and getattr(cand, "subagent_team", "") in _team_groups)
                                        if (is_batch_sub or is_batch_team) and cand not in bg_targets:
                                            bg_targets.append(cand)
                                def _mark_bg(cands=bg_targets) -> None:
                                    for cand in cands:
                                        # One that is already done must not start over.
                                        if cand.tool_running:
                                            cand.mark_backgrounded(getattr(cand, "subagent_id", "") or first_sid)
                                self.call_from_thread(_mark_bg)
                                sub_res = {
                                    "success": True,
                                    "background": True,
                                    "task_id": ", ".join(sids),
                                    "roles": roles,
                                    "subagents": [],
                                }
                                last_tool_failed[0] = False
                            else:
                                sub_res = sub_res_box[0] or {"success": False, "subagents": []}
                                last_tool_failed[0] = not bool(sub_res.get("success", True)) and not bool(sub_res.get("non_fatal"))

                            _add_tool_result_msg(
                                "subagent",
                                self.agent_runner.format_tool_result_for_llm("subagent", sub_res),
                            )
                            _flush_unanswered_native_tcs("Included in subagent batch / deferred.")
                            if detached_to_bg:
                                for call_args in batch:
                                    r_lbl = str(call_args.get("name") or call_args.get("role") or "Subagent").strip()[:60] or "Subagent"
                                    g_lbl = str(call_args.get("goal") or call_args.get("task") or call_args.get("description") or "").strip()
                                    s_lbl = str(call_args.get("system") or call_args.get("system_prompt") or call_args.get("prompt") or "").strip()
                                    _add_transcript({
                                        "kind": "subagent",
                                        "subagent_id": str(call_args.get("_sid") or ""),
                                        "role": r_lbl,
                                        "goal": g_lbl,
                                        "system": s_lbl,
                                        "is_backgrounded": True,
                                        "agent": {
                                            "subagent_id": str(call_args.get("_sid") or ""),
                                            "role": r_lbl,
                                            "goal": g_lbl,
                                            "system_prompt": s_lbl,
                                            "status": "running",
                                            "is_backgrounded": True,
                                        },
                                    })
                            else:
                                for call_args, agent in zip(batch, _match_agents_to_calls(
                                        batch, sub_res.get("subagents", []))):
                                    _add_transcript({
                                        "kind": "subagent",
                                        "role": str(call_args.get("name") or call_args.get("role") or "Subagent").strip()[:60] or "Subagent",
                                        "goal": str(call_args.get("goal") or call_args.get("task") or call_args.get("description") or "").strip(),
                                        "system": str(call_args.get("system") or call_args.get("system_prompt") or call_args.get("prompt") or "").strip(),
                                        "agent": agent,
                                    })
                            _call_card("clear_generating_tool")
                            self.call_from_thread(self.refresh)
                            # Always stop executing remaining speculative segments in this turn after
                            # spawning/running a subagent so the lead model receives its result first.
                            break
                        else:
                            _PARALLEL_RO = frozenset({"read", "ls", "glob", "search", "code_search", "git_status", "git_diff"})
                            if tool_name in _PARALLEL_RO:
                                ro_batch: List[Tuple[str, Dict[str, Any]]] = []
                                j = idx
                                while j < len(remaining_segments) and remaining_segments[j][0] == "tool":
                                    r_name, r_args = remaining_segments[j][1]
                                    if r_name not in _PARALLEL_RO:
                                        break
                                    r_sig = f"{r_name}:{json.dumps(r_args, sort_keys=True, default=str)}"
                                    if tool_call_counts.get(r_sig, 0) >= 1:
                                        break
                                    ro_batch.append((r_name, r_args))
                                    j += 1
                                if len(ro_batch) > 1:
                                    from concurrent.futures import ThreadPoolExecutor
                                    for r_name, r_args in ro_batch:
                                        r_sig = f"{r_name}:{json.dumps(r_args, sort_keys=True, default=str)}"
                                        tool_call_counts[r_sig] = tool_call_counts.get(r_sig, 0) + 1

                                    def _exec_ro(pair: Tuple[str, Dict[str, Any]]) -> Tuple[str, Dict[str, Any], str]:
                                        rn, ra = pair
                                        try:
                                            rr = self.agent_runner.execute_tool(rn, ra)
                                            fb = self.agent_runner.format_tool_result_for_llm(rn, rr)
                                        except Exception as t_exc:
                                            rr = {"success": False, "error": f"Tool execution exception: {t_exc}"}
                                            fb = f'<tool_response name="{rn}">ERROR: {t_exc}</tool_response>'
                                        return rn, rr, fb

                                    with ThreadPoolExecutor(max_workers=min(4, len(ro_batch))) as pool:
                                        ro_results = list(pool.map(_exec_ro, ro_batch))
                                    for _rn, rr, fb in ro_results:
                                        last_tool_failed[0] = bool(rr.get("error") or rr.get("success") is False) and not bool(rr.get("non_fatal") or rr.get("skipped"))
                                        _add_tool_result_msg(_rn, fb)
                                    self.call_from_thread(self.refresh)
                                    idx += len(ro_batch)
                                    continue

                            call_sig = f"{tool_name}:{json.dumps(args, sort_keys=True, default=str)}"
                            tool_call_counts[call_sig] = tool_call_counts.get(call_sig, 0) + 1
                            if tool_call_counts[call_sig] >= 2:
                                if tool_call_counts[call_sig] >= 4:
                                    stop_after_subagent_repeat[0] = True
                                    idx += 1
                                    break
                                if tool_call_counts[call_sig] == 3:
                                    tool_feedback = f'<tool_response name="{tool_name}">{REPEATED_CALL_STOP}</tool_response>'
                                else:
                                    tool_feedback = f'<tool_response name="{tool_name}">{REPEATED_CALL}</tool_response>'
                                _add_tool_result_msg(tool_name, tool_feedback)
                                idx += 1
                                continue
                            try:
                                if tool_name.lower() in ("write", "edit"):
                                    _code = (
                                        args.get("content") or args.get("code") or args.get("new")
                                        or args.get("new_str") or args.get("file_content") or ""
                                    )
                                    if _code:
                                        _path = args.get("path") or args.get("file") or args.get("target") or ""
                                        _call_card("preload_tool_code", tool_name, _path, str(_code))
                                res = self.agent_runner.execute_tool(tool_name, args)
                                last_tool_failed[0] = bool(res.get("error") or res.get("success") is False) and not bool(res.get("non_fatal") or res.get("skipped"))
                                # The same test command after an edit is a new check, not
                                # a repeated step.
                                if tool_name.lower() in ("write", "edit", "multi_edit") and not last_tool_failed[0]:
                                    _forget_calls()
                                elif tool_name.lower() in _REPEATABLE_COMMANDS:
                                    _forget_calls(_REPEATABLE_READS)
                                tool_feedback = self.agent_runner.format_tool_result_for_llm(tool_name, res)
                            except Exception as tool_exc:
                                res = {"success": False, "error": f"Tool execution exception: {tool_exc}"}
                                last_tool_failed[0] = True
                                tool_feedback = f'<tool_response name="{tool_name}">ERROR: {tool_exc}</tool_response>'
                            if (
                                self.current_provider == "local_gguf"
                                and not completed_subagent_roles
                                and turn <= 2
                            ):
                                _last_u = ""
                                for _m in reversed(worker_messages):
                                    if _m.get("role") == "user":
                                        _cu = str(_m.get("content", "")).strip().lower()
                                        if _cu and not _cu.startswith(("<tool_response", "[system")):
                                            _last_u = _cu
                                            break
                                if "subagent" in _last_u:
                                    tool_feedback += f"\n\n{START_SUBAGENT}"
                            _add_tool_result_msg(tool_name, tool_feedback)
                            if orch_active and orch_phase == "exec":
                                if last_tool_failed[0]:
                                    coder_consecutive_errors[0] += 1
                                    if coder_consecutive_errors[0] >= 3 and _handoff_allowed():
                                        _flush_unanswered_native_tcs()
                                        _handoff_to_planner(
                                            f"3 consecutive tool failures in Coder phase (last tool: {tool_name}).",
                                            summary_t=tool_feedback[:600],
                                            auto_trigger=True,
                                        )
                                        break
                                else:
                                    coder_consecutive_errors[0] = 0
                            if getattr(self, "is_running", True):
                                try:
                                    self.call_from_thread(self.refresh)
                                except RuntimeError:
                                    pass
                            idx += 1

                _flush_unanswered_native_tcs()

                if plan_delivered[0]:
                    break

                if is_worker_aborted():
                    break

                _prepare_next_turn()
                # Also without announcing "Thinking" here. This line ran at the
                # top of every agent turn, including the ones where the model
                # answers straight away, so the word appeared before any
                # reasoning existed. The thinking block and the input-bar marker
                # are both driven by what actually arrives now.
                _call_card("clear_generating_tool")

        if (
            turn > 1
            and not is_worker_aborted()
            and not had_api_err
            and not completed_subagent_roles
            and not str(getattr(_card(), "raw_text", "") or live_state.get("live_text") or "").strip()
        ):
            try:
                _prepare_next_turn()
                synth_chunks: List[str] = []
                synth_prompt = FINAL_ANSWER
                synth_messages = [{"role": "system", "content": self.system_prompt}] + list(request_messages) + [
                    {"role": "user", "content": synth_prompt}
                ]

                _last_synth_render = [0.0]

                def _on_synth_token(ch: str) -> None:
                    if is_worker_aborted():
                        return
                    synth_chunks.append(ch)
                    now_s = time.monotonic()
                    if now_s - _last_synth_render[0] < 0.04:
                        return
                    _last_synth_render[0] = now_s
                    acc_s = "".join(synth_chunks)
                    clean_s = self.agent_runner.strip_xml_tool_calls(acc_s) if self.agent_runner else acc_s
                    clean_s = re.sub(r'</?(?:tool_response|tool_call|function_call|tool:\w+)[^>]*>', '', clean_s, flags=re.IGNORECASE)
                    clean_s = re.sub(r'<[a-zA-Z0-9_:|/-]*$', '', clean_s)
                    live_state["live_text"] = clean_s
                    _post_card(
                        "update_content",
                        clean_s,
                        coalesce_key=f"text:{worker_session_id}",
                        scroll=True,
                    )

                synth_usage: Dict[str, Any] = {}
                s_t0 = time.time()
                if worker_provider == "local_gguf":
                    s_resp, _ = self.gguf_loader.stream_chat(
                        messages=synth_messages,
                        temperature=gen_params.get("temperature", 0.3),
                        max_tokens=gen_params.get("max_tokens", 0),
                        on_token=_on_synth_token,
                        model_filename=worker_model_id,
                        is_aborted=is_worker_aborted,
                        on_usage=synth_usage.update,
                    )
                else:
                    s_resp, _ = stream_chat_completion(
                        provider_id=worker_provider,
                        model_id=worker_model_id,
                        messages=synth_messages,
                        api_key=api_key,
                        generation_params=gen_params,
                        tools=None,
                        on_token=_on_synth_token,
                        is_aborted=is_worker_aborted,
                        on_usage=synth_usage.update,
                    )
                s_dt = max(0.05, time.time() - s_t0)
                final_s = "".join(synth_chunks) or s_resp or ""
                final_s = (self.agent_runner.strip_xml_tool_calls(final_s) if self.agent_runner else final_s).strip()
                final_s = re.sub(r'</?(?:tool_response|tool_call|function_call|tool:\w+)[^>]*>', '', final_s, flags=re.IGNORECASE).strip()
                if final_s:
                    _call_card("update_last_body", final_s)
                    _add_message({"role": "assistant", "content": final_s})
                    _rec_assistant(final_s)
                    live_state["live_text"] = ""
                    s_is_est = bool(synth_usage.get("estimated", False))
                    raw_sp = int(synth_usage.get("prompt_tokens") or 0)
                    s_p_tok = raw_sp if (raw_sp > 0 and not s_is_est) else estimate_token_count(synth_messages)
                    raw_sc = int(synth_usage.get("completion_tokens") or 0)
                    s_c_tok = raw_sc if (raw_sc > 0 and not s_is_est) else estimate_token_count([{"content": final_s}])
                    s_cached = int(synth_usage.get("cached_tokens") or 0)
                    s_reas = int(synth_usage.get("reasoning_tokens") or 0)
                    total_prompt_tokens += s_p_tok
                    total_completion_tokens += s_c_tok
                    total_cached_tokens += s_cached
                    total_reasoning_tokens += s_reas
                    total_tokens = total_prompt_tokens + total_completion_tokens
                    total_gen_time += s_dt
                    worker_stats["tokens_in"] = worker_stats.get("tokens_in", 0) + s_p_tok
                    worker_stats["tokens_out"] = worker_stats.get("tokens_out", 0) + s_c_tok
                    worker_stats["tokens_cached"] = worker_stats.get("tokens_cached", 0) + s_cached
                    worker_stats["tokens_reasoning"] = worker_stats.get("tokens_reasoning", 0) + s_reas
                    worker_stats["total_tokens"] = worker_stats["tokens_in"] + worker_stats["tokens_out"]
                    if self.current_session_id == worker_session_id:
                        self.stats.update(worker_stats)
                    step_records.append({
                        "provider_id": worker_provider,
                        "model_id": worker_model_id,
                        "tokens_in": s_p_tok,
                        "tokens_out": s_c_tok,
                        "tokens_cached": s_cached,
                        "tokens_reasoning": s_reas,
                    })
            except Exception:
                pass

        if auto_tests.summary:
            _call_card("append_text_block", auto_tests.summary)
            _rec_assistant(auto_tests.summary)

        elapsed = time.time() - start_time
        tok_s = (total_completion_tokens / total_gen_time) if total_gen_time > 0 else 0.0
        worker_stats["tok_per_sec"] = tok_s
        if self.current_session_id == worker_session_id:
            self.stats["tok_per_sec"] = tok_s
        _clear_live_step_state()

        turn_completed = False
        # The next turn may start as soon as Done is shown, so take what the
        # steps below need from the shared state now.
        turn_files = list(getattr(self, "_last_modified_files", None) or [])
        turn_diff = dict(getattr(self, "_turn_diff_stats", None) or {})

        if is_worker_aborted():
            assistant_card.abort_requested = True
            _call_card("clear_generating_tool")
            _call_card("abort")
        elif not had_api_err:
            _call_card("clear_generating_tool")
            _add_transcript({
                "kind": "turn_done",
                "elapsed": elapsed,
                "tokens": total_completion_tokens,
                "tokens_in": total_prompt_tokens,
                "tokens_out": total_completion_tokens,
                "tok_s": tok_s,
            })
            _call_card(
                "finish",
                elapsed,
                total_completion_tokens,
                tok_s,
                tokens_in=total_prompt_tokens,
                tokens_out=total_completion_tokens,
            )

            def _release_session() -> None:
                # Done is on screen: a message typed now starts right away
                # instead of waiting for the saving below.
                if _superseded():
                    return
                if worker_agent_mode == "code" and turn_files and self.current_session_id == worker_session_id:
                    self._post_turn_approval_active = True
                if not self._get_prompt_queue(worker_session_id):
                    self._active_generation_sessions.discard(worker_session_id)

            self.call_from_thread(_release_session)

            turn_completed = True

        try:
            saved = False
            if self.current_session_id == worker_session_id:
                try:
                    self.call_from_thread(self._save_current_session)
                    saved = True
                except Exception:
                    saved = False
            if not saved:
                self._save_session_data(
                    session_id=worker_session_id,
                    messages=worker_messages,
                    transcript=worker_transcript,
                    stats=worker_stats,
                    model_id=worker_model_id,
                    workdir=worker_workdir,
                    agent_mode=worker_agent_mode,
                )
        except Exception:
            pass
        live_state["session_saved"] = True

        if worker_agent_mode == "code" and turn_files and self.current_session_id == worker_session_id:
            unique_files = list(dict.fromkeys(turn_files))
            cnt = len(unique_files)
            adds = turn_diff.get("added", 0)
            dels = turn_diff.get("deleted", 0)
            diff_lines_str = f"+{adds} -{dels} lines" if (adds or dels) else ""
            summary_target = unique_files[0] if cnt == 1 else f"{cnt} files"
            details = {
                "action": "edit",
                "path": summary_target,
                "file_count": cnt,
                "diff_info": diff_lines_str,
                "files": unique_files,
                "lines_added": adds,
                "lines_deleted": dels,
            }
            try:
                perm_res = run_permission_hooks(worker_workdir, "edit", details)
                if perm_res.get("blocked"):
                    self.call_from_thread(lambda: self._feedback(perm_res.get("reason") or "Denied by PermissionRequest hook.", severity="warning"))
                    details["hook_denied"] = True
            except Exception:
                pass
            def _show_turn_approval():
                self._post_turn_approval_active = True
                try:
                    bar = self.query_one("#approval-bar", ApprovalBar)
                    bar.show_request(details)
                except Exception:
                    pass
            self.call_from_thread(_show_turn_approval)
        elif self.current_session_id == worker_session_id and not is_worker_aborted():
            # No pending approval: the turn is done, so snapshot it now.
            # In code mode with file changes the checkpoint waits for the user
            # to accept the changes (see on_approval_action_selected). The
            # snapshot runs off the UI thread: it used to freeze the spinner
            # and delay the next queued prompt by seconds.
            self._create_turn_checkpoint_async()

        if turn_completed:
            try:
                summary_msg = f"Turn complete · {total_completion_tokens} tokens ({total_prompt_tokens} in / {total_completion_tokens} out) ({tok_s:.1f} tok/s)"
                if turn_files:
                    unique_cnt = len(set(turn_files))
                    summary_msg += f" · Modified {unique_cnt} file(s)"
                if bool((self.settings.config.get("ui") or {}).get("desktop_notifications", True)):
                    send_desktop_notification("CMDAI CODE", summary_msg)
            except Exception:
                pass

        try:
            if step_records and not had_api_err:
                from ...core.usage_stats import record_turn_usage
                sess_mgr = getattr(self, "session_manager", None)
                sess_dir = getattr(sess_mgr, "repo_sessions_dir", "") or ""
                if sess_dir:
                    tools_delta = max(0, int(worker_stats.get("tools_run", 0) or 0) - turn_tools_start)
                    msgs_delta = max(1, len(worker_messages) - turn_msgs_start)
                    s_title = str(getattr(self, "current_session_title", "") or "").strip()
                    if not s_title:
                        for _m in worker_messages:
                            if isinstance(_m, dict) and _m.get("role") == "user":
                                _uc = str(_m.get("content") or "").strip().splitlines()
                                if _uc:
                                    s_title = _uc[0][:44]
                                    break
                    record_turn_usage(
                        sessions_dir=sess_dir,
                        session_id=worker_session_id,
                        step_records=step_records,
                        tools_run=tools_delta,
                        messages_count=msgs_delta,
                        duration_secs=elapsed,
                        tok_s=tok_s,
                        session_title=s_title,
                    )
        except Exception:
            pass

        # Checklist is maintained in self.agent_ctx.todo_list and synced in session state.

        if self.current_session_id == worker_session_id and not _superseded():
            self.abort_requested = False

