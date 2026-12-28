import datetime
import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Static, TextArea

from ...agent.runner import AgentRunner
from ...agent.tools import AgentContext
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
from ...core.engine import SimpleGGUFLoader
from ...core.path_utils import normalize_separators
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
from ...core.providers import TOOL_COMPLETE_PATTERNS, is_stream_tool_or_turn_complete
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
    QueueBar,
    ThinkingBlock,
    TodoPreviewBar,
    StepGroup,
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



class UIMixin:
    """Mixin for CMDAICodeTUI."""

    def _format_hero_version_markup(self, ver: str) -> str:
        from ..modals.update_settings import get_update_config

        try:
            ucfg = get_update_config(getattr(self, "settings", None))
            ch = str(ucfg.get("channel", "stable") or "stable").lower()
        except Exception:
            ch = "stable"
        parts = []
        if ver:
            parts.append(f"[#6e7681]{ver}[/]")
        if ch == "demo":
            parts.append("[#6e7681]demo[/]")
        badge = str(getattr(self, "_pending_update_badge", "") or "").strip()
        if badge:
            parts.append(f"[b #f0883e]{badge}[/]")
        return " [dim]·[/] ".join(parts)

    def _refresh_hero_version(self) -> None:
        try:
            from ...core.releases import get_display_version
            ver = get_display_version()
            if ver and not ver.lower().startswith("v"):
                ver = f"v{ver}"
            self._refresh_hero_logo()
            try:
                self.query_one("#hero-version", Static).update(self._format_hero_version_markup(ver))
            except Exception:
                pass
        except Exception:
            pass


    @work(thread=True)
    def _refresh_hero_version_live(self) -> None:
        try:
            from ...core.releases import get_releases
            rels, src = get_releases(refresh=True)
            if rels:
                self.call_from_thread(self._refresh_hero_version)
        except Exception:
            pass


    def _refresh_capabilities(self) -> None:
        """Work out, on its own, whether this model reasons and how hard.

        The answer comes from the model file, the provider's own metadata or
        what it has been observed emitting - never from the name alone, which
        is why `forget_uncached_capabilities` runs first and throws the name
        guesses away between models.
        """
        try:
            forget_uncached_capabilities()
            cap_mod, cap_prov = self.current_model_id, self.current_provider
            if cap_prov == "orchestrator":
                preset = self.settings.get_orchestrator_preset(cap_mod)
                if preset:
                    cap_mod = str(preset.get("planner_model") or cap_mod)
                    cap_prov = str(preset.get("planner_provider") or cap_prov)
            cap = get_model_capability(cap_mod, cap_prov)
            # Kept so Ctrl+T never touches the network: it used to call
            # get_model_capability from the key handler, and a cold cache meant
            # a 3s freeze on every press.
            self._cap = cap
            order = cycle_order(cap.levels) if (cap and cap.thinking) else []
            if not order:
                # No levels: the stored level is left alone. Overwriting it here
                # meant switching to a model without reasoning silently erased
                # the choice for every other model.
                return

            stored = normalize_level(
                self.settings.config.get("generation", {}).get("reasoning_level")
            )
            current = normalize_level(self.thinking_level)

            if stored and stored in order:
                self.thinking_level = stored
            elif current and current in order:
                self.thinking_level = current
            else:
                # Neither the stored nor the current level is on the ladder this
                # source produced. Show what will actually be sent, but do NOT
                # overwrite the stored choice.
                #
                # This is the second half of the bug where `max` turned into
                # `medium` while the app was being used: a source briefly
                # reported three rungs, the fallback was written to config, and
                # the user's level was gone for good. A ladder can be wrong for
                # one refresh; a silently rewritten preference is permanent.
                self.thinking_level = cap.default_level or order[0]
                return

            self.settings.config.setdefault("generation", {})["reasoning_level"] = self.thinking_level
        except Exception:
            self._cap = None


    def _tick_meta_spinner(self) -> None:
        bg_active = False
        bg_count = 0
        has_notifs = False
        try:
            from ...agent.tasks import BackgroundTaskManager
            mgr = BackgroundTaskManager.get_instance()
            curr_sid = str(getattr(self, "current_session_id", "") or "")
            bg_active = mgr.has_active_background(session_id=curr_sid)
            has_notifs = mgr.has_finished_notifications(session_id=curr_sid)
            try:
                task_cnt = sum(
                    1 for t in mgr.list_tasks()
                    if str(t.get("status") or "").lower() == "running"
                    and (
                        not curr_sid
                        or not str(t.get("session_id") or "").strip()
                        or str(t.get("session_id") or "").strip() == curr_sid
                    )
                )
                bg_teams = set()
                standalone_subs = 0
                for s in mgr.list_subagents():
                    if str(s.get("status") or "").lower() != "running":
                        continue
                    if not bool(s.get("background", False)):
                        continue
                    s_sid = str(s.get("session_id") or "").strip()
                    if curr_sid and s_sid and s_sid != curr_sid:
                        continue
                    team_name = str(s.get("team") or s.get("team_name") or "").strip().lower()
                    if team_name:
                        bg_teams.add(team_name)
                    else:
                        standalone_subs += 1
                bg_count = task_cnt + len(bg_teams) + standalone_subs
                if bg_count == 0 and bg_active:
                    bg_count = 1
            except Exception:
                bg_count = 1 if bg_active else 0
        except Exception:
            pass

        if getattr(self, "_last_bottom_bg_count", None) != bg_count:
            self._last_bottom_bg_count = bg_count
            try:
                from ..widgets.status_bars import BottomStatusBar
                bar = self._get_cached_meta_widget("#bottom-status-bar", BottomStatusBar)
                if bar is not None:
                    bar.set_bg_count(bg_count)
            except Exception:
                pass

        prev_bg = getattr(self, "_last_bg_active", False)
        self._last_bg_active = bg_active

        if bg_active or prev_bg != bg_active or has_notifs:
            try:
                subagents_cache = None
                for b in self.query(ToolBlock):
                    if getattr(b, "tool_running", False):
                        b_sid = str(getattr(b, "subagent_id", "") or "")
                        b_r = str(getattr(b, "subagent_role", "") or "")
                        if b_sid or b_r:
                            s_info = mgr.get_subagent(b_sid) if b_sid else None
                            if not b_sid and not s_info and b_r:
                                if subagents_cache is None:
                                    subagents_cache = mgr.list_subagents()
                                s_info = next((s for s in subagents_cache if s.get("role", "").lower() == b_r.lower()), None)
                            if s_info and str(s_info.get("status", "")).lower() in ("finished", "completed", "failed"):
                                res_sum = str(s_info.get("result", "") or s_info.get("summary", "") or "")
                                b.finish_subagent({
                                    "subagent_id": b_sid or s_info.get("subagent_id", ""),
                                    "role": b_r or s_info.get("role", "Subagent"),
                                    "status": "completed" if str(s_info.get("status")).lower() != "failed" else "failed",
                                    "goal": s_info.get("task", ""),
                                    "summary": res_sum,
                                    "elapsed": float(s_info.get("elapsed", 0.0) or 0.0),
                                })
                                b.update_header()
            except Exception:
                pass
        elif getattr(self, "is_generating", False):
            card = getattr(self, "_current_assistant_card", None)
            blocks = getattr(card, "tool_blocks", None) if card is not None else None
            if blocks:
                try:
                    subagents_cache = None
                    for b in blocks:
                        if getattr(b, "tool_running", False):
                            b_sid = str(getattr(b, "subagent_id", "") or "")
                            b_r = str(getattr(b, "subagent_role", "") or "")
                            if b_sid or b_r:
                                s_info = mgr.get_subagent(b_sid) if b_sid else None
                                if not b_sid and not s_info and b_r:
                                    if subagents_cache is None:
                                        subagents_cache = mgr.list_subagents()
                                    s_info = next((s for s in subagents_cache if s.get("role", "").lower() == b_r.lower()), None)
                                if s_info and str(s_info.get("status", "")).lower() in ("finished", "completed", "failed"):
                                    res_sum = str(s_info.get("result", "") or s_info.get("summary", "") or "")
                                    b.finish_subagent({
                                        "subagent_id": b_sid or s_info.get("subagent_id", ""),
                                        "role": b_r or s_info.get("role", "Subagent"),
                                        "status": "completed" if str(s_info.get("status")).lower() != "failed" else "failed",
                                        "goal": s_info.get("task", ""),
                                        "summary": res_sum,
                                        "elapsed": float(s_info.get("elapsed", 0.0) or 0.0),
                                    })
                                    b.update_header()
                except Exception:
                    pass

        running_sids = set(str(s) for s in (getattr(self, "_active_generation_sessions", set()) or set()) if s)
        if self.is_generating or bg_active:
            curr_sid = str(getattr(self, "current_session_id", "") or "")
            if curr_sid:
                running_sids.add(curr_sid)

        if self.is_generating or bg_active or running_sids:
            bus = getattr(self, "_ui_bus", None)
            if bus is not None and bus.is_under_pressure():
                return
            markers = getattr(self, "META_MARKERS", ["⌬", "✻"])
            self._meta_spinner_idx = (self._meta_spinner_idx + 1) % max(1, len(markers))
            self._update_meta_bars()
            if prev_bg != bg_active and self._current_assistant_card is not None:
                try:
                    self._current_assistant_card.update_header()
                except Exception:
                    pass
            try:
                tabs_bar = self._get_cached_meta_widget("#session-tabs-bar", SessionTabsBar)
                if tabs_bar is not None and not tabs_bar.has_class("hidden"):
                    frame = markers[self._meta_spinner_idx % len(markers)]
                    tabs_state = (frozenset(running_sids), frame)
                    if getattr(self, "_last_tabs_running_state", None) != tabs_state:
                        self._last_tabs_running_state = tabs_state
                        tabs_bar.update_running_states(running_sids, frame=frame)
            except Exception:
                pass
        else:
            if self._meta_spinner_idx != 0 or prev_bg != bg_active:
                self._meta_spinner_idx = 0
                self._update_meta_bars()
                if self._current_assistant_card is not None:
                    try:
                        self._current_assistant_card.update_header()
                    except Exception:
                        pass
            idle_state = (frozenset(), "⌬")
            if getattr(self, "_last_tabs_running_state", None) != idle_state:
                try:
                    tabs_bar = self._get_cached_meta_widget("#session-tabs-bar", SessionTabsBar)
                    if tabs_bar is not None and not tabs_bar.has_class("hidden"):
                        self._last_tabs_running_state = idle_state
                        tabs_bar.update_running_states(set(), frame="⌬")
                except Exception:
                    pass
            if self.in_chat_mode and has_notifs:
                if getattr(self, "_post_turn_approval_active", False):
                    # Do not auto-dismiss approval bar or start generation while user has pending file approval!
                    return
                try:
                    if any(isinstance(s, AskModal) for s in (getattr(self, "screen_stack", []) or [])):
                        return
                except Exception:
                    pass
                self.start_generation("", resume_existing=True)


    def _display_model_name(self, model_id: str, provider_id: str = "") -> str:
        """Resolve user-facing model label (orchestrator presets -> their name)."""
        mid = str(model_id or "").strip()
        pid = str(provider_id or "").strip()
        if pid.lower() == "orchestrator" or mid.startswith("orch_"):
            try:
                from ...core.model_labels import display_model_label
                return display_model_label(mid, pid, self.settings)
            except Exception:
                pass
        return mid

    def _get_meta_left_text(self) -> str:
        """The model name, compacted to fit cleanly on the bottom bar."""
        def _cap(s: str, limit: int) -> str:
            t = " ".join(str(s or "").split())
            return t if len(t) <= limit else t[: max(1, limit - 1)].rstrip() + "…"

        if self.current_provider == "orchestrator":
            disp = _cap(self._display_model_name(self.current_model_id, self.current_provider), 22)
        else:
            disp = _cap(clean_model_name(self.current_model_id), 22)
        if self.is_generating:
            icon = self.META_MARKERS[self._meta_spinner_idx % len(self.META_MARKERS)]
            colors = getattr(self, "META_SPIN_COLORS", ["#58a6ff"])
            color = colors[self._meta_spinner_idx % len(colors)]
            return f"[b {color}]{icon}  [/][bold white]{disp}[/]"
        return f"[b #58a6ff]⌬  [/][bold white]{disp}[/]"


    def _get_meta_mode_text(self) -> str:
        color = "#7ee787" if self.agent_mode == "auto" else ("#58a6ff" if self.agent_mode == "plan" else "#d29922")
        return f"[b {color}]{self.agent_mode}[/]"


    def _get_meta_thinking_text(self) -> str:
        cap = getattr(self, "_cap", None)
        if cap is None or not cap.thinking:
            return ""

        level = normalize_level(self.thinking_level) or cap.default_level
        if level not in cycle_order(cap.levels):
            level = cap.default_level or "medium"
        return f"[b #58a6ff]{level}[/]"


    def _get_cached_meta_widget(self, selector: str, cls=Static):
        cache = getattr(self, "_meta_widget_cache", None)
        if cache is None:
            cache = {}
            self._meta_widget_cache = cache
        w = cache.get(selector)
        if w is not None and getattr(w, "is_mounted", False):
            return w
        try:
            w = self.query_one(selector, cls)
            cache[selector] = w
            return w
        except Exception:
            cache.pop(selector, None)
            return None

    def _update_static_if_changed(self, key: str, widget: Optional[Static], text: str, display: Optional[str] = None) -> None:
        if widget is None:
            return
        vals = getattr(self, "_meta_last_vals", None)
        if vals is None:
            vals = {}
            self._meta_last_vals = vals
        if display is not None and widget.styles.display != display:
            widget.styles.display = display
        if vals.get(key) != text:
            vals[key] = text
            widget.update(text)

    def _update_meta_bars(self) -> None:
        left_markup = self._get_meta_left_text()
        mode_markup = self._get_meta_mode_text()
        thinking_markup = self._get_meta_thinking_text()

        try:
            self._update_static_if_changed("input_left", self._get_cached_meta_widget("#input-meta-left"), left_markup)
            self._update_static_if_changed("input_mode", self._get_cached_meta_widget("#input-meta-mode"), mode_markup)
            think_w = self._get_cached_meta_widget("#input-meta-thinking")
            think_sep = self._get_cached_meta_widget("#input-meta-thinking-sep")
            if thinking_markup:
                if think_sep is not None and think_sep.styles.display != "block":
                    think_sep.styles.display = "block"
                self._update_static_if_changed("input_think", think_w, thinking_markup, display="block")
            else:
                if think_sep is not None and think_sep.styles.display != "none":
                    think_sep.styles.display = "none"
                self._update_static_if_changed("input_think", think_w, "", display="none")
            cancel_w = self._get_cached_meta_widget("#input-meta-right")
            cancel_sep = self._get_cached_meta_widget("#input-meta-right-sep")
            if self.is_generating:
                if cancel_sep is not None and cancel_sep.styles.display != "block":
                    cancel_sep.styles.display = "block"
                armed = time.monotonic() < float(getattr(self, "_esc_cancel_armed_until", 0.0) or 0.0)
                cancel_markup = "[bold #d29922]esc: cancel[/]" if armed else "[dim]esc: cancel[/dim]"
                self._update_static_if_changed("input_cancel", cancel_w, cancel_markup, display="block")
            else:
                self._esc_cancel_armed_until = 0.0
                if cancel_sep is not None and cancel_sep.styles.display != "none":
                    cancel_sep.styles.display = "none"
                self._update_static_if_changed("input_cancel", cancel_w, "", display="none")
        except Exception:
            pass
        self._update_bottom_token_bar()
        try:
            side = self.query_one("#side-chat-pane")
            if side.display:
                side.refresh_meta()
        except Exception:
            pass

        if not getattr(self, "in_chat_mode", False):
            try:
                rel_work = os.path.basename(self.workdir) or self.workdir
                self._update_static_if_changed("hero_left", self._get_cached_meta_widget("#hero-meta-left"), left_markup)
                self._update_static_if_changed("hero_mode", self._get_cached_meta_widget("#hero-meta-mode"), mode_markup)
                hero_think = self._get_cached_meta_widget("#hero-meta-thinking")
                hero_sep = self._get_cached_meta_widget("#hero-meta-thinking-sep")
                if thinking_markup:
                    if hero_sep is not None and hero_sep.styles.display != "block":
                        hero_sep.styles.display = "block"
                    self._update_static_if_changed("hero_think", hero_think, thinking_markup, display="block")
                else:
                    if hero_sep is not None and hero_sep.styles.display != "none":
                        hero_sep.styles.display = "none"
                    self._update_static_if_changed("hero_think", hero_think, "", display="none")
                self._update_static_if_changed("hero_right", self._get_cached_meta_widget("#hero-meta-right"), f"[dim]{rel_work}[/dim]")
            except Exception:
                pass
        try:
            if hasattr(self, "_refresh_queue_bar"):
                self._refresh_queue_bar()
        except Exception:
            pass


    def update_meta_bars(self) -> None:
        self._refresh_capabilities()
        self._update_meta_bars()

    def _restore_live_view(self) -> None:
        """Catch the visible chat up with the running agent in one frame.

        Work continues while a modal covers the chat; this only refreshes the
        card and scrolls. No replay, no typewriter, no visible catch-up.
        """
        try:
            self._update_meta_bars()
        except Exception:
            pass
        card = getattr(self, "_current_assistant_card", None)
        if card is not None:
            try:
                card.refresh(layout=True)
            except Exception:
                pass
        try:
            self._scroll_chat_to_end_if_enabled(force=True)
        except Exception:
            pass
        try:
            from textual.widgets._toast import ToastRack
            rack = self.screen.get_child_by_type(ToastRack)
            rack.styles.dock = "top"
            rack.styles.align_horizontal = "right"
            rack.styles.align_vertical = "top"
            rack.styles.width = "1fr"
            rack.styles.margin = (0, 0, 0, 0)
        except Exception:
            pass


    def cycle_mode(self) -> None:
        modes = ["auto", "plan", "code"]
        curr_idx = modes.index(self.agent_mode) if self.agent_mode in modes else 0
        self.agent_mode = modes[(curr_idx + 1) % len(modes)]
        self.settings.config.setdefault("agent", {})["mode"] = self.agent_mode
        self.settings.save_config()
        self.agent_ctx.mode = self.agent_mode
        self._update_meta_bars()
        self.notify(f"Switched to {self.agent_mode.upper()} mode", title="Agent Mode", timeout=2.0)


    def action_cycle_mode(self) -> None:
        self.cycle_mode()


    def action_handle_tab_key(self) -> None:
        if getattr(self, "_hint_matches", None):
            self._hint_complete()
            return
        try:
            inp_id = "#hero-prompt-input" if not self.in_chat_mode else "#prompt-input"
            inp = self.query_one(inp_id, AutoExpandingInput)
            if not inp.text.strip():
                self.cycle_mode()
        except Exception:
            self.cycle_mode()


    def _get_editor_main_path(self) -> str:
        cmdai_pkg = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        pkg_editor = os.path.join(cmdai_pkg, "editor", "main.py")
        if os.path.isfile(pkg_editor):
            return os.path.abspath(pkg_editor)
        repo_root = os.path.dirname(os.path.dirname(cmdai_pkg))
        root_editor = os.path.join(repo_root, "src", "cmdai", "editor", "main.py")
        if os.path.isfile(root_editor):
            return os.path.abspath(root_editor)
        return os.path.abspath(pkg_editor)


    def _open_diff_window(self, arg: str = "") -> None:
        try:
            from ...core.project_scope import is_unsafe_global_dir, resolve_diff_target_file
            recent_files = list(getattr(self, "_last_modified_files", None) or [])
            if not recent_files and getattr(self, "_pending_approval_details", None):
                pend_files = self._pending_approval_details.get("files", [])
                if pend_files:
                    recent_files = list(pend_files)
            target_file = resolve_diff_target_file(self.workdir, arg=arg, recent_files=recent_files)
            if not target_file:
                if is_unsafe_global_dir(self.workdir):
                    self.notify(
                        "Please specify a file: /diff <file>",
                        severity="warning",
                        timeout=4.0,
                    )
                else:
                    self.notify(
                        "No modified file for diff preview. Use: /diff <file>",
                        severity="information",
                        timeout=3.5,
                    )
                return

            editor_py = self._get_editor_main_path()
            self._spawn_terminal_window(
                editor_py,
                f"CMDAI CODE Editor Diff - {os.path.basename(target_file)}",
                "--diff",
                target_file,
            )
            self.notify(f"Opened diff in editor: {os.path.basename(target_file)}", timeout=2.5)
        except Exception as e:
            self.notify(f"Failed to launch editor diff: {e}", severity="error")


    @on(ApprovalBar.ActionSelected)
    def on_approval_action_selected(self, msg: ApprovalBar.ActionSelected) -> None:
        try:
            bar = self.query_one("#approval-bar", ApprovalBar)
        except Exception:
            bar = None

        if msg.action == "allow":
            if bar:
                bar.hide_request()
            if getattr(self, "_pending_approval_evt", None):
                self._pending_approval_res[0] = "Yes, proceed"
                self._pending_approval_evt.set()
            elif getattr(self, "_post_turn_approval_active", False):
                self._post_turn_approval_active = False
                self._last_modified_files.clear()
                # Code mode: the checkpoint lands only after the user accepts.
                # Build it off the UI thread so accepting cannot freeze the app.
                self._create_turn_checkpoint_async()
                self.notify("Changes approved.", timeout=2.5)
                if hasattr(self, "_drain_prompt_queue"):
                    self._drain_prompt_queue()
        elif msg.action == "reject":
            if bar:
                bar.hide_request()
            if getattr(self, "_pending_approval_evt", None):
                self._pending_approval_res[0] = "No, skip"
                self._pending_approval_evt.set()
            elif getattr(self, "_post_turn_approval_active", False):
                self._post_turn_approval_active = False
                files_hint = msg.details.get("files", []) if msg.details else []
                self._revert_files(files_hint)
                self.notify("Changes rejected and reverted.", severity="warning", timeout=2.5)
                if hasattr(self, "_drain_prompt_queue"):
                    self._drain_prompt_queue()
        elif msg.action == "diff":
            self._open_diff_window()


    _TIMELINE_NUDGE_PREFIXES = (
        "Kontynuuj na podstawie",
        "Nie zatrzymuj się na samej",
        "Wywołaj teraz subagenta",
        "oraz przedstawić zwięzłe",
        "Poprzednie wywołanie narzędzia zakończyło się błędem",
        "Narzędzia zostały już wykonane.",
        "Zakończyłeś fazę myślenia",
        "[image question]",
        "[vision:",
        "[SYSTEM",
        "[System",
    )

    def _get_timeline_user_cards(self, scroll: VerticalScroll) -> List[UserMessageCard]:
        return [
            c for c in scroll.children
            if isinstance(c, UserMessageCard)
            and not getattr(c, "_pruning", False)
            and not any(str(getattr(c, "prompt", "") or "").startswith(p) for p in self._TIMELINE_NUDGE_PREFIXES)
        ]

    def _update_timeline_active_on_scroll(self, scroll: VerticalScroll) -> None:
        try:
            cur_y = float(getattr(scroll, "scroll_y", 0) or 0)
            # If user explicitly clicked a dot, hold that active selection until scroll settles and user scrolls away
            nav_idx = getattr(self, "_timeline_nav_target_idx", None)
            if nav_idx is not None:
                elapsed = time.time() - float(getattr(self, "_timeline_nav_time", 0.0) or 0.0)
                if getattr(scroll, "is_scrolling", False) or elapsed < 0.6:
                    return
                settled_y = getattr(self, "_timeline_nav_settled_y", None)
                if settled_y is None:
                    self._timeline_nav_settled_y = cur_y
                    return
                if abs(cur_y - float(settled_y)) <= 1.5:
                    return
                self._timeline_nav_target_idx = None
                self._timeline_nav_settled_y = None

            rail = self.query_one("#chat-timeline-rail", TimelineRail)
            if not rail or "hidden" in rail.classes or not rail._turns:
                return

            user_cards = self._get_timeline_user_cards(scroll)
            if not user_cards:
                return

            total = len(user_cards)
            max_y = float(getattr(scroll, "max_scroll_y", 0) or 0)

            if cur_y <= 1:
                active_idx = 0
            elif max_y > 5 and cur_y >= max_y - 1:
                active_idx = total - 1
            else:
                active_idx = 0
                best_dist = float("inf")
                for idx, c in enumerate(user_cards):
                    vreg = getattr(c, "virtual_region", None)
                    card_y = getattr(vreg, "y", None)
                    if card_y is None:
                        card_y = getattr(getattr(c, "region", None), "y", None)
                    if card_y is not None:
                        dist = abs(float(card_y) - cur_y)
                        if dist < best_dist:
                            best_dist = dist
                            active_idx = idx

            if getattr(self, "_active_view_turn_idx", None) != active_idx:
                self._active_view_turn_idx = active_idx
                rail.set_active_turn_idx(active_idx)
        except Exception:
            pass


    @on(TimelineRail.TurnSelected)
    def on_timeline_turn_selected(self, msg: TimelineRail.TurnSelected) -> None:
        try:
            chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
            target = None
            user_cards = self._get_timeline_user_cards(chat_scroll)
            if 0 <= msg.turn_idx < len(user_cards):
                target = user_cards[msg.turn_idx]
            else:
                for child in user_cards:
                    if int(getattr(child, "turn_id", -1)) == int(msg.turn_id):
                        target = child
                        break
            if target is not None:
                self._active_view_turn_idx = msg.turn_idx
                self._active_view_turn_id = getattr(target, "turn_id", msg.turn_id)
                self._timeline_nav_target_idx = msg.turn_idx
                self._timeline_nav_time = time.time()
                self._timeline_nav_settled_y = None
                try:
                    rail = self.query_one("#chat-timeline-rail", TimelineRail)
                    rail.set_active_turn_idx(msg.turn_idx)
                except Exception:
                    pass
                chat_scroll.scroll_to_widget(target, top=True, animate=True)
        except Exception:
            pass


    @on(TimelineRail.ScrollRequested)
    def on_timeline_scroll_requested(self, msg: TimelineRail.ScrollRequested) -> None:
        try:
            chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
            if msg.direction == "up":
                chat_scroll.scroll_home(animate=True)
                if hasattr(self, "_active_view_turn_idx"):
                    self._active_view_turn_idx = 0
                    try:
                        self.query_one("#chat-timeline-rail", TimelineRail).set_active_turn_idx(0)
                    except Exception:
                        pass
            else:
                chat_scroll.scroll_end(animate=True)
                try:
                    rail = self.query_one("#chat-timeline-rail", TimelineRail)
                    if rail._turns:
                        last_idx = len(rail._turns) - 1
                        self._active_view_turn_idx = last_idx
                        rail.set_active_turn_idx(last_idx)
                except Exception:
                    pass
        except Exception:
            pass


    def _refresh_timeline_rail(self) -> None:
        try:
            rail = self.query_one("#chat-timeline-rail", TimelineRail)
            chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
        except Exception:
            return

        turns = []
        from ..widgets.helpers import extract_text_content, is_internal_nudge_text
        if hasattr(self, "_transcript") and self._transcript:
            for item in self._transcript:
                if isinstance(item, dict) and item.get("kind") == "user":
                    raw_text = item.get("text", "")
                    if item.get("internal") or is_internal_nudge_text(raw_text):
                        continue
                    prompt = extract_text_content(raw_text)
                    tid = int(item.get("turn_id", 0) or 0)
                    t_str = str(item.get("time") or "")
                    if not t_str and item.get("timestamp"):
                        try:
                            t_str = time.strftime("%H:%M", time.localtime(float(item["timestamp"])))
                        except Exception:
                            t_str = ""
                    turns.append({"turn_id": tid, "text": prompt, "time": t_str})

        if not turns:
            for child in chat_scroll.children:
                if isinstance(child, UserMessageCard) and not getattr(child, "_pruning", False):
                    prompt = str(getattr(child, "prompt", "") or "")
                    if is_internal_nudge_text(prompt):
                        continue
                    tid = int(getattr(child, "turn_id", 0) or 0)
                    t_str = str(getattr(child, "time_str", "") or "")
                    turns.append({"turn_id": tid, "text": prompt, "time": t_str})

        cur_idx = getattr(self, "_active_view_turn_idx", None)
        if cur_idx is None and turns:
            cur_idx = len(turns) - 1
        rail.update_turns(turns, active_turn_idx=cur_idx)


    @on(SessionTabsBar.TabSelected)
    def on_session_tab_selected(self, msg: SessionTabsBar.TabSelected) -> None:
        sid = str(msg.session_id or "").strip()
        if sid and sid != self.current_session_id:
            self._on_session_selected(sid)


    @on(SessionTabsBar.TabClosed)
    def on_session_tab_closed(self, msg: SessionTabsBar.TabClosed) -> None:
        sid = str(msg.session_id or "").strip()
        if sid in getattr(self, "_open_session_ids", []):
            self._open_session_ids.remove(sid)
        if sid == self.current_session_id:
            if getattr(self, "_open_session_ids", []):
                self._on_session_selected(self._open_session_ids[-1])
            else:
                self._cmd_new()
        else:
            self._refresh_session_tabs()


    @on(SessionTabsBar.NewTabRequested)
    def on_session_new_tab_requested(self, msg: SessionTabsBar.NewTabRequested) -> None:
        self._cmd_new()


    def _refresh_session_tabs(self) -> None:
        try:
            tabs_bar = self.query_one("#session-tabs-bar", SessionTabsBar)
        except Exception:
            return

        cur_sid = str(self.current_session_id or "").strip()
        if not hasattr(self, "_open_session_ids"):
            self._open_session_ids = [cur_sid] if cur_sid else []

        if cur_sid and cur_sid not in self._open_session_ids:
            self._open_session_ids.append(cur_sid)

        # Clean dead sessions that are no longer valid using cached titles/index
        active_sids = getattr(self, "_active_generation_sessions", set())
        title_cache = getattr(self, "_tab_title_cache", None)
        if title_cache is None:
            title_cache = {}
            self._tab_title_cache = title_cache
        if cur_sid:
            title_cache[cur_sid] = self.session_title or "New session"

        valid_open = []
        for sid in self._open_session_ids:
            if sid == cur_sid or sid in active_sids or sid in title_cache:
                valid_open.append(sid)
            else:
                s_data = self.session_manager.load_session(sid)
                if s_data is not None:
                    title_cache[sid] = s_data.get("title") or "New session"
                    valid_open.append(sid)
        self._open_session_ids = valid_open or ([cur_sid] if cur_sid else [])

        if len(self._open_session_ids) <= 1:
            tabs_bar.add_class("hidden")
            tabs_bar.display = False
            return

        tabs_bar.remove_class("hidden")
        tabs_bar.display = True

        tabs_data = []
        for sid in list(self._open_session_ids):
            if sid == cur_sid:
                t = self.session_title or "New session"
            else:
                t = title_cache.get(sid) or "New session"
            is_running = (sid in active_sids) or (sid == cur_sid and bool(getattr(self, "is_generating", False)))
            tabs_data.append({"session_id": sid, "title": t, "is_running": is_running})

        tabs_bar.update_tabs(tabs_data, active_id=cur_sid)


    def on_key(self, event: events.Key) -> None:
        key_name = (event.key or "").lower()
        if key_name in ("left", "right"):
            hovered_tool = None
            try:
                for tb in self.query(ToolBlock):
                    if getattr(tb, "is_expanded", False) and getattr(tb, "_is_mouse_hovered", False):
                        hovered_tool = tb
                        break
            except Exception:
                hovered_tool = None
            if hovered_tool is not None:
                delta = 6 if key_name == "right" else -6
                hovered_tool.shift_horizontal(delta)
                event.prevent_default()
                event.stop()
                return


    def _capability(self) -> Optional[ModelCapability]:
        """The detected capability for the current model.

        Prefers the one `_refresh_capabilities` already worked out, so the send
        path does not repeat a call that can take three seconds on a cold cache.
        Falls back to detecting, because a model changed without a refresh must
        still be handled correctly rather than against a stale answer.
        """
        cap = getattr(self, "_cap", None)
        if cap is not None and cap.model_id == self.current_model_id:
            return cap
        if getattr(self, "current_provider", "") == "orchestrator" or str(
            getattr(self, "current_model_id", "")
        ).startswith("orch_"):
            # Follow the phase (planner in plan, coder in exec) instead of
            # always reading the planner's capability.
            try:
                mod, prov = self._active_cap_model()
                if mod and prov:
                    return get_model_capability(mod, prov)
            except Exception:
                pass
        return get_model_capability(self.current_model_id, self.current_provider)


    def cycle_thinking(self) -> None:
        """Ctrl+T: low -> medium -> high -> extra -> max -> low.

        Whether the model reasons at all is detected, not chosen, so there is
        no `off` to cycle into and a model without reasoning does nothing at
        all here. No toast either: the input bar shows the level itself, so a
        toast on every press would be twenty interruptions over a session.
        """
        cap = self._capability()
        levels = cycle_order(cap.levels) if (cap and cap.thinking) else []
        if not levels:
            return  # this model does not reason; there is nothing to choose

        current = normalize_level(self.thinking_level)
        idx = levels.index(current) if current in levels else -1
        self.thinking_level = levels[(idx + 1) % len(levels)]
        self._thinking_invoked = True
        self.settings.config.setdefault("generation", {})["reasoning_level"] = self.thinking_level
        self.settings.save_config()
        self._update_meta_bars()


    def notify(
        self,
        message: Any = "",
        *,
        title: Optional[Any] = None,
        severity: str = "information",
        timeout: Optional[float] = None,
        markup: bool = True,
    ) -> None:
        """Application-wide toast notification styled like OpenCode:
        Line 1: Bold category/command title (cyan / amber / red)
        Line 2: Explanatory subtext
        """
        clean_msg = str(message or "")
        clean_title = str(title or "").strip()

        if not clean_title:
            lower_msg = clean_msg.lower()
            if "directory changed" in lower_msg or "current directory" in lower_msg or "directory not found" in lower_msg or "not a directory" in lower_msg:
                clean_title = "Working Directory"
                if "directory changed:" in lower_msg:
                    clean_msg = f"Changed to: {clean_msg.split(':', 1)[1].strip()}"
                elif "current directory:" in lower_msg:
                    clean_msg = clean_msg.split(":", 1)[1].strip()
            elif "mode set to" in lower_msg or "valid modes" in lower_msg or "switched to" in lower_msg:
                clean_title = "Agent Mode"
            elif "thinking set to" in lower_msg or "thinking levels" in lower_msg or "reason" in lower_msg:
                clean_title = "Thinking"
            elif "copied" in lower_msg or "clipboard" in lower_msg or "skopiowano" in lower_msg:
                clean_title = "Clipboard"
            elif "branch" in lower_msg or "committed" in lower_msg or lower_msg.startswith("git"):
                clean_title = "Git"
            elif "reverted" in lower_msg or "removed turn" in lower_msg:
                clean_title = "Revert"
            elif "context updated" in lower_msg:
                clean_title = "Context"
            elif "exported to" in lower_msg:
                clean_title = "Export"
            elif "generation" in lower_msg or "cancelled" in lower_msg:
                clean_title = "Generation"
            elif "session" in lower_msg:
                clean_title = "Session"
            elif "subagent" in lower_msg:
                clean_title = "Subagent"
            elif "update" in lower_msg:
                clean_title = "Update"
            elif severity == "error":
                clean_title = "Error"
            elif severity == "warning":
                clean_title = "Warning"
            else:
                clean_title = "Notice"

        if timeout is None:
            timeout = 3.0

        # Identical notices within two seconds are almost always a repeated
        # keypress (e.g. Ctrl+T on a model without reasoning). One is enough.
        try:
            import time as _time
            sig = (clean_title, clean_msg)
            now = _time.time()
            recent = getattr(self, "_recent_toasts", {})
            if now - float(recent.get(sig, 0.0) or 0.0) < 2.0:
                return
            recent[sig] = now
            if len(recent) > 24:
                recent = {k: v for k, v in recent.items() if now - float(v) < 10.0}
            self._recent_toasts = recent
        except Exception:
            pass

        def _toast_line_len(text: str) -> int:
            raw = str(text or "")
            if not raw:
                return 0
            if markup and "[" in raw:
                try:
                    raw = Text.from_markup(raw).plain
                except Exception:
                    raw = re.sub(r"\[[^\]]*\]", "", raw)
            return max((len(line) for line in raw.splitlines()), default=0)

        def _compute_toast_width(title_s: str, msg_s: str) -> int:
            screen_w = int(getattr(getattr(self, "size", None), "width", 120) or 120)
            min_w = 24
            max_w = max(min_w, min(56, screen_w // 2))
            longest = max(_toast_line_len(title_s), _toast_line_len(msg_s))
            return max(min_w, min(max_w, longest + 6))

        target_w = _compute_toast_width(clean_title, clean_msg)

        def _position_rack() -> None:
            try:
                from textual.widgets._toast import ToastRack
                rack = self.screen.get_child_by_type(ToastRack)
                rack_w = target_w
                try:
                    notifs = getattr(self, "_notifications", None)
                    if notifs is not None:
                        for n in list(notifs):
                            w = _compute_toast_width(
                                getattr(n, "title", "") or "",
                                getattr(n, "message", "") or "",
                            )
                            if w > rack_w:
                                rack_w = w
                except Exception:
                    pass
                # Keep the toast rack strictly in the top-right corner sized
                # to fit the visible notification text.
                rack.styles.height = "auto"
                rack.styles.dock = "right"
                rack.styles.width = rack_w
                rack.styles.align_horizontal = "right"
                rack.styles.align_vertical = "top"
                rack.styles.margin = (0, 1, 0, 0)
            except Exception:
                pass

        try:
            if getattr(self, "_thread_id", None) not in (None, threading.get_ident()):
                self.call_from_thread(_position_rack)
            else:
                _position_rack()
        except Exception:
            pass

        super().notify(
            clean_msg,
            title=clean_title,
            severity=severity,
            timeout=timeout,
            markup=markup,
        )
        try:
            self.call_after_refresh(_position_rack)
        except Exception:
            pass

    def _flush_deferred_toasts(self) -> None:
        """Show toasts that were deferred while a modal screen was open."""
        deferred = getattr(self, "_deferred_toasts", None)
        if not deferred:
            return
        try:
            from textual.screen import ModalScreen

            if any(isinstance(s, ModalScreen) for s in getattr(self, "screen_stack", [])):
                return
        except Exception:
            pass
        pending = list(deferred)
        deferred.clear()
        for item in pending:
            try:
                App.notify(
                    self,
                    item.get("message", ""),
                    title=item.get("title", ""),
                    severity=item.get("severity", "information"),
                    timeout=item.get("timeout", 3.0),
                    markup=item.get("markup", True),
                )
            except Exception:
                pass


    def action_cycle_thinking(self) -> None:
        # Textual resolves a binding to `action_<name>`. Without this the key
        # was bound to a method it could not find and did nothing at all.
        self.cycle_thinking()


    @on(events.Click, "#input-meta-left")
    @on(events.Click, "#hero-meta-left")
    def on_model_clicked(self, event: events.Click) -> None:
        self._cmd_models("")


    @on(events.Click, "#input-meta-mode")
    @on(events.Click, "#hero-meta-mode")
    def on_mode_clicked(self, event: events.Click) -> None:
        from ..modals.mode import ModeSelectModal
        self.push_screen(ModeSelectModal(self.agent_mode), self._on_mode_selected)


    def _on_mode_selected(self, mode_val: Optional[str]) -> None:
        if mode_val:
            self._cmd_mode(mode_val)


    @on(events.Click, "#input-meta-thinking")
    @on(events.Click, "#hero-meta-thinking")
    def on_thinking_clicked(self, event: events.Click) -> None:
        """Clickable because `/models` is: a list you can read, not a key you
        have to know about. Ctrl+T still cycles, and is bound with priority so
        it works while the input has focus."""
        self._cmd_thinking("")


    def _chat_target_y(self, cs) -> float:
        try:
            t = getattr(cs, "scroll_target_y", None)
            if t is not None:
                return float(t)
        except Exception:
            pass
        try:
            return float(cs.scroll_y)
        except Exception:
            return 0.0


    def _chat_is_at_bottom(self, cs, target_y: Optional[float] = None) -> bool:
        try:
            y = float(target_y) if target_y is not None else self._chat_target_y(cs)
            return bool(y >= (float(cs.max_scroll_y) - 2)) or bool(
                getattr(cs, "is_vertical_scroll_end", False)
            )
        except Exception:
            return False


    def _mark_scrolled_up(self) -> None:
        self.auto_scroll_enabled = False
        self._last_user_scroll_time = time.time()


    def _refresh_follow_hint(self, cs) -> None:
        """Show the jump control iff the newest messages are out of view.

        One place deciding this, called after every manual scroll however it
        was made - wheel, keys, or clicks. The logic used to live scattered
        across the scroll handlers, and the wheel-up path simply forgot it, so
        the control never appeared for the most common way of scrolling.
        """
        try:
            self._set_follow_hint(not self._chat_is_at_bottom(cs))
        except Exception:
            pass


    def _scroll_chat_end_immediate(self) -> None:
        try:
            if not getattr(self, "auto_scroll_enabled", False):
                return
            cs = self.query_one("#chat-scroll", VerticalScroll)
            try:
                cs.scroll_end(animate=False, immediate=True)
            except TypeError:
                cs.scroll_end(animate=False)
        except Exception:
            pass

    def _follow_chat_end(self, cs=None) -> None:
        """Go to the end of the chat and keep following it.

        The known end can be out of date: text added since the last layout is
        not measured yet, and hiding the jump bar changes the height too. So
        the position is checked again once the new layout is in place.
        """
        try:
            cs = cs if cs is not None else self.query_one("#chat-scroll", VerticalScroll)
        except Exception:
            return
        self.auto_scroll_enabled = True
        self._last_user_scroll_time = 0.0
        self._set_follow_hint(False)

        def _settle(left: int) -> None:
            # Scrolling up in the meantime switches following off.
            if not self.auto_scroll_enabled or getattr(cs, "is_vertical_scrollbar_grabbed", False):
                return
            cs.scroll_end(animate=False, immediate=True)
            if left > 0:
                self.call_after_refresh(_settle, left - 1)

        _settle(2)

    def _mark_scrolled_down(self, cs, target_y: Optional[float] = None) -> None:
        try:
            if self._chat_is_at_bottom(cs, target_y):
                self._follow_chat_end(cs)
            else:
                self.auto_scroll_enabled = False
                self._last_user_scroll_time = time.time()
        except Exception:
            pass


    def _set_follow_hint(self, visible: bool) -> None:
        if visible == getattr(self, "_follow_hint_visible", False):
            return
        self._follow_hint_visible = visible
        try:
            jump_bar = self.query_one("#jump-bar")
            jump_bar.styles.display = "block" if visible else "none"
            self.query_one("#jump-to-new", Static).update(
                "[b #58a6ff]more below[/] [b #58a6ff]↓[/]" if visible else ""
            )
            self.query_one("#bottom-dock").set_class(visible, "jump-visible")
            if not visible and getattr(self, "auto_scroll_enabled", False):
                self.call_after_refresh(self._scroll_chat_end_immediate)
        except Exception:
            pass


    def _scroll_chat_to_end_if_enabled(self, force: bool = False) -> None:
        try:
            cs = self.query_one("#chat-scroll", VerticalScroll)
            if force:
                self._last_auto_scroll_time = time.time()
                self._follow_chat_end(cs)
                return

            if not getattr(self, "auto_scroll_enabled", True):
                return

            if getattr(cs, "is_vertical_scrollbar_grabbed", False):
                self.auto_scroll_enabled = False
                return

            # User is reading above: never yank the view while they scroll.
            # Down-to-bottom clears this lockout via _mark_scrolled_down.
            if time.time() - getattr(self, "_last_user_scroll_time", 0.0) < 2.0:
                self._set_follow_hint(True)
                return

            # Throttle: token streams call this very often; coalesce to once per layout pass.
            now = time.time()
            if now - getattr(self, "_last_auto_scroll_time", 0.0) < 0.08:
                return
            self._last_auto_scroll_time = now
            self._set_follow_hint(False)

            def _do_scroll_end() -> None:
                self._scroll_after_refresh_pending = False
                if not getattr(self, "auto_scroll_enabled", True):
                    return
                if getattr(cs, "is_vertical_scrollbar_grabbed", False):
                    return
                if time.time() - getattr(self, "_last_user_scroll_time", 0.0) < 2.0:
                    return
                try:
                    cs.scroll_end(animate=False, immediate=True)
                except TypeError:
                    cs.scroll_end(animate=False)

            if not getattr(self, "_scroll_after_refresh_pending", False):
                self._scroll_after_refresh_pending = True
                self.call_after_refresh(_do_scroll_end)
        except Exception:
            pass


    def _chat_scroll_by(self, delta: float, is_up: bool) -> None:
        try:
            cs = self.query_one("#chat-scroll", VerticalScroll)
        except Exception:
            return
        if is_up:
            self._mark_scrolled_up()
        try:
            base = self._chat_target_y(cs)
            if is_up:
                target = max(0.0, base + delta)
            else:
                try:
                    max_y = float(cs.max_scroll_y)
                    target = min(max_y, base + delta)
                except Exception:
                    max_y = None
                    target = base + delta
            if not is_up and max_y is not None and (base + delta) >= (max_y - 1.5):
                try:
                    cs.scroll_end(animate=False, immediate=True)
                except TypeError:
                    cs.scroll_end(animate=False)
            else:
                try:
                    cs.scroll_to(y=target, animate=False, immediate=True)
                except TypeError:
                    cs.scroll_relative(y=delta, animate=False)
        except Exception:
            pass
        if not is_up:
            self._mark_scrolled_down(cs)
        else:
            try:
                self._refresh_follow_hint(cs)
            except Exception:
                pass


    def _chat_scroll_action_target(self):
        """The top screen's own scroll handler, when it has one.

        The App's scroll keys are priority bindings, so they run before the
        focused widget and used to drive the hidden #chat-scroll even while a
        subagent view was open.  A screen that implements ``scroll_chat_action``
        owns those keys instead.
        """
        try:
            top = self.screen_stack[-1]
        except Exception:
            return None
        if top is self:
            return None
        fn = getattr(top, "scroll_chat_action", None)
        return fn if callable(fn) else None


    def action_scroll_chat_up(self) -> None:
        target = self._chat_scroll_action_target()
        if target is not None:
            target("up")
            return
        try:
            cs = self.query_one("#chat-scroll", VerticalScroll)
            self._mark_scrolled_up()
            try:
                cs.scroll_page_up(animate=False)
            except TypeError:
                cs.scroll_page_up()
            # Page scroll is deferred like page-down: decide after it lands.
            self.call_after_refresh(self._refresh_follow_hint, cs)
        except Exception:
            pass


    def action_scroll_chat_down(self) -> None:
        target = self._chat_scroll_action_target()
        if target is not None:
            target("down")
            return
        try:
            cs = self.query_one("#chat-scroll", VerticalScroll)
            try:
                cs.scroll_page_down(animate=False)
            except TypeError:
                cs.scroll_page_down()
            # Page scroll is deferred: decide from the requested target.
            self.call_after_refresh(self._mark_scrolled_down, cs)
            self.call_after_refresh(self._refresh_follow_hint, cs)
        except Exception:
            pass


    def action_scroll_chat_top(self) -> None:
        """Always provide a reliable route back to the first message."""
        target = self._chat_scroll_action_target()
        if target is not None:
            target("home")
            return
        self._mark_scrolled_up()
        try:
            self.query_one("#chat-scroll", VerticalScroll).scroll_home(animate=False)
        except Exception:
            pass


    def action_scroll_chat_bottom(self) -> None:
        target = self._chat_scroll_action_target()
        if target is not None:
            target("end")
            return
        try:
            self._follow_chat_end()
        except Exception:
            pass


    def action_scroll_chat_line_up(self) -> None:
        target = self._chat_scroll_action_target()
        if target is not None:
            target("line_up")
            return
        self._chat_scroll_by(-2, is_up=True)


    def action_scroll_chat_line_down(self) -> None:
        target = self._chat_scroll_action_target()
        if target is not None:
            target("line_down")
            return
        self._chat_scroll_by(2, is_up=False)


    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        # ChatScroll already handles + stops wheel events over the chat.
        # This is only a fallback for wheel events over the input dock.
        if len(self.screen_stack) > 1:
            # A subagent/modal view owns the wheel; never scroll the chat
            # hidden underneath it.
            return
        self._chat_scroll_by(-3, is_up=True)


    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        # Fallback for wheel events outside ChatScroll (e.g. over input).
        if len(self.screen_stack) > 1:
            return
        self._chat_scroll_by(3, is_up=False)

    def on_paste(self, event: events.Paste) -> None:
        """Forward pastes (including Windows Terminal 'Paste anyway' after focus blip) to active AutoExpandingInput."""
        if len(self.screen_stack) > 1:
            return
        target_inp = None
        focused = getattr(self, "focused", None)
        if isinstance(focused, AutoExpandingInput):
            target_inp = focused
        else:
            primary_id = "#prompt-input" if getattr(self, "in_chat_mode", False) else "#hero-prompt-input"
            fallback_id = "#hero-prompt-input" if primary_id == "#prompt-input" else "#prompt-input"
            for wid in (primary_id, fallback_id):
                try:
                    cand = self.query_one(wid, AutoExpandingInput)
                    if cand is not None:
                        target_inp = cand
                        break
                except Exception:
                    continue
        if target_inp is not None and hasattr(target_inp, "enqueue_paste"):
            try:
                if focused is not target_inp:
                    target_inp.focus()
            except Exception:
                pass
            target_inp.enqueue_paste(event.text or "")
            event.prevent_default()
            event.stop()


    def action_toggle_tools(self) -> None:
        try:
            blocks = list(self.query(ToolBlock))
            if not blocks:
                return
            history = getattr(self.query_one("#chat-scroll"), "history", None)
            if history is not None:
                history.thaw_all()
            hidden = any(b.has_class("-folded") for b in blocks)
            any_expanded = not hidden and any(b.is_expanded for b in blocks if not b.tool_running)
            if hidden:
                self._set_steps_folded(False)
            for b in blocks:
                if not b.tool_running:
                    b.set_expanded(not any_expanded)
        except Exception:
            pass


    def action_toggle_steps(self) -> None:
        """Ctrl+O: fold every group of tool rows in the chat, or open them all."""
        groups = [g for g in self.query(StepGroup) if g.rows]
        if groups:
            self._set_steps_folded(any(not g.folded for g in groups))


    def _set_steps_folded(self, folded: Optional[bool]) -> None:
        """Redraw every turn; None goes back to the choice from the settings."""
        self.steps_folded = folded
        # The app's own query only sees the top screen, which is the settings
        # window when the choice is made there.
        for screen in self.screen_stack:
            for chat in screen.query("#chat-scroll"):
                history = getattr(chat, "history", None)
                if history is not None:
                    history.thaw_all()
            for card in screen.query(AssistantTurnCard):
                card.sync_step_groups(reset=True)


    def action_send_to_background(self) -> None:
        try:
            top = self.screen_stack[-1]
            if top is not self and getattr(top, "is_subagent_view", False):
                top.action_send_to_background()
                return
        except Exception:
            pass
        prov = str(getattr(self, "current_provider", "") or "").lower()
        is_local = prov in ("local_gguf", "localllmapi")
        target_block = None
        try:
            card = self._current_assistant_card
            if card is not None:
                blocks = list(card.flow_container.query(ToolBlock)) or list(card.tool_blocks)
                for b in reversed(blocks):
                    if getattr(b, "tool_running", False) and not getattr(b, "is_backgrounded", False):
                        tl = (getattr(b, "tool_name", "") or "").lower()
                        is_sub = bool(getattr(b, "subagent_role", "")) or tl in ("subagent", "task")
                        if is_sub and is_local:
                            self.notify(
                                "Subagents cannot be moved to background with a local model (commands still can).",
                                title="Background Task",
                                severity="warning",
                                timeout=3.5,
                            )
                            return
                        if is_sub or tl in (
                            "command", "terminal", "shell", "bash", "cmd", "run_command", "sh", "exec"
                        ):
                            target_block = b
                            break
        except Exception:
            pass

        if self.agent_runner:
            self.agent_runner.request_background()
        if target_block is not None:
            try:
                target_block.is_backgrounded = True
                target_block.mark_backgrounded()
                sid = getattr(target_block, "subagent_id", "")
                if sid:
                    from ...agent.tasks import BackgroundTaskManager
                    BackgroundTaskManager.get_instance().mark_subagent_background(sid)
            except Exception:
                pass
        try:
            self.notify(
                "Task moved to background.\nType /bg to open task manager.",
                title="Background Task",
                severity="information",
                timeout=3.5,
            )
        except Exception:
            pass


    def action_quit_app(self) -> None:
        self._flush_live_turn_to_session()
        try:
            self.abort_requested = True
            if self._current_assistant_card:
                self._current_assistant_card.abort()
        except Exception:
            pass
        try:
            sys.stdout.write("\x1b]111\x07")
            sys.stdout.flush()
        except Exception:
            pass
        if self.http_server:
            self.http_server.stop()
        try:
            from ...core import automations_part
            if automations_part.ready():
                automations_part.load("cloud").sync_on_exit()
        except Exception:
            pass
        self.exit()


    def action_restart_app(self) -> None:
        """Saves current state and immediately restarts CMDAI CODE."""
        self._flush_live_turn_to_session()
        try:
            self.abort_requested = True
            if self._current_assistant_card:
                self._current_assistant_card.abort()
        except Exception:
            pass
        try:
            sys.stdout.write("\x1b]111\x07")
            sys.stdout.flush()
        except Exception:
            pass
        if self.http_server:
            try:
                self.http_server.stop()
            except Exception:
                pass
        import subprocess
        subprocess.Popen([sys.executable] + sys.argv)
        self.exit(0)


    def _disarm_esc_cancel(self) -> None:
        if time.monotonic() >= float(getattr(self, "_esc_cancel_armed_until", 0.0) or 0.0):
            self._esc_cancel_armed_until = 0.0
            self._update_meta_bars()

    def _perform_full_cancel(self) -> int:
        """Stop active generation, background teams/subagents, worker procs, and timers."""
        self._esc_cancel_armed_until = 0.0
        self._last_escape_time = 0.0
        self.abort_requested = True
        curr_sid = str(getattr(self, "current_session_id", "") or "")

        active_info = getattr(self, "_active_generation_data", {}).get(curr_sid)
        if isinstance(active_info, dict):
            active_info["abort_requested"] = True
        self.is_generating = False
        try:
            active_sids = getattr(self, "_active_generation_sessions", None)
            if isinstance(active_sids, set) and curr_sid:
                active_sids.discard(curr_sid)
        except Exception:
            pass

        # Terminate and kill any active subprocess worker_proc instances
        procs_list = getattr(self, "_active_subagent_worker_procs", None)
        if isinstance(procs_list, list):
            for _wp in list(procs_list):
                try:
                    if _wp.poll() is None:
                        _wp.terminate()
                        try:
                            _wp.wait(timeout=0.6)
                        except Exception:
                            _wp.kill()
                except Exception:
                    pass
            procs_list.clear()

        num_cancelled = 0
        try:
            from ...agent.subagents.team_board import TeamBoardRegistry
            from ...agent.tasks import BackgroundTaskManager
            TeamBoardRegistry.get_instance().clear_session(curr_sid or "default")
            bg_m = BackgroundTaskManager.get_instance()
            num_cancelled = bg_m.cancel_all_for_session(curr_sid)
        except Exception:
            pass

        # Say "Cancelled" at once. A card that already shows Done keeps it.
        card = getattr(self, "_current_assistant_card", None)
        if card is not None and getattr(card, "is_generating", False):
            card.abort_requested = True
            try:
                card.abort()
            except Exception:
                pass

        # Close any active headless browser / CDP session so it doesn't keep running
        try:
            from ...browser import engine as _browser_eng_mod
            eng = getattr(_browser_eng_mod, "_ENGINE_SINGLETON", None)
            if eng is not None:
                eng.close()
        except Exception:
            pass

        # Freeze all running ToolBlocks & team member blocks so timers stop immediately
        try:
            cs = self.query_one("#chat-scroll", VerticalScroll)
            for b in cs.query(ToolBlock):
                for mb in (getattr(b, "team_member_blocks", None) or []):
                    if getattr(mb, "tool_running", False):
                        mb.tool_running = False
                        mb._stop_spinner()
                        mb.subagent_status = "cancelled"
                        mb.subagent_live_tool = "Cancelled"
                        mb.update_header()
                if getattr(b, "tool_running", False):
                    if getattr(b, "subagent_role", "") or getattr(b, "subagent_team", ""):
                        b.tool_running = False
                        b._stop_spinner()
                        b.subagent_status = "cancelled"
                        b.subagent_live_tool = "Cancelled"
                        b.update_header()
                    else:
                        b.finish({"error": "cancelled"})
        except Exception:
            pass

        self._update_meta_bars()
        self._hide_hints()
        return num_cancelled

    def action_handle_interrupt(self) -> None:
        try:
            # Always prioritize copying selected text (mouse selection on chat/side-chat
            # or text selection in a focused input) without cancelling generation or exiting.
            try:
                scr = getattr(self, "screen", None)
                if scr is not None and hasattr(scr, "get_selected_text"):
                    screen_sel = scr.get_selected_text()
                    if screen_sel:
                        if copy_text_to_clipboard(screen_sel):
                            try:
                                if hasattr(scr, "clear_selection"):
                                    scr.clear_selection()
                            except Exception:
                                pass
                            self.notify(
                                f"Copied selection to clipboard ({len(screen_sel)} chars)",
                                title="Clipboard",
                                timeout=2.0,
                            )
                            return
            except Exception:
                pass

            try:
                focused = getattr(self, "focused", None)
                sel_text = getattr(focused, "selected_text", "") if focused else ""
                if sel_text:
                    if copy_text_to_clipboard(sel_text):
                        self.notify(
                            f"Copied selection to clipboard ({len(sel_text)} chars)",
                            title="Clipboard",
                            timeout=2.0,
                        )
                        return
            except Exception:
                pass

            curr_sid = str(getattr(self, "current_session_id", "") or "")
            has_bg = False
            try:
                from ...agent.tasks import BackgroundTaskManager
                has_bg = BackgroundTaskManager.get_instance().has_active_background(session_id=curr_sid)
            except Exception:
                pass
            has_procs = bool(getattr(self, "_active_subagent_worker_procs", None))
            has_running_tools = False
            try:
                has_running_tools = any(
                    getattr(b, "tool_running", False)
                    for b in self.query_one("#chat-scroll", VerticalScroll).query(ToolBlock)
                )
            except Exception:
                pass
            if self.is_generating or has_bg or has_procs or has_running_tools:
                num_cancelled = self._perform_full_cancel()
                if getattr(self, "_queue_send_now_sid", None):
                    self.notify("Sending queued prompt…", title="Queue", timeout=1.5)
                elif num_cancelled > 0:
                    self.notify(f"Generation and {num_cancelled} background task(s) cancelled.", title="Cancelled", timeout=2.5)
                else:
                    self.notify("Generation cancelled (Ctrl+C)", title="Cancelled", timeout=2.0)
                return

            try:
                expanded_tools = [b for b in self.query(ToolBlock) if getattr(b, "is_expanded", False) and not b.has_class("-folded")]
                if expanded_tools:
                    target_tool = expanded_tools[-1]
                    content_to_copy = ""
                    if target_tool.tool_name == "edit" and target_tool.result_data and "diff_entries" in target_tool.result_data:
                        lines = [f"# Edit: {target_tool.target}"]
                        for entry in target_tool.result_data["diff_entries"]:
                            if len(entry) >= 3:
                                ln, t, c = entry[0], entry[1], entry[2]
                                prefix = "-" if t == "del" else ("+" if t == "add" else " ")
                                lines.append(f"{prefix} {ln:>4}: {c}")
                        content_to_copy = "\n".join(lines)
                    elif target_tool.result_data and ("content" in target_tool.result_data or "stdout" in target_tool.result_data):
                        content_to_copy = str(target_tool.result_data.get("content") or target_tool.result_data.get("stdout") or "")

                    if not content_to_copy and getattr(target_tool, "details_text", ""):
                        content_to_copy = target_tool.details_text

                    if not content_to_copy and target_tool.result_data:
                        try:
                            content_to_copy = json.dumps(target_tool.result_data, indent=2, ensure_ascii=False)
                        except Exception:
                            content_to_copy = str(target_tool.result_data)

                    if content_to_copy:
                        copy_text_to_clipboard(content_to_copy)
                        self.notify(f"Copied [{target_tool.tool_name}] to clipboard ({len(content_to_copy)} chars)", title="Clipboard", timeout=2.0)
                        return
            except Exception:
                pass

            try:
                expanded_thinking = [tb for tb in self.query(ThinkingBlock) if getattr(tb, "is_expanded", False) and not tb.has_class("-folded")]
                if expanded_thinking:
                    content_to_copy = getattr(expanded_thinking[-1], "thinking_text", "")
                    if content_to_copy:
                        copy_text_to_clipboard(content_to_copy)
                        self.notify(f"Copied thoughts to clipboard ({len(content_to_copy)} chars)", title="Clipboard", timeout=2.0)
                        return
            except Exception:
                pass

            try:
                if len(self.screen_stack) > 1:
                    top = self.screen_stack[-1]
                    content = getattr(top, "diff_text", None) or getattr(top, "content", None)
                    if content:
                        copy_text_to_clipboard(str(content))
                        self.notify("Copied window content to clipboard", title="Clipboard", timeout=2.0)
                        return
                    self.action_handle_escape()
                    return
            except Exception:
                pass

            try:
                inp_id = "#prompt-input" if self.in_chat_mode else "#hero-prompt-input"
                inp = self.query_one(inp_id, AutoExpandingInput)
                if inp.text.strip():
                    copy_text_to_clipboard(inp.text)
                    self.notify(f"Copied input text to clipboard ({len(inp.text)} chars)", title="Clipboard", timeout=2.0)
                    return
            except Exception:
                pass

            try:
                assistant_msgs = [m["content"] for m in self.messages if m.get("role") == "assistant" and m.get("content")]
                if assistant_msgs:
                    copy_text_to_clipboard(assistant_msgs[-1])
                    self.notify("Copied last response to clipboard", title="Clipboard", timeout=2.0)
                else:
                    self.notify("Type /quit to exit the application", timeout=2.0)
            except Exception:
                pass
        except Exception:
            pass


    def action_handle_escape(self) -> None:
        vstate = getattr(self, "_voice_state", "idle")
        if vstate == "recording":
            self._cancel_voice_recording()
            return
        if vstate == "transcribing":
            self._cancel_voice_transcription()
            return
        if len(self.screen_stack) > 1:
            top = self.screen_stack[-1]
            if hasattr(top, "action_dismiss_modal"):
                top.action_dismiss_modal()
            elif hasattr(top, "action_cancel"):
                top.action_cancel()
            elif hasattr(top, "dismiss"):
                top.dismiss(None)
            else:
                self.pop_screen()
            return

        if getattr(self, "_pending_approval_evt", None):
            self.on_approval_action_selected(ApprovalBar.ActionSelected("reject", getattr(self, "_pending_approval_details", None)))
            return

        if bool(getattr(self, "_hint_matches", None)):
            self._hide_hints()
            return

        # Escape while focused inside Side Chat: abort generation first, else close it.
        try:
            pane = self.query_one("#side-chat-pane")
            if pane.styles.display == "block":
                focused = getattr(self, "focused", None)
                node = focused
                in_side = False
                while node is not None:
                    if node is pane:
                        in_side = True
                        break
                    node = getattr(node, "parent", None)
                if in_side:
                    if hasattr(pane, "handle_escape") and pane.handle_escape():
                        return
                    if hasattr(self, "close_side_chat"):
                        self.close_side_chat()
                        return
        except Exception:
            pass

        if getattr(self, "_loop_locked", False):
            import time as _time
            now_m = _time.monotonic()
            armed_at = float(getattr(self, "_loop_esc_armed_at", 0.0) or 0.0)
            if armed_at > 0.0 and (now_m - armed_at) <= 2.5:
                stopped = self._stop_loop_ui_lock(cancel_generation=True)
                self.notify(f"Loop stopped ({stopped})." if stopped else "Loop stopped.", severity="warning", timeout=2.5)
            else:
                self._loop_esc_armed_at = now_m
                self._refresh_loop_banner()
                self.notify("Press Esc again within 2.5s to stop the active loop.", title="Loop", severity="information", timeout=2.5)
            return

        from ...agent.tasks import BackgroundTaskManager
        bg_mgr = BackgroundTaskManager.get_instance()
        has_active_bg = bg_mgr.has_active_background(session_id=self.current_session_id)

        if self.is_generating or has_active_bg:
            now_m = time.monotonic()
            armed_until = float(getattr(self, "_esc_cancel_armed_until", 0.0) or 0.0)
            if now_m < armed_until:
                num_cancelled = self._perform_full_cancel()
                if num_cancelled > 0:
                    self.notify(f"Generation and {num_cancelled} background task(s) cancelled.", severity="warning", timeout=2.5)
                else:
                    self.notify("Generation cancelled.", severity="warning", timeout=2.0)
                try:
                    self.set_focus(self.query_one("#prompt-input", AutoExpandingInput))
                except Exception:
                    pass
            else:
                self._esc_cancel_armed_until = now_m + 2.5
                self._update_meta_bars()
                try:
                    self.set_timer(2.6, self._disarm_esc_cancel)
                except Exception:
                    pass
            return

        self._last_escape_time = 0.0
        self._hide_hints()


    @on(events.Click, "#hero-view")
    @on(events.Click, "#hero-card")
    @on(events.Click, "#hero-input-box")
    def _on_hero_area_click(self, event: events.Click) -> None:
        try:
            self.set_focus(self.query_one("#hero-prompt-input", AutoExpandingInput))
        except Exception:
            pass


    @on(events.Click, "#bottom-dock")
    @on(events.Click, "#jump-to-new")
    def _on_jump_to_new(self, event: events.Click) -> None:
        """What `End` does, for the people who click instead of pressing it.

        The hint it replaces said "End aby wrocic" - the user was told the only
        way out was a key, while the cursor was sitting on the words describing
        it.
        """
        self.action_scroll_chat_bottom()


    @on(events.Click, "#input-card")
    def _on_chat_area_click(self, event: events.Click) -> None:
        if getattr(self, "_loop_locked", False):
            return
        try:
            self.set_focus(self.query_one("#prompt-input", AutoExpandingInput))
        except Exception:
            pass


    def _sync_dock_bar_visibility(self) -> None:
        """Keep the queue next to the approval bar; only hints hide it.

        TODO is hidden while the approval bar or command hints are open so
        the dock stays compact. The queue is different: the user reviews an
        edit and still needs to send the queued prompt, so it must stay
        visible with Approve/Remove. Only the command-hint list hides it.
        """
        try:
            approval_vis = False
            hints_vis = False
            try:
                approval_vis = self.query_one("#approval-bar").styles.display == "block"
            except Exception:
                pass
            try:
                hints_vis = self.query_one("#cmd-hints").styles.display == "block"
            except Exception:
                pass
            suppress_todo = hints_vis

            try:
                todo_bar = self.query_one("#todo-preview-bar", TodoPreviewBar)
                want_todo = "none" if suppress_todo else ("block" if getattr(todo_bar, "steps", None) else "none")
                if todo_bar.styles.display != want_todo:
                    todo_bar.styles.display = want_todo
            except Exception:
                pass

            try:
                queue_bar = self.query_one("#queue-bar", QueueBar)
                q = self._get_prompt_queue() if hasattr(self, "_get_prompt_queue") else []
                want_queue = "none" if hints_vis else ("block" if q else "none")
                if queue_bar.styles.display != want_queue:
                    queue_bar.styles.display = want_queue
            except Exception:
                pass
        except Exception:
            pass

    @staticmethod
    def _split_msg_chars(m: Dict[str, Any]) -> Tuple[int, int, int]:
        """Return (non_tool_chars, tool_chars, think_chars) for one chat message."""
        if not isinstance(m, dict):
            return (len(str(m or "")), 0, 0)
        role = str(m.get("role", "") or "").lower()
        content = str(m.get("content", "") or "")
        think = str(m.get("thinking", "") or m.get("reasoning_content", "") or "")
        stripped = content.lstrip()
        tool_chars = 0
        non_tool_chars = 0
        think_chars = len(think)
        if role == "tool" or stripped.startswith(("[tool:", "<tool_response")):
            tool_chars += len(content)
        else:
            non_tool_chars += len(content)
        tcs = m.get("tool_calls")
        if isinstance(tcs, list):
            for tc in tcs:
                if isinstance(tc, dict):
                    fn = tc.get("function")
                    if isinstance(fn, dict):
                        tool_chars += len(str(fn.get("name", "") or "")) + len(str(fn.get("arguments", "") or ""))
                    else:
                        tool_chars += len(str(tc))
                else:
                    tool_chars += len(str(tc or ""))
        return (non_tool_chars, tool_chars, think_chars)

    @staticmethod
    def _msg_char_len(m: Dict[str, Any]) -> int:
        nt, tc, th = UIMixin._split_msg_chars(m)
        return nt + tc + th

    @staticmethod
    def _slice_messages_from_last_summary(msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Return messages starting from the most recent summarizing/compaction boundary."""
        if not msgs:
            return []
        last_sum_idx = -1
        for i, m in enumerate(msgs):
            if not isinstance(m, dict):
                continue
            if m.get("is_summary") or m.get("compacted_summary"):
                last_sum_idx = i
                continue
            c = str(m.get("content", "") or "")
            if c.startswith(("[Context Summary", "[Compacted Context", "## Context Summary", "## Conversation Summary")):
                last_sum_idx = i
        return msgs[last_sum_idx:] if last_sum_idx > 0 else msgs

    def _update_bottom_token_bar(self, extra_draft_text: str = "", force: bool = False) -> None:
        """Update the 1-row BottomStatusBar token counter & workdir without layout thrashing."""
        if not force and not extra_draft_text:
            now = time.time()
            if now - float(getattr(self, "_last_tok_bar_call_ts", 0.0) or 0.0) < 0.2:
                return
            self._last_tok_bar_call_ts = now
        try:
            from ..widgets.status_bars import BottomStatusBar
            bar = self.query_one("#bottom-status-bar", BottomStatusBar)
        except Exception:
            return
        try:
            ui_cfg = (self.settings.config.get("ui") or {}) if getattr(self, "settings", None) else {}
            sess_cfg = (self.settings.config.get("session") or {}) if getattr(self, "settings", None) else {}
            want_disp = "block" if bool(ui_cfg.get("show_bottom_token_bar", True)) else "none"
            if bar.styles.display != want_disp:
                bar.styles.display = want_disp
            if want_disp == "none":
                return

            sys_str = str(getattr(self, "system_prompt", "") or "")
            pinned = getattr(self, "pinned_files", {}) or {}
            card = getattr(self, "_current_assistant_card", None)
            w_msgs = getattr(card, "_worker_messages", None) if (card is not None and getattr(self, "is_generating", False)) else None
            raw_msgs = w_msgs if isinstance(w_msgs, list) and w_msgs else (getattr(self, "messages", []) or [])
            msgs = self._slice_messages_from_last_summary(raw_msgs)
            last_msg_len = self._msg_char_len(msgs[-1]) if msgs else 0
            cache_key = (id(raw_msgs), len(raw_msgs), len(msgs), last_msg_len, len(pinned), len(sys_str))
            if getattr(self, "_tok_base_cache_key", None) != cache_key:
                sys_t = max(0, len(sys_str) // 4)
                pin_t = sum(max(0, len(str(v or "")) // 4) for v in pinned.values())
                non_tool_chars = 0
                tool_chars = 0
                think_chars = 0
                for m in msgs:
                    nt, tc, th = self._split_msg_chars(m)
                    non_tool_chars += nt
                    tool_chars += tc
                    think_chars += th
                self._tok_base_cache_key = cache_key
                self._tok_non_tool_tokens = sys_t + pin_t + (non_tool_chars // 4)
                self._tok_msg_tool_tokens = tool_chars // 4
                self._tok_msg_think_tokens = think_chars // 4

            draft_t = max(0, len(str(extra_draft_text or "")) // 4)
            live_stream_t = 0
            if card is not None and getattr(self, "is_generating", False):
                live_chars = len(str(getattr(card, "raw_text", "") or ""))
                ltw = getattr(card, "live_tool_widget", None)
                if ltw is not None and getattr(card, "generating_tool_name", ""):
                    lt_txt = str(getattr(ltw, "live_text", "") or getattr(ltw, "_target_code", "") or "")
                    live_chars += len(lt_txt)
                live_stream_t = max(0, live_chars // 4)

            # Historical turns (and pre-summarizing DOM cards on session reopen) are
            # already represented in `msgs`; only count in-flight tool widgets on
            # the currently generating card (thinking is ephemeral and not sent
            # in the next turn's context, so don't inflate and then drop).
            self._tok_dom_hist_tool_chars = 0
            self._tok_dom_hist_think_chars = 0
            cur_epoch = int(getattr(self, "_context_compaction_epoch", 0) or 0)
            card_tool_chars = 0
            if card is not None and getattr(self, "is_generating", False):
                c_epoch = getattr(card, "_compaction_epoch", cur_epoch)
                for blk in (getattr(card, "tool_blocks", None) or []):
                    b_epoch = getattr(blk, "_compaction_epoch", c_epoch)
                    if b_epoch is not None and int(b_epoch) != cur_epoch:
                        continue
                    card_tool_chars += int(getattr(blk, "_token_chars", 0) or 0)

            tool_t = max(int(getattr(self, "_tok_msg_tool_tokens", 0)), card_tool_chars // 4)
            think_t = int(getattr(self, "_tok_msg_think_tokens", 0))
            base_total = int(getattr(self, "_tok_non_tool_tokens", 0)) + tool_t + think_t + live_stream_t

            curr_sid = str(getattr(self, "current_session_id", "") or "")
            floor_key = (curr_sid, cur_epoch)
            prev_floor = getattr(self, "_tok_monotonic_floor", None)
            if not msgs:
                self._tok_monotonic_floor = (floor_key, 0)
            elif isinstance(prev_floor, tuple) and prev_floor[0] == floor_key:
                if base_total < prev_floor[1]:
                    base_total = prev_floor[1]
                else:
                    self._tok_monotonic_floor = (floor_key, base_total)
            else:
                self._tok_monotonic_floor = (floor_key, base_total)

            meter = (getattr(self, "_ctx_meters", None) or {}).get(getattr(self, "current_session_id", None))
            if meter is not None and raw_msgs and (meter.measured or meter.overhead):
                base_total = meter.total(raw_msgs)

            total_t = base_total + draft_t

            phase = str(getattr(self, "_orch_phase", "plan") or "plan")
            lim_key = (
                str(getattr(self, "current_provider", "") or ""),
                str(getattr(self, "current_model_id", "") or ""),
                phase,
            )
            lim_cache = getattr(self, "_tok_max_ctx_cache", None)
            if lim_cache is None or lim_cache[0] != lim_key:
                max_ctx = 128000
                if hasattr(self, "_dynamic_limit"):
                    try:
                        max_ctx = max(1, int(self._dynamic_limit(prefer=phase)))
                    except Exception:
                        pass
                self._tok_max_ctx_cache = (lim_key, max_ctx)
            else:
                max_ctx = lim_cache[1]
            thresh = int(sess_cfg.get("auto_compact_threshold", 85) or 85)
            fmt_mode = str(ui_cfg.get("token_bar_format", "short") or "short")
            st = getattr(self, "stats", {}) or {}
            bar.set_workdir(getattr(self, "workdir", ""))
            bar.set_tokens(
                total_t,
                max_context=max_ctx,
                threshold_pct=thresh,
                fmt_mode=fmt_mode,
                session_in=int(st.get("tokens_in", 0) or 0),
                session_out=int(st.get("tokens_out", 0) or 0),
                animate=True,
            )
        except Exception:
            pass

    def _reset_context_meter_after_compaction(self) -> None:
        """Advance compaction epoch and force-refresh the bottom context usage meter."""
        self._context_compaction_epoch = int(getattr(self, "_context_compaction_epoch", 0) or 0) + 1
        meter = (getattr(self, "_ctx_meters", None) or {}).get(getattr(self, "current_session_id", None))
        if meter is not None:
            meter.forget()
        self._tok_base_cache_key = None
        self._tok_monotonic_floor = None
        self._tok_dom_hist_tool_chars = 0
        self._tok_dom_hist_think_chars = 0
        self._tok_dom_scan_at = 0.0
        self._update_bottom_token_bar(force=True)

    def _on_todo_updated(self, steps: List[str]) -> None:
        ui_tid = getattr(self, "_ui_thread_id", None)
        if ui_tid is not None and threading.get_ident() != ui_tid:
            try:
                self.call_from_thread(self._on_todo_updated, list(steps))
            except Exception:
                pass
            return
        try:
            todo_bar = self.query_one("#todo-preview-bar", TodoPreviewBar)
            todo_bar.update_steps(steps)
            self._sync_dock_bar_visibility()
        except Exception:
            pass


    def _on_tool_start(self, tool_name: str, target: str) -> None:
        self.stats["tools_run"] += 1
        chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
        if self._current_assistant_card:
            self.call_from_thread(self._current_assistant_card.add_tool, tool_name, target)
        else:
            block = ToolBlock(tool_name, target)
            self.call_from_thread(chat_scroll.mount, block)
        self.call_from_thread(self._scroll_chat_to_end_if_enabled)


    def _on_tool_finish(self, tool_name: str, target: str, result: Dict[str, Any]) -> None:
        if self._current_assistant_card:
            self.call_from_thread(self._current_assistant_card.finish_tool, result)
        else:
            chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
            blocks = chat_scroll.query(ToolBlock)
            if blocks:
                blocks[-1].finish(result)
        self.call_from_thread(self._scroll_chat_to_end_if_enabled)


    def _switch_to_chat(self) -> None:
        self.in_chat_mode = True
        try:
            hero_view = self.query_one("#hero-view", Vertical)
            chat_view = self.query_one("#chat-view", Vertical)
            hero_view.add_class("hidden")
            hero_view.styles.display = "none"
            chat_view.remove_class("hidden")
            chat_view.styles.display = "block"
            self.refresh(layout=True)
            self.query_one("#prompt-input", AutoExpandingInput).focus()
        except Exception:
            pass
        self._update_terminal_title()


    def _switch_to_hero(self) -> None:
        self.in_chat_mode = False
        try:
            chat_view = self.query_one("#chat-view", Vertical)
            hero_view = self.query_one("#hero-view", Vertical)
            chat_view.add_class("hidden")
            chat_view.styles.display = "none"
            hero_view.remove_class("hidden")
            hero_view.styles.display = "block"
            self.refresh(layout=True)
            self.query_one("#hero-prompt-input", AutoExpandingInput).focus()
        except Exception:
            pass
        self._update_terminal_title()


    def _switch_to_chat_view(self) -> None:
        self._switch_to_chat()


    def _add_msg(self, css_class: str, text: str) -> Static:
        container = self.query_one("#chat-scroll", VerticalScroll)
        w = Static(text, classes=css_class)
        container.mount(w)
        container.scroll_end(animate=False)
        return w


    def _feedback(self, text: str, title: str = "", severity: str = "information", timeout: float = 3.5) -> None:
        """Display system and command feedback strictly as a top-right Toast notification."""
        try:
            plain = re.sub(r"\[[^\]]*\]", "", text or "").strip()
            if not plain:
                return
            if len(plain) > 220:
                plain = plain[:217].rstrip() + "..."
            kwargs: Dict[str, Any] = {"severity": severity, "timeout": timeout}
            if title:
                kwargs["title"] = title
            self.notify(plain, **kwargs)
        except Exception:
            pass


    @on(AutoExpandingInput.Submitted, "#hero-prompt-input")
    def on_hero_input_submitted(self, event: AutoExpandingInput.Submitted) -> None:
        prompt = event.value.strip()
        if not prompt:
            return
        self._handle_submit(prompt, from_hero=True)


    @on(AutoExpandingInput.Submitted, "#prompt-input")
    def on_chat_input_submitted(self, event: AutoExpandingInput.Submitted) -> None:
        if getattr(self, "_loop_locked", False):
            return
        prompt = event.value.strip()
        if not prompt:
            return
        self._handle_submit(prompt, from_hero=False)


    @on(TextArea.Changed, "#hero-prompt-input")
    @on(TextArea.Changed, "#prompt-input")
    @on(TextArea.Changed, "#side-prompt-input")
    def on_input_changed(self, event: TextArea.Changed) -> None:
        if isinstance(event.text_area, AutoExpandingInput):
            event.text_area._update_auto_height()
            # A bare path typed into the prompt used to pin the file by itself,
            # mid-word, just because what you had typed so far happened to be
            # an existing file. Context is now attached explicitly with
            # @mention, completed by the hint dropdown.
            self._refresh_command_hints(event.text_area)
            if event.text_area.id == "prompt-input":
                self._update_bottom_token_bar(event.text_area.text)


    def _refresh_command_hints(self, inp: AutoExpandingInput) -> None:
        self._hint_input_id = inp.id
        text = inp.text
        val = text.strip()
        mention = self._mention_query(text)
        hash_q = self._hash_mention_query(text)
        container_map = {
            "hero-prompt-input": "#hero-cmd-hints",
            "prompt-input": "#cmd-hints",
            "side-prompt-input": "#side-cmd-hints",
        }
        active_hid = container_map.get(self._hint_input_id)
        if not val.startswith("/") and mention is None and hash_q is None:
            if not getattr(self, "_hint_matches", None):
                try:
                    if active_hid and self.query_one(active_hid, VerticalScroll).styles.display != "block":
                        return
                except Exception:
                    return
            self._hint_kind = "command"
            self._hint_matches = []
        elif val.startswith("/"):
            self._hint_kind = "command"
            v = val.lower()
            now = time.time()
            cache = getattr(self, "_custom_cmds_cache", None)
            if cache is None or cache[0] != getattr(self, "workdir", "") or (now - cache[1]) > 5.0:
                try:
                    from ...core.components import WEB_COMMANDS, web_ui_ready
                    from ...core.tunnel import get_app_root
                    _web_ok = web_ui_ready(get_app_root())
                except Exception:
                    WEB_COMMANDS, _web_ok = frozenset(), True
                all_docs = {k: v for k, v in COMMANDS_DOC.items()
                            if _web_ok or k not in WEB_COMMANDS}
                try:
                    from ...core.custom_extensions import list_custom_commands
                    for cc in list_custom_commands(self.workdir):
                        all_docs.setdefault(cc["name"], f"[custom] {cc['description']}")
                except Exception:
                    pass
                self._custom_cmds_cache = (getattr(self, "workdir", ""), now, all_docs)
            else:
                all_docs = cache[2]
            matches = []
            for c, _desc in all_docs.items():
                cl = c.lower()
                if cl.startswith(v) or (len(v) > 1 and v[1:] in cl[1:]):
                    matches.append(c)
            self._hint_matches = matches
            self._custom_hint_docs = all_docs
        elif hash_q is not None:
            self._hint_kind = "file"
            self._hint_matches = []
            if self._hint_input_id != "side-prompt-input":
                q_low = hash_q.strip().lower()
                if not q_low or "side".startswith(q_low):
                    self._hint_matches = ["#side"]
        else:
            self._hint_kind = "file"
            self._hint_matches = self._match_workspace_files(mention)
        self._hint_sel = 0 if self._hint_matches else -1
        self._hint_top = 0

        if self._hint_kind == "file":
            has_side_msgs = False
            try:
                has_side_msgs = bool(getattr(self.query_one("#side-chat-pane"), "_messages", None))
            except Exception:
                has_side_msgs = False
            side_desc = "side chat transcript" if has_side_msgs else "side chat (empty)"
            lines = [
                f"[b #58a6ff]{path}[/]  [dim]{side_desc if path == '#side' else 'file'}[/]"
                for path in self._hint_matches
            ]
        else:
            docs_map = getattr(self, "_custom_hint_docs", None) or COMMANDS_DOC
            lines = [f"[b #58a6ff]{cmd}[/]  [dim]{docs_map.get(cmd, '')}[/]"
                     for cmd in self._hint_matches]
        for other_hid in ("#cmd-hints", "#hero-cmd-hints", "#side-cmd-hints"):
            if other_hid == active_hid:
                continue
            try:
                other_w = self.query_one(other_hid, VerticalScroll)
                if other_w.styles.display != "none":
                    other_w.styles.display = "none"
            except Exception:
                pass

        self._hint_rows = {}
        if active_hid:
            try:
                cont = self.query_one(active_hid, VerticalScroll)
                if lines:
                    cont.remove_children()
                    rows = [HintRow(line, hint_index=i, cmd=cmd)
                            for i, (line, cmd) in enumerate(zip(lines, self._hint_matches))]
                    cont.mount(*rows)
                    if cont.styles.display != "block":
                        cont.styles.display = "block"
                    cont.scroll_to(y=0, animate=False)
                    self._hint_rows[active_hid] = rows
                else:
                    if cont.styles.display != "none":
                        cont.styles.display = "none"
            except Exception:
                pass
        if lines:
            self._apply_hint_selection()
        if active_hid == "#cmd-hints":
            self._sync_dock_bar_visibility()


    def _apply_hint_selection(self) -> None:
        container_map = {
            "hero-prompt-input": "#hero-cmd-hints",
            "prompt-input": "#cmd-hints",
            "side-prompt-input": "#side-cmd-hints",
        }
        active_hid = container_map.get(self._hint_input_id)
        if active_hid is None or active_hid not in self._hint_rows:
            return
        rows = self._hint_rows[active_hid]
        try:
            cont = self.query_one(active_hid, VerticalScroll)
        except Exception:
            return
        for i, w in enumerate(rows):
            w.set_selected(i == self._hint_sel)

        top = self._hint_top
        vis = self.HINTS_VISIBLE_ROWS
        if 0 <= self._hint_sel < len(rows):
            if self._hint_sel < top:
                top = self._hint_sel
            elif self._hint_sel > top + vis - 1:
                top = self._hint_sel - vis + 1
        else:
            top = 0
        self._hint_top = top
        cont.scroll_to(y=top, animate=False)


    def _hide_hints(self) -> None:
        self._hint_matches = []
        self._hint_sel = -1
        self._hint_input_id = None
        self._hint_top = 0
        self._hint_rows = {}
        self._hint_kind = "command"
        for hid in ("#cmd-hints", "#hero-cmd-hints", "#side-cmd-hints"):
            try:
                self.query_one(hid, VerticalScroll).styles.display = "none"
            except Exception:
                pass
        self._sync_dock_bar_visibility()


    def _hint_move(self, delta: int) -> None:
        if not self._hint_matches:
            return
        n = len(self._hint_matches)
        if self._hint_sel < 0:
            self._hint_sel = 0 if delta > 0 else n - 1
        else:
            self._hint_sel = (self._hint_sel + delta) % n
        self._apply_hint_selection()


    @staticmethod
    def _mention_query(text: str) -> Optional[str]:
        """Text after the trailing `@`, or None when no mention is being typed.

        Only the last token counts: an `@` in the middle of a sentence is
        already part of the prompt, not something to complete.
        """
        if not text or text[-1].isspace():
            return None
        token = text.rsplit(None, 1)[-1]
        if token.startswith("@"):
            return token[1:]
        return None

    @staticmethod
    def _hash_mention_query(text: str) -> Optional[str]:
        """Text after trailing `#` (e.g. `#side`), or None when no `#` mention is active."""
        if not text or text[-1].isspace():
            return None
        token = text.rsplit(None, 1)[-1]
        if token.startswith("#"):
            return token[1:]
        return None


    def _workspace_files(self) -> List[str]:
        """Project-relative posix paths, refreshed off-thread so `@` never blocks UI."""
        now = time.time()
        if self._file_cache and now - self._file_cache_at < 5.0:
            return self._file_cache
        if not getattr(self, "_file_cache_refreshing", False):
            self._file_cache_refreshing = True
            workdir = self.workdir
            skip_dirs = self._MENTION_SKIP_DIRS

            def _scan_bg() -> None:
                found: List[str] = []
                try:
                    for root, dirs, files in os.walk(workdir):
                        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
                        rel_root = os.path.relpath(root, workdir)
                        for name in files:
                            rel = name if rel_root == "." else os.path.join(rel_root, name)
                            found.append(rel.replace("\\", "/"))
                        if len(found) >= 4000:
                            break
                except Exception:
                    pass
                found.sort()
                self._file_cache = found
                self._file_cache_at = time.time()
                self._file_cache_refreshing = False
                try:
                    hid = getattr(self, "_hint_input_id", None)
                    if hid:
                        def _retrigger() -> None:
                            try:
                                inp_w = self.query_one(f"#{hid}", AutoExpandingInput)
                                if self._mention_query(inp_w.text) is not None:
                                    self._refresh_command_hints(inp_w)
                            except Exception:
                                pass
                        self.call_from_thread(_retrigger)
                except Exception:
                    pass

            threading.Thread(target=_scan_bg, daemon=True).start()
        return self._file_cache or []


    def _match_workspace_files(self, query: str, limit: int = 8) -> List[str]:
        q = query.lower().replace("\\", "/")
        files = self._workspace_files()
        if not q:
            hits = files[:limit]
        else:
            hits = [f for f in files if q in f.lower()]
            # Shorter paths first: `app.py` before `src/x/deep/app.py`.
            hits.sort(key=lambda f: (not f.lower().endswith(q), len(f)))
            hits = hits[:limit]
        return ["@" + f for f in hits]


    @staticmethod
    def _replace_mention(text: str, completion: str) -> str:
        """Swap the trailing `@token` or `#token` for `completion`, keeping earlier text."""
        marker = "#" if str(completion or "").startswith("#") else "@"
        head, sep, tail = text.rpartition(marker)
        if not sep or any(ch.isspace() for ch in tail):
            return text + completion + " "
        return head + completion + " "


    def _pin_mentions(self, prompt: str) -> None:
        """Attach every existing `@path` in the prompt to the context."""
        if not prompt or prompt[0] in ("/", "!", "$"):
            return
        seen: set = set()
        for mention in re.findall(r"(?<![@\w])@([^\s@]+)", prompt):
            path = normalize_separators(mention.strip("'\""))
            if not path or path in seen:
                continue
            seen.add(path)
            full = path if os.path.isabs(path) else os.path.join(self.workdir, path)
            if os.path.isfile(full):
                self._add_file_to_context(path)


    def _hint_complete(self) -> None:
        if not self._hint_matches:
            return
        sel = self._hint_sel if self._hint_sel >= 0 else 0
        cmd = self._hint_matches[sel]
        try:
            inp = self.query_one(f"#{self._hint_input_id}", AutoExpandingInput)
            if self._hint_kind == "file":
                inp.text = self._replace_mention(inp.text, cmd)
            else:
                inp.text = cmd + " "
            inp._update_auto_height()
            lines = inp.text.split("\n")
            inp.cursor_location = (max(0, len(lines) - 1), len(lines[-1]) if lines else 0)
        except Exception:
            pass


    def _hint_execute(self) -> None:
        if not self._hint_matches or not (0 <= self._hint_sel < len(self._hint_matches)):
            return
        # A file mention completes in place; Enter submits on the next press.
        # Submitting `@ap` here would send a half-typed path to the model.
        if self._hint_kind == "file":
            self._hint_complete()
            return
        cmd = self._hint_matches[self._hint_sel]
        from_hero = self._hint_input_id == "hero-prompt-input"
        try:
            inp = self.query_one(f"#{self._hint_input_id}", AutoExpandingInput)
            inp.text = ""
            inp.styles.height = 2
            inp._update_auto_height()
        except Exception:
            pass
        self._hide_hints()
        self._handle_submit(cmd, from_hero=from_hero)


    def _hint_click(self, idx: int) -> None:
        if not (0 <= idx < len(self._hint_matches)):
            return
        self._hint_sel = idx
        self._apply_hint_selection()
        self._hint_execute()


    def _hint_select_and_execute(self, cmd: str) -> None:
        if self._hint_kind == "file":
            self._hint_complete()
            return
        from_hero = self._hint_input_id == "hero-prompt-input"
        self._hide_hints()
        try:
            inp = self.query_one(f"#{self._hint_input_id}", AutoExpandingInput)
            inp.text = ""
            inp.styles.height = 2
            inp._update_auto_height()
        except Exception:
            pass
        self._handle_submit(cmd, from_hero=from_hero)

    # ── Voice Dictation (◉ F2 -> ● 0:04 -> Transcribing...) ──────────────────

    def _active_voice_input(self) -> Optional[AutoExpandingInput]:
        forced_id = str(getattr(self, "_voice_target_input_id", "") or "").strip()
        if forced_id:
            try:
                return self.query_one(f"#{forced_id}", AutoExpandingInput)
            except Exception:
                pass
        try:
            focused = getattr(self, "focused", None)
            pane = self.query_one("#side-chat-pane")
            node = focused
            while node is not None:
                if node is pane:
                    return self.query_one("#side-prompt-input", AutoExpandingInput)
                node = getattr(node, "parent", None)
        except Exception:
            pass
        inp_id = "#prompt-input" if getattr(self, "in_chat_mode", False) else "#hero-prompt-input"
        try:
            return self.query_one(inp_id, AutoExpandingInput)
        except Exception:
            return None

    def _set_mic_label(self, markup: str) -> None:
        vstate = str(getattr(self, "_voice_state", "idle") or "idle")
        idle_markup = "[#8b949e]● voice[/]"
        if vstate == "idle":
            self._voice_target_input_id = ""
            for wid in ("#hero-meta-mic", "#input-meta-mic", "#side-meta-mic"):
                try:
                    self.query_one(wid, Static).update(markup)
                except Exception:
                    pass
            return

        target_id = str(getattr(self, "_voice_target_input_id", "") or "").strip()
        if not target_id:
            target_id = str(getattr(getattr(self, "_voice_target_input", None), "id", "") or "").strip()
        is_side = (target_id == "side-prompt-input")
        active_wids = ("#side-meta-mic",) if is_side else ("#hero-meta-mic", "#input-meta-mic")
        inactive_wids = ("#hero-meta-mic", "#input-meta-mic") if is_side else ("#side-meta-mic",)
        for wid in active_wids:
            try:
                self.query_one(wid, Static).update(markup)
            except Exception:
                pass
        for wid in inactive_wids:
            try:
                self.query_one(wid, Static).update(idle_markup)
            except Exception:
                pass

    def _stop_voice_timer(self) -> None:
        timer = getattr(self, "_voice_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
            self._voice_timer = None

    def _voice_wave_glyph(self, level: float) -> str:
        glyphs = "▂▃▄▅▆▇█"
        lvl = float(level or 0.0)
        if lvl < 0.015:
            return glyphs[0]
        amp = min(1.0, (lvl - 0.01) * 1.35)
        idx = min(len(glyphs) - 1, max(1, int(round(amp * (len(glyphs) - 1)))))
        return glyphs[idx]

    def _voice_wave_width(self, prefix_len: int = 9) -> int:
        inp = getattr(self, "_voice_target_input", None) or self._active_voice_input()
        w = 48
        if inp is not None:
            try:
                cw = int(getattr(inp.content_size, "width", 0) or getattr(inp.size, "width", 0) or 0)
                if cw > 0:
                    w = cw - prefix_len - 2
            except Exception:
                pass
        return max(16, w)

    def _voice_wave_bars(self, level: float, step: int) -> str:
        lvl = float(level or 0.0)
        if lvl < 0.025:
            return "▂▂▂▂"
        glyphs = "▂▃▄▅▆▇█"
        amp = min(1.0, (lvl - 0.015) * 1.25)
        weights = (0.55, 1.0, 0.75, 0.45)
        bars = []
        for i in range(4):
            phase = (step + i) % 4
            w = weights[phase]
            idx = min(len(glyphs) - 1, max(0, int(round(amp * w * (len(glyphs) - 1)))))
            bars.append(glyphs[idx])
        return "".join(bars)

    def _tick_voice_ui(self) -> None:
        state = getattr(self, "_voice_state", "idle")
        step = int(getattr(self, "_voice_wave_step", 0))
        self._voice_wave_step = step + 1
        spin = ("⌬", "✻")[(step // 3) % 2]
        mode = getattr(self, "_voice_active_mode", "live")
        if state == "recording":
            rec = getattr(self, "_voice_recorder", None)
            lvl = rec.current_level if rec else 0.0
            now = time.time()
            last_tick = float(getattr(self, "_voice_last_tick_ts", now))
            dt = min(0.5, max(0.0, now - last_tick))
            self._voice_last_tick_ts = now

            if lvl >= 0.012:
                self._voice_silence_elapsed = 0.0
                self._voice_dirty_audio = True
            elif not getattr(self, "_voice_live_busy", False):
                self._voice_silence_elapsed = float(getattr(self, "_voice_silence_elapsed", 0.0)) + dt
                if self._voice_silence_elapsed >= 3.0:
                    self._auto_stop_voice_on_silence()
                    return

            if mode == "record":
                from collections import deque
                elapsed = int(rec.elapsed_seconds) if rec else 0
                mm, ss = divmod(elapsed, 60)
                suffix = f"  ● {mm}:{ss:02d}"
                target_w = self._voice_wave_width(len(suffix))
                hist = getattr(self, "_voice_wave_history", None)
                if hist is None or hist.maxlen != target_w:
                    old = list(hist) if hist is not None else []
                    pad = ["▂"] * max(0, target_w - len(old))
                    hist = deque((pad + old)[-target_w:], maxlen=target_w)
                    self._voice_wave_history = hist
                hist.append(self._voice_wave_glyph(lvl))
                wave_str = "".join(hist)
                self._set_mic_label("[b #f85149]■[/] [#8b949e]stop[/]")
                self._set_voice_input_preview(f"{wave_str}{suffix}")
                return

            bars = self._voice_wave_bars(lvl, step)
            self._set_mic_label(f"[b #f85149]■[/] [#8b949e]{bars}[/]")
            live = str(getattr(self, "_voice_live_text", "") or "")
            is_busy = bool(getattr(self, "_voice_live_busy", False))
            if live:
                self._set_voice_input_preview(f"{live} {spin}" if is_busy else live)
            elif not getattr(self, "_voice_base_text", "") and step % 3 == 0:
                dots = ("...", ".", "..")[int(getattr(self, "_voice_dot_step", 0)) % 3]
                self._voice_dot_step = getattr(self, "_voice_dot_step", 0) + 1
                self._set_voice_input_preview(f"Transcribing{dots}")
            last_done = float(getattr(self, "_voice_last_live_done_ts", 0.0))
            if (
                rec is not None
                and rec.elapsed_seconds >= 0.9
                and (getattr(self, "_voice_dirty_audio", False) or rec.elapsed_seconds >= 1.8)
                and not getattr(self, "_voice_live_busy", False)
                and (now - last_done) >= 1.1
            ):
                self._voice_dirty_audio = False
                self._run_live_voice_snapshot()
        elif state == "transcribing":
            self._set_mic_label("[b #d29922]● voice[/]")
            live = str(getattr(self, "_voice_live_text", "") or "")
            if live:
                self._set_voice_input_preview(f"{live} {spin}")
            elif step % 3 == 0:
                dots = ("...", ".", "..")[int(getattr(self, "_voice_dot_step", 0)) % 3]
                self._voice_dot_step = getattr(self, "_voice_dot_step", 0) + 1
                self._set_voice_input_preview(f"Transcribing{dots}")

    def _set_voice_input_preview(self, preview: str) -> None:
        inp = getattr(self, "_voice_target_input", None) or self._active_voice_input()
        if inp is None:
            return
        base = str(getattr(self, "_voice_base_text", "") or "")
        is_record_wave = (
            getattr(self, "_voice_state", "idle") == "recording"
            and getattr(self, "_voice_active_mode", "live") == "record"
        )
        if is_record_wave and base:
            sep = "" if base.endswith("\n") else "\n"
        else:
            sep = " " if base and not base.endswith((" ", "\n")) else ""
        inp.text = f"{base}{sep}{preview}" if preview else base
        try:
            lines = inp.text.splitlines()
            last_row = max(0, len(lines) - 1)
            last_col = len(lines[-1]) if lines else 0
            inp.cursor_location = (last_row, last_col)
        except Exception:
            pass
        inp._update_auto_height()

    def _run_live_voice_snapshot(self) -> None:
        rec = getattr(self, "_voice_recorder", None)
        if rec is None or not rec.is_recording:
            return
        self._voice_live_busy = True
        req_id = getattr(self, "_voice_req_id", 0)

        def _worker() -> None:
            wav_path = ""
            text = ""
            try:
                wav_path = rec.snapshot_wav()
                if wav_path:
                    from ...core.voice import transcribe_audio
                    text = transcribe_audio(wav_path)
            except Exception:
                text = ""
            finally:
                try:
                    if wav_path and os.path.exists(wav_path):
                        os.remove(wav_path)
                except Exception:
                    pass
                self._voice_last_live_done_ts = time.time()
                self._voice_live_busy = False
            if text:
                try:
                    self.call_from_thread(self._apply_live_voice_text, text, req_id)
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_live_voice_text(self, text: str, req_id: int) -> None:
        if req_id != getattr(self, "_voice_req_id", 0):
            return
        if getattr(self, "_voice_state", "idle") not in ("recording", "transcribing"):
            return
        clean = text.strip()
        if clean:
            self._voice_has_text = True
            self._voice_live_text = clean
            self._set_voice_input_preview(clean)

    def _auto_stop_voice_on_silence(self) -> None:
        if getattr(self, "_voice_active_mode", "live") == "record":
            self.action_toggle_voice_dictation()
            return
        self._stop_voice_timer()
        rec = getattr(self, "_voice_recorder", None)
        if rec is not None:
            try:
                rec.cancel()
            except Exception:
                pass
        req_id = getattr(self, "_voice_req_id", 0)
        kept = str(getattr(self, "_voice_live_text", "") or "")
        self._finish_voice_transcription(kept, "", req_id)

    def _cancel_voice_recording(self) -> None:
        self._stop_voice_timer()
        self._voice_req_id = getattr(self, "_voice_req_id", 0) + 1
        rec = getattr(self, "_voice_recorder", None)
        if rec is not None:
            try:
                rec.cancel()
            except Exception:
                pass
        kept = str(getattr(self, "_voice_live_text", "") or "")
        self._voice_state = "idle"
        self._voice_has_text = False
        self._set_mic_label("[#8b949e]● voice[/]")
        inp = getattr(self, "_voice_target_input", None) or self._active_voice_input()
        if inp is not None:
            inp.styles.color = None
        self._set_voice_input_preview(kept)
        self._voice_target_input = None
        self._voice_base_text = ""
        self._voice_live_text = ""

    def _cancel_voice_transcription(self) -> None:
        self._stop_voice_timer()
        self._voice_req_id = getattr(self, "_voice_req_id", 0) + 1
        self._voice_state = "idle"
        self._voice_has_text = False
        self._set_mic_label("[#8b949e]● voice[/]")
        inp = getattr(self, "_voice_target_input", None) or self._active_voice_input()
        if inp is not None:
            inp.styles.color = None
        base = str(getattr(self, "_voice_base_text", "") or "")
        kept = str(getattr(self, "_voice_live_text", "") or "")
        self._voice_target_input = None
        self._voice_base_text = ""
        self._voice_live_text = ""
        if inp is not None:
            if kept:
                sep = " " if base and not base.endswith((" ", "\n")) else ""
                inp.text = f"{base}{sep}{kept}"
            else:
                inp.text = base
            try:
                lines = inp.text.splitlines()
                last_row = max(0, len(lines) - 1)
                last_col = len(lines[-1]) if lines else 0
                inp.cursor_location = (last_row, last_col)
            except Exception:
                pass
            inp._update_auto_height()
            try:
                self.set_focus(inp)
            except Exception:
                pass

    def action_toggle_voice_dictation(self) -> None:
        state = getattr(self, "_voice_state", "idle")
        if state == "transcribing":
            self._cancel_voice_transcription()
            return

        if not hasattr(self, "_voice_recorder") or self._voice_recorder is None:
            from ...core.voice import VoiceRecorder
            self._voice_recorder = VoiceRecorder()

        if state == "idle":
            from collections import deque
            from ...core.voice import VoiceRecorder, get_effective_voice_mode, is_voice_model_ready
            ready, reason = is_voice_model_ready()
            if not ready:
                self.notify(reason, title="Voice", severity="warning", timeout=4.0)
                if hasattr(self, "_cmd_voicemodel"):
                    self._cmd_voicemodel()
                return
            if not hasattr(self, "_voice_recorder") or self._voice_recorder is None:
                self._voice_recorder = VoiceRecorder()
            try:
                self._voice_recorder.start()
            except Exception as exc:
                self.notify(str(exc), title="Voice", severity="error", timeout=4.0)
                return
            inp = self._active_voice_input()
            self._voice_target_input = inp
            self._voice_base_text = inp.text if inp is not None else ""
            self._voice_live_text = ""
            self._voice_has_text = False
            self._voice_live_busy = False
            self._voice_dirty_audio = False
            self._voice_last_live_done_ts = 0.0
            self._voice_last_tick_ts = time.time()
            self._voice_silence_elapsed = 0.0
            self._voice_dot_step = 0
            self._voice_wave_step = 0
            self._voice_active_mode = get_effective_voice_mode()
            init_w = self._voice_wave_width(len("● 0:00  "))
            self._voice_wave_history = deque(["▂"] * init_w, maxlen=init_w)
            self._voice_req_id = getattr(self, "_voice_req_id", 0) + 1
            self._voice_state = "recording"
            if self._voice_active_mode == "record":
                if inp is not None:
                    inp.styles.color = "#8b949e"
                self._set_mic_label("[b #f85149]■[/] [#8b949e]stop[/]")
                self._set_voice_input_preview(f"{''.join(self._voice_wave_history)}  ● 0:00")
            else:
                self._set_mic_label("[b #f85149]■[/] [#8b949e]▂▂▂▂[/]")
                if not self._voice_base_text:
                    self._set_voice_input_preview("Transcribing...")
            self._stop_voice_timer()
            self._voice_timer = self.set_interval(0.12, self._tick_voice_ui)
            return

        # Stop recording -> final transcription pass
        self._stop_voice_timer()
        try:
            wav_path = self._voice_recorder.stop()
        except Exception:
            wav_path = ""

        if not wav_path:
            kept = str(getattr(self, "_voice_live_text", "") or "")
            self._voice_state = "idle"
            self._voice_has_text = False
            self._set_mic_label("[#484f58]● voice[/]")
            self._set_voice_input_preview(kept)
            self._voice_live_text = ""
            return

        self._voice_state = "transcribing"
        self._voice_req_id = getattr(self, "_voice_req_id", 0) + 1
        req_id = self._voice_req_id
        self._set_mic_label("[b #d29922]● voice[/]")
        if not getattr(self, "_voice_has_text", False):
            self._set_voice_input_preview("Transcribing...")
        self._voice_timer = self.set_interval(0.12, self._tick_voice_ui)
        self._run_voice_transcription(wav_path, req_id)

    def _run_voice_transcription(self, wav_path: str, req_id: int) -> None:
        def _worker() -> None:
            text = ""
            err = ""
            try:
                from ...core.voice import transcribe_audio
                text = transcribe_audio(wav_path)
            except Exception as exc:
                err = str(exc)
            finally:
                try:
                    if wav_path and os.path.exists(wav_path):
                        os.remove(wav_path)
                except Exception:
                    pass
            try:
                self.call_from_thread(self._finish_voice_transcription, text, err, req_id)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_voice_transcription(self, text: str, err: str, req_id: int) -> None:
        if req_id != getattr(self, "_voice_req_id", 0):
            return
        self._stop_voice_timer()
        self._voice_state = "idle"
        self._set_mic_label("[#8b949e]● voice[/]")

        inp = getattr(self, "_voice_target_input", None) or self._active_voice_input()
        if inp is not None:
            inp.styles.color = None
        base = str(getattr(self, "_voice_base_text", "") or "")
        final_text = text.strip() if text and text.strip() else str(getattr(self, "_voice_live_text", "") or "")
        self._voice_target_input = None
        self._voice_base_text = ""
        self._voice_live_text = ""

        if inp is not None:
            if final_text:
                sep = " " if base and not base.endswith((" ", "\n")) else ""
                inp.text = f"{base}{sep}{final_text}"
                try:
                    lines = inp.text.splitlines()
                    last_row = max(0, len(lines) - 1)
                    last_col = len(lines[-1]) if lines else 0
                    inp.cursor_location = (last_row, last_col)
                except Exception:
                    pass
            else:
                inp.text = base
            inp._update_auto_height()
            try:
                self.set_focus(inp)
            except Exception:
                pass

        if err:
            self.notify(err, title="Voice", severity="error", timeout=5.0)
        elif not final_text:
            self.notify("No speech detected.", title="Voice", timeout=2.5)

    # ── Background Model Pre-fetch ───────────────────────────────────────────

    def _prefetch_models_background(self) -> None:
        def _worker() -> None:
            try:
                from ...core.providers import KEYLESS, PROVIDERS_CATALOG, fetch_remote_models
                custom_provs = self.settings.get_custom_providers()
                cache: Dict[str, List[Dict[str, Any]]] = getattr(self, "_prefetched_provider_models", None) or {}
                stamps: Dict[str, float] = getattr(self, "_prefetched_at", None) or {}
                for pid in PROVIDERS_CATALOG:
                    key = self.settings.get_api_key(pid)
                    if key or pid in KEYLESS or pid in ("localllmapi", "opencode") or pid in custom_provs:
                        try:
                            models = fetch_remote_models(pid, key)
                            if models:
                                cache[pid] = models
                                stamps[pid] = time.time()
                        except Exception:
                            pass
                self._prefetched_provider_models = cache
                self._prefetched_at = stamps
                # The fetch just registered the providers' real capabilities
                # (vision included). Re-read the active model on the UI thread
                # so a stale "no vision" answer from startup is corrected.
                try:
                    self.call_from_thread(self._refresh_capabilities)
                except Exception:
                    pass
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

