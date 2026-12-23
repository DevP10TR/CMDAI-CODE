"""Side Chat split pane — Antigravity-style read-only Side Chat with tools & main-chat awareness."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from textual import events, on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Static, TextArea

from .cards import AssistantTurnCard, UserMessageCard
from .input_box import AutoExpandingInput

_SIDE_BLOCKED_TOOLS = frozenset({
    "write", "edit", "multi_edit", "command", "bash", "shell", "terminal",
    "run_command", "todo", "subagent", "spawn_subagent", "task",
    "question", "browser", "shots", "screenshot",
})
_SIDE_MAX_STEPS = 12
_AT_MENTION_RE = re.compile(r"@([^\s@]+)")


def _format_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _tool_target_preview(args: Dict[str, Any], tool_name: str = "") -> str:
    if not isinstance(args, dict):
        return "." if str(tool_name or "").lower().strip() == "ls" else ""
    for k in (
        "path", "file_path", "filepath", "filePath", "file", "filename",
        "TargetFile", "dest", "destination", "pattern", "query", "q",
        "cmd", "command", "command_line", "commandLine", "url", "dir", "directory",
    ):
        v = args.get(k)
        if v:
            return str(v)
    if str(tool_name or "").lower().strip() == "ls":
        return "."
    return ""


class SideChatPane(Vertical):
    """Independent right-hand read-only Side Chat pane with tools and main-chat context."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._messages: List[Dict[str, Any]] = []
        self._is_generating: bool = False
        self._abort_event: threading.Event = threading.Event()
        self._current_card: Optional[AssistantTurnCard] = None
        self._esc_cancel_armed_until: float = 0.0
        self._turn_cards: List[Tuple[UserMessageCard, AssistantTurnCard]] = []
        self.thinking_level: Optional[str] = None
        self._context_tokens: int = 0
        self._spinner_idx: int = 0
        self._spinner_timer = None

    def compose(self) -> ComposeResult:
        yield VerticalScroll(id="side-chat-scroll")
        with Vertical(id="side-bottom-dock"):
            with Vertical(id="side-input-card"):
                yield VerticalScroll(id="side-cmd-hints")
                yield AutoExpandingInput(id="side-prompt-input")
                with Horizontal(id="side-input-meta-bar"):
                    yield Static("", id="side-meta-left", classes="meta-clickable")
                    yield Static("[dim #6e7681]·[/]", id="side-meta-thinking-sep", classes="meta-sep")
                    yield Static("", id="side-meta-thinking", classes="meta-clickable")
                    yield Static("", id="side-meta-spacer")
                    yield Static("[#8b949e]● voice[/]", id="side-meta-mic", classes="meta-clickable")
            with Horizontal(id="side-chat-bottom-row"):
                yield Static("", id="side-meta-right")
                yield Static("", id="side-bottom-info")

    def on_mount(self) -> None:
        self.refresh_meta()

    def _estimate_tokens(self) -> int:
        msg_toks = sum(len(str(m.get("content", "") or "")) for m in self._messages) // 4
        return max(int(getattr(self, "_context_tokens", 0) or 0), msg_toks)

    def _refresh_bottom_row(self) -> None:
        app = getattr(self, "app", None)
        try:
            cancel_w = self.query_one("#side-meta-right", Static)
            if self._is_generating:
                armed = time.monotonic() < float(getattr(self, "_esc_cancel_armed_until", 0.0) or 0.0)
                cancel_w.update("[bold #d29922]esc: cancel[/]" if armed else "[dim]esc: cancel[/dim]")
            else:
                self._esc_cancel_armed_until = 0.0
                cancel_w.update("")
        except Exception:
            pass

        workdir_label = ""
        limit = 128000
        if app is not None:
            wdir = str(getattr(app, "workdir", "") or "")
            if wdir:
                workdir_label = os.path.basename(wdir) or wdir
            try:
                if hasattr(app, "_dynamic_limit"):
                    lim_val = int(app._dynamic_limit() or 0)
                    if lim_val > 0:
                        limit = lim_val
            except Exception:
                pass
        toks = self._estimate_tokens()
        pct = min(100, int((toks * 100) / max(1, limit)))
        parts = [f"{_format_tokens(toks)} ({pct}%)"]
        if workdir_label:
            parts.append(workdir_label)
        try:
            self.query_one("#side-bottom-info", Static).update(f"[dim]{'  ·  '.join(parts)}[/dim]")
        except Exception:
            pass

    def _effective_thinking_level(self) -> str:
        if self.thinking_level is not None:
            return str(self.thinking_level).strip() or "off"
        app = getattr(self, "app", None)
        return str(getattr(app, "thinking_level", "") or "off").strip() or "off"

    def refresh_meta(self) -> None:
        """Reuse main chat's model markup and render Side Chat's own thinking level (no mode)."""
        app = getattr(self, "app", None)
        left_markup = ""
        thinking_markup = ""
        if app is not None:
            model_id = str(getattr(app, "current_model_id", "") or "")
            provider = str(getattr(app, "current_provider", "") or "")
            model_label = ""
            try:
                from ...core.capabilities import clean_model_name

                if model_id:
                    model_label = clean_model_name(model_id)
            except Exception:
                model_label = ""
            if not model_label:
                try:
                    if hasattr(app, "_display_model_name") and model_id:
                        model_label = str(app._display_model_name(model_id, provider) or model_id)
                    else:
                        model_label = model_id
                except Exception:
                    model_label = model_id
            if model_label:
                # Side Chat's own spinner animates ONLY while Side Chat itself is generating.
                glyph = ["⌬", "✻"][self._spinner_idx % 2] if self._is_generating else "⌬"
                left_markup = f"[#58a6ff]{glyph}[/]  [bold #e6edf3]{model_label}[/]"

            model_id = str(getattr(app, "current_model_id", "") or "")
            t_lvl = self._effective_thinking_level()
            supports_think = False
            cap = getattr(app, "_cap", None)
            if cap is not None and getattr(cap, "thinking", False):
                supports_think = True
            else:
                try:
                    from ...core.capabilities import get_model_capability

                    cap = get_model_capability(model_id) if model_id else None
                    supports_think = bool(cap and cap.thinking)
                except Exception:
                    supports_think = False
            if t_lvl and (supports_think or t_lvl.lower() != "off"):
                thinking_markup = f"[b #58a6ff]{t_lvl}[/]"

        try:
            self.query_one("#side-meta-left", Static).update(left_markup)
            sep = self.query_one("#side-meta-thinking-sep", Static)
            th = self.query_one("#side-meta-thinking", Static)
            if thinking_markup:
                sep.styles.display = "block"
                th.styles.display = "block"
                th.update(thinking_markup)
            else:
                sep.styles.display = "none"
                th.styles.display = "none"
                th.update("")
        except Exception:
            pass
        self._refresh_bottom_row()

    def format_transcript_for_main(self, max_chars: int = 6000) -> str:
        """Format Side Chat transcript for injection into main chat via @side."""
        if not self._messages:
            return ""
        entries: List[str] = []
        total = 0
        for m in self._messages[-10:]:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "").upper()
            content = str(m.get("content") or "").strip()
            if not role or not content:
                continue
            entry = f"[{role}]: {content}"
            if total + len(entry) > max_chars:
                remain = max_chars - total
                if remain > 80:
                    entries.append(entry[:remain] + "…")
                break
            entries.append(entry)
            total += len(entry)
        if not entries:
            return ""
        return "<side_chat_context>\n" + "\n\n".join(entries) + "\n</side_chat_context>"

    def _build_main_chat_context(self) -> str:
        """Read-only summary of recent main-chat turns & modified files (never mutates main)."""
        app = getattr(self, "app", None)
        if app is None:
            return ""
        msgs = list(getattr(app, "messages", None) or [])
        mod_files = list(getattr(app, "_last_modified_files", None) or [])[-6:]
        lines: List[str] = []
        total_len = 0
        for m in msgs[-4:]:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            content = str(m.get("content") or "").strip()
            if not content:
                continue
            snippet = content[:550] + ("…" if len(content) > 550 else "")
            entry = f"[{role.upper()}]: {snippet}"
            if total_len + len(entry) > 2000:
                break
            lines.append(entry)
            total_len += len(entry)
        live_snippet = ""
        try:
            if getattr(app, "is_generating", False):
                live_card = getattr(app, "_current_assistant_card", None)
                live_raw = str(getattr(live_card, "raw_text", "") or "").strip() if live_card else ""
                if live_raw:
                    live_snippet = live_raw[-600:] if len(live_raw) > 600 else live_raw
        except Exception:
            live_snippet = ""
        if not lines and not mod_files and not live_snippet:
            return ""
        parts = ["MAIN CHAT CONTEXT (read-only snapshot for awareness):"]
        if mod_files:
            parts.append("Recently touched files: " + ", ".join(str(f) for f in mod_files))
        parts.extend(lines)
        if live_snippet:
            parts.append(f"[ASSISTANT (in progress)]: {live_snippet}")
        return "\n".join(parts)

    def _resolve_at_files(self, text: str) -> str:
        """Read-only resolution of @file mentions against app.workdir."""
        app = getattr(self, "app", None)
        workdir = str(getattr(app, "workdir", "") or "") if app else ""
        if not workdir or "@" not in text:
            return ""
        chunks: List[str] = []
        seen: set[str] = set()
        for raw_rel in _AT_MENTION_RE.findall(text):
            rel = raw_rel.strip().strip(",.;:!?()[]{}\"'")
            if not rel or rel in seen:
                continue
            seen.add(rel)
            cand = os.path.normpath(os.path.join(workdir, rel))
            if not os.path.isfile(cand):
                continue
            try:
                with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                    data = fh.read(24_000)
                chunks.append(f"--- @{rel} ---\n{data}")
            except Exception:
                pass
        if not chunks:
            return ""
        return "Attached read-only files:\n\n" + "\n\n".join(chunks)

    def on_click(self, event: events.Click) -> None:
        wid = getattr(getattr(event, "widget", None), "id", "")
        app = getattr(self, "app", None)
        if app is None:
            return
        if wid == "side-meta-left" and hasattr(app, "action_open_models"):
            app.action_open_models()
        elif wid == "side-meta-thinking":
            try:
                from ..modals.thinking import ThinkingModal
                from ...core.capabilities import cycle_order

                cap = app._capability() if hasattr(app, "_capability") else None
                levels = cycle_order(cap.levels) if (cap and cap.thinking) else []
                if not levels:
                    if hasattr(app, "notify"):
                        mname = (
                            app._display_model_name(
                                getattr(app, "current_model_id", ""),
                                getattr(app, "current_provider", ""),
                            )
                            if hasattr(app, "_display_model_name")
                            else getattr(app, "current_model_id", "Model")
                        )
                        app.notify(f"{mname} does not reason", severity="warning", timeout=3.0)
                    return

                def _on_side_picked(lvl: Optional[str]) -> None:
                    if lvl:
                        self.thinking_level = str(lvl).strip()
                        self.refresh_meta()

                mname = (
                    app._display_model_name(
                        getattr(app, "current_model_id", ""),
                        getattr(app, "current_provider", ""),
                    )
                    if hasattr(app, "_display_model_name")
                    else getattr(app, "current_model_id", "")
                )
                app.push_screen(
                    ThinkingModal(
                        self._effective_thinking_level(),
                        mname,
                        getattr(app, "current_provider", ""),
                        cap=cap,
                    ),
                    _on_side_picked,
                )
            except Exception:
                pass
        elif wid == "side-meta-mic" and hasattr(app, "action_toggle_voice_dictation"):
            app._voice_target_input_id = "side-prompt-input"
            app.action_toggle_voice_dictation()

    @on(TextArea.Changed, "#side-prompt-input")
    def _on_side_input_changed(self, event: TextArea.Changed) -> None:
        if isinstance(event.text_area, AutoExpandingInput):
            ta = event.text_area
            ta._update_auto_height()
            app = getattr(self, "app", None)
            if app is not None and hasattr(app, "_refresh_command_hints"):
                self.call_after_refresh(lambda: app._refresh_command_hints(ta))

    @on(AutoExpandingInput.Submitted)
    def _on_side_input_submitted(self, event: AutoExpandingInput.Submitted) -> None:
        if getattr(event.control, "id", "") != "side-prompt-input":
            return
        event.stop()
        app = getattr(self, "app", None)
        if app is not None and hasattr(app, "_hide_hints"):
            try:
                app._hide_hints()
            except Exception:
                pass
        text = str(getattr(event, "value", "") or "").strip()
        if text:
            self.submit_prompt(text)

    def _disarm_esc_cancel(self) -> None:
        if time.monotonic() >= float(getattr(self, "_esc_cancel_armed_until", 0.0) or 0.0):
            self._esc_cancel_armed_until = 0.0
            self._refresh_bottom_row()

    def handle_escape(self) -> bool:
        """2x Esc cancel while generating; returns False when idle so panel closes."""
        if not self._is_generating:
            return False
        now_m = time.monotonic()
        if now_m < float(getattr(self, "_esc_cancel_armed_until", 0.0) or 0.0):
            self.abort_generation()
            return True
        self._esc_cancel_armed_until = now_m + 2.5
        self._refresh_bottom_row()
        try:
            self.set_timer(2.6, self._disarm_esc_cancel)
        except Exception:
            pass
        return True

    def show_user_actions(self, turn_id: int) -> None:
        """Open the same message actions modal (Copy / Revert) for a Side Chat turn."""
        if not (0 <= turn_id < len(self._turn_cards)):
            return
        user_card, asst_card = self._turn_cards[turn_id]
        app = getattr(self, "app", None)
        if app is None:
            return

        def _on_action(res: Any) -> None:
            act = str(res or "").lower()
            if act == "copy_prompt":
                from .helpers import copy_text_to_clipboard

                copy_text_to_clipboard(str(getattr(user_card, "prompt", "") or ""))
            elif act == "copy_response":
                from .helpers import copy_text_to_clipboard

                copy_text_to_clipboard(str(getattr(asst_card, "raw_text", "") or ""))
            elif act in ("revert", "revert_to_turn"):
                self.revert_to_turn(turn_id)

        try:
            from ..modals.actions import MessageActionsModal

            app.push_screen(MessageActionsModal(turn_id=turn_id, is_user=True), _on_action)
        except Exception:
            pass

    def revert_to_turn(self, turn_id: int) -> Optional[str]:
        """Remove turn_id and subsequent turns from Side Chat only; return prompt text."""
        if not (0 <= turn_id < len(self._turn_cards)):
            return None
        if self._is_generating:
            self.abort_generation()
        reverted_prompt = str(getattr(self._turn_cards[turn_id][0], "prompt", "") or "")
        for u_card, a_card in self._turn_cards[turn_id:]:
            try:
                u_card.remove()
            except Exception:
                pass
            try:
                a_card.remove()
            except Exception:
                pass
        self._turn_cards = self._turn_cards[:turn_id]
        user_seen = 0
        cut_idx = len(self._messages)
        for i, m in enumerate(self._messages):
            if m.get("role") == "user":
                if user_seen == turn_id:
                    cut_idx = i
                    break
                user_seen += 1
        self._messages = self._messages[:cut_idx]
        if not self._messages:
            self._context_tokens = 0
        else:
            self._context_tokens = sum(len(str(m.get("content", "") or "")) for m in self._messages) // 4
        try:
            inp = self.query_one("#side-prompt-input", AutoExpandingInput)
            inp.text = reverted_prompt
            inp.move_cursor(inp.document.end)
            inp.focus()
        except Exception:
            pass
        self._refresh_bottom_row()
        return reverted_prompt

    def _start_meta_spinner(self) -> None:
        self._stop_meta_spinner(reset_idx=True)
        try:
            self._spinner_timer = self.set_interval(0.25, self._tick_meta_spinner)
        except Exception:
            self._spinner_timer = None

    def _stop_meta_spinner(self, reset_idx: bool = True) -> None:
        if self._spinner_timer is not None:
            try:
                self._spinner_timer.stop()
            except Exception:
                pass
            self._spinner_timer = None
        if reset_idx:
            self._spinner_idx = 0

    def _tick_meta_spinner(self) -> None:
        if not self._is_generating:
            self._stop_meta_spinner()
            self.refresh_meta()
            return
        self._spinner_idx = (self._spinner_idx + 1) % 2
        self.refresh_meta()

    def abort_generation(self) -> bool:
        """Abort active side-chat generation. Returns True if something was aborted."""
        if not self._is_generating:
            return False
        self._esc_cancel_armed_until = 0.0
        self._abort_event.set()
        card = self._current_card
        if card is not None:
            try:
                card.abort_requested = True
                card.finish_thinking()
                card.finish(0.0)
            except Exception:
                pass
        self._is_generating = False
        self._stop_meta_spinner()
        self.refresh_meta()
        return True

    def _scroll_end(self) -> None:
        try:
            sc = self.query_one("#side-chat-scroll", VerticalScroll)
            sc.scroll_end(animate=False)
        except Exception:
            pass

    def submit_prompt(self, text: str) -> None:
        clean = str(text or "").strip()
        if not clean:
            return
        if self._is_generating:
            self.abort_generation()

        app = getattr(self, "app", None)
        provider_id = str(getattr(app, "current_provider", "") or "") if app else ""
        model_id = str(getattr(app, "current_model_id", "") or "") if app else ""
        thinking_level = self._effective_thinking_level()
        workdir = str(getattr(app, "workdir", "") or ".") if app else "."

        submitted_images: List[str] = []
        if app is not None:
            pending_imgs = getattr(app, "_pending_user_images", None)
            if isinstance(pending_imgs, list) and pending_imgs:
                submitted_images = [str(p) for p in pending_imgs if p]
                app._pending_user_images = []

        display_model = model_id or "model"
        if app is not None and hasattr(app, "_display_model_name") and model_id:
            try:
                display_model = str(app._display_model_name(model_id, provider_id) or model_id)
            except Exception:
                pass

        has_thinking = bool(thinking_level and thinking_level.lower() != "off")
        user_msg: Dict[str, Any] = {"role": "user", "content": clean}
        if submitted_images:
            user_msg["images"] = submitted_images
        self._messages.append(user_msg)

        scroll = self.query_one("#side-chat-scroll", VerticalScroll)
        turn_idx = len(self._turn_cards)
        user_card = UserMessageCard(clean, turn_id=turn_idx)
        card = AssistantTurnCard(display_model, has_thinking=has_thinking, turn_id=turn_idx)
        self._turn_cards.append((user_card, card))
        self._current_card = card
        scroll.mount(user_card)
        scroll.mount(card)
        self._scroll_end()

        self._abort_event = threading.Event()
        abort_ev = self._abort_event
        self._is_generating = True
        self._start_meta_spinner()
        self.refresh_meta()

        api_key = ""
        if app is not None:
            settings = getattr(app, "settings", None)
            if settings is not None and hasattr(settings, "get_api_key"):
                try:
                    api_key = str(settings.get_api_key(provider_id) or "")
                except Exception:
                    api_key = ""

        try:
            from ...agent.runner import get_agent_system_prompt

            sys_prompt = get_agent_system_prompt(workdir=workdir, mode="side")
        except Exception:
            sys_prompt = (
                "You are a concise, read-only Side Chat assistant. "
                "Do NOT modify files or run shell commands."
            )

        main_ctx = self._build_main_chat_context()
        if main_ctx:
            sys_prompt = f"{sys_prompt}\n\n{main_ctx}"

        attached_ctx = self._resolve_at_files(clean)
        if attached_ctx:
            sys_prompt = f"{sys_prompt}\n\n{attached_ctx}"

        req_messages: List[Dict[str, Any]] = [
            {"role": "system", "content": sys_prompt},
            *[dict(m) for m in self._messages],
        ]
        gen_params: Dict[str, Any] = {}
        if has_thinking:
            gen_params["thinking_level"] = thinking_level

        ro_tools: Optional[List[Dict[str, Any]]] = None
        try:
            from ...agent.tool_specs import get_native_tool_schemas

            schemas = get_native_tool_schemas(mode="plan")
            ro_tools = [
                s for s in schemas
                if str((s.get("function") or {}).get("name", "")).lower() not in _SIDE_BLOCKED_TOOLS
            ]
        except Exception:
            ro_tools = None

        def _worker() -> None:
            start_t = time.time()
            final_text = ""
            err_msg = ""

            def _ui(fn, *args) -> None:
                if app is None:
                    return
                try:
                    app.call_from_thread(fn, *args)
                except Exception:
                    pass

            runner = getattr(app, "agent_runner", None) if app is not None else None
            side_ctx = None
            try:
                from ...agent.runner import AgentRunner
                from ...agent.tools import AgentContext

                side_ctx = AgentContext(workdir=workdir)
                side_ctx.mode = "plan"
                if runner is None:
                    runner = AgentRunner(side_ctx)
            except Exception:
                pass

            try:
                from ...core.providers import stream_chat_completion

                ended_with_tools = False
                for step in range(_SIDE_MAX_STEPS):
                    if abort_ev.is_set():
                        break
                    if step > 0:
                        _ui(card.prepare_for_next_turn)

                    chunks: List[str] = []
                    think_chunks: List[str] = []
                    step_usage: Dict[str, Any] = {}
                    last_render = [0.0]
                    last_think_render = [0.0]

                    def _on_token(tok: str) -> None:
                        if abort_ev.is_set() or not tok:
                            return
                        chunks.append(tok)
                        now = time.time()
                        if now - last_render[0] >= 0.04:
                            last_render[0] = now
                            preview = "".join(chunks)
                            if runner is not None and hasattr(runner, "strip_xml_tool_calls"):
                                try:
                                    preview = runner.strip_xml_tool_calls(preview)
                                except Exception:
                                    pass
                            _ui(card.update_content, preview)
                            _ui(self._scroll_end)

                    def _on_thinking(th: str) -> None:
                        if abort_ev.is_set() or not th:
                            return
                        think_chunks.append(th)
                        now = time.time()
                        if now - last_think_render[0] >= 0.05:
                            last_think_render[0] = now
                            _ui(card.sync_thinking, "".join(think_chunks))
                            _ui(self._scroll_end)

                    def _on_usage(u: Dict[str, Any]) -> None:
                        if isinstance(u, dict):
                            step_usage.update(u)

                    text_res, think_res = stream_chat_completion(
                        provider_id,
                        model_id,
                        req_messages,
                        api_key=api_key,
                        generation_params=gen_params,
                        on_token=_on_token,
                        on_thinking=_on_thinking,
                        on_usage=_on_usage,
                        is_aborted=abort_ev.is_set,
                        tools=ro_tools,
                    )
                    if abort_ev.is_set():
                        break
                    step_raw = (text_res or "".join(chunks)).strip()
                    step_think = (think_res or "".join(think_chunks)).strip()
                    if step_think:
                        _ui(card.sync_thinking, step_think)
                    _ui(card.finish_thinking)

                    req_chars = sum(len(str(m.get("content", "") or "")) for m in req_messages)
                    est_ctx = (req_chars + len(step_raw) + len(step_think)) // 4
                    usage_tot = int(
                        step_usage.get("total_tokens")
                        or (int(step_usage.get("prompt_tokens") or step_usage.get("input_tokens") or 0)
                            + int(step_usage.get("completion_tokens") or step_usage.get("output_tokens") or 0))
                        or 0
                    )
                    self._context_tokens = max(self._context_tokens, est_ctx, usage_tot)
                    _ui(self._refresh_bottom_row)

                    xml_calls: List[Tuple[str, Dict[str, Any]]] = []
                    if runner is not None and hasattr(runner, "parse_xml_tool_calls"):
                        try:
                            xml_calls = runner.parse_xml_tool_calls(step_raw)
                        except Exception:
                            xml_calls = []

                    all_calls = xml_calls
                    if not all_calls:
                        ended_with_tools = False
                        prose = step_raw
                        if runner is not None and hasattr(runner, "strip_xml_tool_calls"):
                            try:
                                prose = runner.strip_xml_tool_calls(step_raw).strip()
                            except Exception:
                                prose = step_raw
                        if prose:
                            final_text = prose
                            _ui(card.update_content, prose)
                            _ui(self._scroll_end)
                        break

                    ended_with_tools = True

                    req_messages.append({"role": "assistant", "content": step_raw})
                    tool_outputs: List[str] = []

                    segments: List[Tuple[str, Any]] = []
                    if runner is not None and hasattr(runner, "parse_chronological_segments"):
                        try:
                            segments = runner.parse_chronological_segments(step_raw)
                        except Exception:
                            segments = []
                    if not segments:
                        segments = [("tool", c) for c in all_calls]

                    saw_tool_in_step = False
                    for seg_kind, seg_data in segments:
                        if abort_ev.is_set():
                            break
                        if seg_kind == "text":
                            seg_text = str(seg_data or "").strip()
                            if seg_text:
                                final_text = seg_text
                                if saw_tool_in_step:
                                    _ui(card.append_text_block, seg_text)
                                else:
                                    _ui(card.update_content, seg_text)
                                _ui(self._scroll_end)
                            continue
                        if seg_kind != "tool":
                            continue

                        saw_tool_in_step = True
                        t_name, t_args = seg_data
                        low_name = str(t_name or "").lower().strip()
                        t_target = _tool_target_preview(t_args if isinstance(t_args, dict) else {}, low_name)
                        if low_name in _SIDE_BLOCKED_TOOLS:
                            res: Dict[str, Any] = {
                                "success": False,
                                "error": f"Tool '{low_name}' is disabled in Side Chat (read-only).",
                            }
                        elif runner is not None and hasattr(runner, "execute_tool"):
                            _ui(card.add_tool, low_name, t_target)
                            _ui(self._scroll_end)
                            try:
                                str_args = {str(k): str(v) for k, v in (t_args or {}).items()}
                                res = runner.execute_tool(
                                    low_name, str_args, ctx=side_ctx, ask=False, notify=False
                                )
                            except Exception as exc:
                                res = {"success": False, "error": str(exc)}
                            _ui(card.finish_tool, res, low_name, t_target)
                            _ui(self._scroll_end)
                        else:
                            res = {"success": False, "error": "Tool runner unavailable."}

                        body = res.get("content") or res.get("result") or res.get("error") or json.dumps(res)
                        tool_outputs.append(f"<tool_response name=\"{low_name}\">\n{str(body)[:12000]}\n</tool_response>")

                    if tool_outputs:
                        req_messages.append({"role": "user", "content": "\n\n".join(tool_outputs)})

                if (ended_with_tools or not final_text) and not abort_ev.is_set():
                    _ui(card.prepare_for_next_turn)
                    req_messages.append({
                        "role": "user",
                        "content": "Summarize what you found from the tools above and answer the user's question concisely without calling more tools.",
                    })
                    final_chunks: List[str] = []
                    final_usage: Dict[str, Any] = {}

                    def _on_final_tok(tok: str) -> None:
                        if abort_ev.is_set() or not tok:
                            return
                        final_chunks.append(tok)
                        _ui(card.update_content, "".join(final_chunks))
                        _ui(self._scroll_end)

                    def _on_final_usage(u: Dict[str, Any]) -> None:
                        if isinstance(u, dict):
                            final_usage.update(u)

                    f_res, _ = stream_chat_completion(
                        provider_id,
                        model_id,
                        req_messages,
                        api_key=api_key,
                        generation_params=gen_params,
                        on_token=_on_final_tok,
                        on_usage=_on_final_usage,
                        is_aborted=abort_ev.is_set,
                        tools=None,
                    )
                    final_text = (f_res or "".join(final_chunks)).strip()
                    if final_text and not abort_ev.is_set():
                        _ui(card.update_content, final_text)
                        _ui(self._scroll_end)
                    f_req_chars = sum(len(str(m.get("content", "") or "")) for m in req_messages)
                    f_est = (f_req_chars + len(final_text)) // 4
                    f_tot = int(final_usage.get("total_tokens") or 0)
                    self._context_tokens = max(self._context_tokens, f_est, f_tot)
                    _ui(self._refresh_bottom_row)

            except Exception as exc:
                err_msg = str(exc)

            elapsed = max(0.0, time.time() - start_t)
            if not abort_ev.is_set():
                if err_msg and not final_text:
                    final_text = f"**Error**: {err_msg}"
                    _ui(card.update_content, final_text)
                if final_text:
                    self._messages.append({"role": "assistant", "content": final_text})
                _ui(card.finish_thinking)
                _ui(card.finish, elapsed)
                _ui(self._scroll_end)
            if self._abort_event is abort_ev:
                self._is_generating = False
                _ui(self._stop_meta_spinner)
                _ui(self.refresh_meta)

        threading.Thread(target=_worker, daemon=True).start()
