import datetime
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static, TextArea

from ..agent.runner import AgentRunner
from ..agent.tools import AgentContext
from ..core.branding import (
    CMDAI_PARTS as _CMDAI_PARTS,
    CODE_PARTS as _CODE_PARTS,
    LOGO_HERO as _LOGO_HERO,
    get_hero_logo as _get_hero_logo,
    get_start_logo,
)
from ..core.capabilities import (
    ModelCapability,
    clean_model_name,
    cycle_order,
    forget_uncached_capabilities,
    get_model_capability,
    normalize_level,
)
from ..core import children
from ..core.close_hook import on_terminal_close
from ..core.engine import SimpleGGUFLoader
from ..core.freeze_watch import FreezeWatch
from ..core.providers import PROVIDERS_CATALOG, stream_chat_completion
from ..core.resource_limits import (
    build_summarization_payload,
    detect_conversation_language,
    estimate_model_memory,
    estimate_token_count,
    format_compacted_handoff,
    get_dynamic_context_limit,
    is_summarization_error_text,
    should_summarize,
)
from ..core.server import BackgroundHTTPServer
from ..core.sessions import SessionManager, transcript_from_messages
from ..core.settings import get_settings
from ..core.notifier import send_desktop_notification
from ..core.exporter import export_session_to_html
from ..core.releases import is_newer as _is_newer
from ..core.providers import TOOL_COMPLETE_PATTERNS, is_stream_tool_or_turn_complete
from .modals.actions import ActionMenuModal
from .modals.approval import EditInspectModal
from .modals.ask import AskModal
from .modals.commit import CommitModal
from .modals.context import ContextInspectorModal
from .modals.diff import DiffModal
from .modals.files import FilePickerModal
from .modals.plan import PlanModal
from .modals.help import COMMANDS_DOC, HelpModal, InfoModal
from .modals.models import ModelSelectModal
from .modals.thinking import ThinkingModal
from .modals.params import ParamsModal
from .modals.sessions import SessionsModal
from .modals.settings import LoaderModal, SettingsModal
from .modals.stats import StatsModal
from .modals.releases import ReleasesModal, UpdateNoticeModal
from .styles import SWIFT_CSS
from .widgets.history_window import HistoryWindow
from .widgets import (
    ApprovalBar,
    ApprovalDiffPreview,
    AssistantTurnCard,
    AutoExpandingInput,
    BottomStatusBar,
    ClickableMessage,
    HintRow,
    QueueBar,
    ThinkingBlock,
    TodoPreviewBar,
    ToolBlock,
    UserMessageCard,
    SessionTabsBar,
    SideChatPane,
    TimelineRail,
    TimelineDot,
    copy_text_to_clipboard,
)
from ..mcp.client import sanitize_name

# Logo lives in core/branding.py so the CLI can print it without Textual.
CMDAI_PARTS = _CMDAI_PARTS
CODE_PARTS = _CODE_PARTS
get_hero_logo = _get_hero_logo
LOGO_HERO = _LOGO_HERO

from .app_parts.commands_mixin import CommandsMixin
from .app_parts.sessions_mixin import SessionsMixin
from .app_parts.ui_mixin import UIMixin
from .app_parts.worker_mixin import WorkerMixin

from textual.screen import Screen
from textual.widget import Widget
from textual.widgets._tooltip import Tooltip
from textual.geometry import Offset

_orig_screen_handle_tooltip_timer = getattr(Screen, "_handle_tooltip_timer", None)
if _orig_screen_handle_tooltip_timer is not None:
    def _patched_screen_handle_tooltip_timer(self, widget: Widget) -> None:
        _orig_screen_handle_tooltip_timer(self, widget)
        try:
            tooltip = self.get_child_by_type(Tooltip)
            if tooltip.display:
                is_timeline = False
                for node in widget.ancestors_with_self:
                    if getattr(node, "id", None) == "chat-timeline-rail" or "timeline-dot" in getattr(node, "classes", set()):
                        is_timeline = True
                        break
                if is_timeline:
                    tooltip.add_class("-timeline-tooltip")
                    dot_y = widget.region.y if getattr(widget, "region", None) else self.app.mouse_position.y
                    tooltip.absolute_offset = Offset(3, dot_y)
                else:
                    tooltip.remove_class("-timeline-tooltip")
        except Exception:
            pass

    Screen._handle_tooltip_timer = _patched_screen_handle_tooltip_timer

_orig_screen_clear_tooltip = getattr(Screen, "_clear_tooltip", None)
if _orig_screen_clear_tooltip is not None:
    def _patched_screen_clear_tooltip(self) -> None:
        _orig_screen_clear_tooltip(self)
        try:
            tooltip = self.get_child_by_type(Tooltip)
            tooltip.remove_class("-timeline-tooltip")
        except Exception:
            pass

    Screen._clear_tooltip = _patched_screen_clear_tooltip


class ChatScroll(VerticalScroll):

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.last_arrangement = None
        self.history = HistoryWindow(self)
        self._laid_out_width = 0

    def on_mount(self) -> None:
        self.set_interval(HistoryWindow.PASS_INTERVAL, self.history.update)

    def on_resize(self, event: events.Resize) -> None:
        # Text wraps differently at a new width, so stored heights are void.
        if self._laid_out_width and event.size.width != self._laid_out_width:
            self.history.thaw_all()
        self._laid_out_width = event.size.width

    def arrange(self, size, optimal: bool = False):
        result = super().arrange(size, optimal)
        if not optimal:
            self.last_arrangement = result
        return result

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self.history.thaw_near()
        app = getattr(self, "app", None)
        if app is not None and hasattr(app, "_update_timeline_active_on_scroll"):
            app._update_timeline_active_on_scroll(self)

    def _scroll_target_y(self) -> float:
        try:
            t = getattr(self, "scroll_target_y", None)
            if t is not None:
                return float(t)
        except Exception:
            pass
        try:
            return float(self.scroll_y)
        except Exception:
            return 0.0

    def _is_at_bottom(self, target_y: Optional[float] = None) -> bool:
        try:
            y = float(target_y) if target_y is not None else self._scroll_target_y()
            return bool(y >= (float(self.max_scroll_y) - 2)) or bool(
                getattr(self, "is_vertical_scroll_end", False)
            )
        except Exception:
            return False

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        app = getattr(self, "app", None)
        if app is not None:
            app.auto_scroll_enabled = False
            app._last_user_scroll_time = time.time()
            app._timeline_nav_target_idx = None
        try:
            target = max(0.0, self._scroll_target_y() - 3)
            self.scroll_to(y=target, animate=False, immediate=True)
        except Exception:
            try:
                self.scroll_relative(y=-3, animate=False, immediate=True)
            except TypeError:
                self.scroll_relative(y=-3, animate=False)
        # Scrolling up is the moment the control is for: the newest messages
        # are now out of view, and nothing else showed it. The wheel-up handler
        # used to only switch off auto-scroll, so the control never appeared
        # for the most common way of scrolling.
        try:
            if app is not None:
                app._refresh_follow_hint(self)
        except Exception:
            pass
        event.prevent_default()
        event.stop()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        target: Optional[float] = None
        try:
            target = min(float(self.max_scroll_y), self._scroll_target_y() + 3)
            self.scroll_to(y=target, animate=False, immediate=True)
        except Exception:
            try:
                self.scroll_relative(y=3, animate=False, immediate=True)
            except TypeError:
                self.scroll_relative(y=3, animate=False)
        app = getattr(self, "app", None)
        if app is not None:
            app._timeline_nav_target_idx = None
            try:
                if self._is_at_bottom(target):
                    app._follow_chat_end(self)
                else:
                    # User is manually working back down: stay manual for a
                    # moment so streaming does not yank the view away.
                    app.auto_scroll_enabled = False
                    app._last_user_scroll_time = time.time()
                    try:
                        app._refresh_follow_hint(self)
                    except Exception:
                        pass
            except Exception:
                pass
        event.prevent_default()
        event.stop()


def _match_agents_to_calls(calls: List[Dict[str, Any]],
                           agents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Pair each <tool:subagent> call with the result it produced.

    Matched by role, first come first served, which is the same rule the live
    chat uses to hand a progress event to the marker that is still running. A
    call with no matching result gets an empty dict rather than a neighbour's
    report: showing the wrong subagent's output would be worse than none.
    """
    remaining = list(agents or [])
    paired: List[Dict[str, Any]] = []
    for call in (calls or []):
        role = str((call or {}).get("name") or (call or {}).get("role") or "").strip()
        match = {}
        for i, agent in enumerate(remaining):
            if str(agent.get("role", "")).strip() == role:
                match = agent
                del remaining[i]
                break
        paired.append(match)
    return paired




class CMDAICodeTUI(UIMixin, SessionsMixin, CommandsMixin, WorkerMixin, App):
    CSS = SWIFT_CSS
    HINTS_VISIBLE_ROWS: int = 5
    ENABLE_COMMAND_PALETTE = False

    SURFACE_COLORS = {
        "pure-black": "#000000",
        "github-dark": "#0d1117",
        "midnight": "#070b12",
        "charcoal": "#111317",
    }
    ACCENT_COLORS = {
        "blue": "#58a6ff",
        "cyan": "#39c5cf",
        "emerald": "#3fb950",
        "violet": "#bc8cff",
        "amber": "#d29922",
        "rose": "#f778ba",
    }

    SPINNER_FRAMES = ["⌬", "✻"]

    _FIXED_BINDINGS = [
        Binding("ctrl+c", "handle_interrupt", "Cancel/Interrupt", priority=True),
        Binding("escape", "handle_escape", "Cancel/Abort", priority=True),
        Binding("pageup", "scroll_chat_up", "Scroll chat up", show=False, priority=True),
        Binding("pagedown", "scroll_chat_down", "Scroll chat down", show=False, priority=True),
        Binding("home", "scroll_chat_top", "Scroll to chat start", show=False, priority=True),
        Binding("end", "scroll_chat_bottom", "Scroll to chat end", show=False, priority=True),
        Binding("shift+up", "scroll_chat_line_up", "Scroll line up", show=False, priority=True),
        Binding("shift+down", "scroll_chat_line_down", "Scroll line down", show=False, priority=True),
        Binding("ctrl+up", "scroll_chat_line_up", "Scroll line up", show=False, priority=True),
        Binding("ctrl+down", "scroll_chat_line_down", "Scroll line down", show=False, priority=True),
    ]

    BINDINGS = list(_FIXED_BINDINGS) + [
        Binding("ctrl+p", "command_palette", "Palette", show=False, priority=True),
        Binding("shift+tab", "cycle_mode", "Cycle Mode", show=True, priority=True),
        Binding("backtab", "cycle_mode", "Cycle Mode", show=False, priority=True),
        Binding("ctrl+t", "cycle_thinking", "Thinking", show=True, priority=True),
        Binding("alt+up", "edit_queued_prompt", "Edit Queued Prompt", show=False, priority=True),
        Binding("ctrl+o", "toggle_steps", "Fold Steps", show=False, priority=True),
        Binding("alt+t", "toggle_tools", "Toggle Tools", show=False, priority=True),
        Binding("ctrl+b", "send_to_background", "Send to Background", show=False, priority=True),
        Binding("ctrl+t", "open_teams_hub", "Teams & Cross-Team Messages", show=False, priority=True),
        Binding("alt+b", "open_background_tasks", "Background Tasks", show=False, priority=True),
        Binding("ctrl+backslash", "toggle_side_chat", "Side Chat", show=False, priority=True),
        Binding("alt+s", "toggle_side_chat", "Side Chat", show=False, priority=True),
        Binding("f2", "toggle_voice_dictation", "Voice Dictation", show=False, priority=True),
        Binding("f3", "open_sessions", "Sessions", show=False, priority=True),
        Binding("f4", "open_models", "Models", show=False, priority=True),
        Binding("ctrl+n", "new_session", "New Session", show=False, priority=True),
        Binding("f8", "open_usage", "Usage", show=False, priority=True),
        Binding("f10", "open_settings", "Settings", show=False, priority=True),
    ]

    # An agent question blocks the worker thread that asked it, so it needs a
    # ceiling. Long enough that reading a tool description and deciding is not
    # cut short, short enough that a lost modal surfaces as an error instead of
    # an app that never responds again.
    ASK_TIMEOUT = 180.0
    META_MARKERS = ["⌬", "✻"]
    THINKING_MARKERS = ["⌬", "✻"]
    # Solid blue palette: no pulsing or brightening on the input/meta spinner.
    META_SPIN_COLORS = ["#58a6ff"]
    _MENTION_SKIP_DIRS = {
        ".git", ".hg", ".svn", "__pycache__", "node_modules", "venv", ".venv",
        "env", "dist", "build", "target", ".mypy_cache", ".pytest_cache",
        ".ruff_cache", "models", "logs", "cache", ".freebuff",
    }


    def _drain_ui_bus(self) -> None:
        bus = getattr(self, "_ui_bus", None)
        if bus is not None:
            bus.drain()

    @property
    def is_generating(self) -> bool:
        curr_sid = str(getattr(self, "current_session_id", "") or "")
        return bool(curr_sid and curr_sid in getattr(self, "_active_generation_sessions", set()))


    @is_generating.setter
    def is_generating(self, val: bool) -> None:
        curr_sid = str(getattr(self, "current_session_id", "") or "")
        if not hasattr(self, "_active_generation_sessions"):
            self._active_generation_sessions = set()
        if val and curr_sid:
            self._active_generation_sessions.add(curr_sid)
        elif not val and curr_sid:
            self._active_generation_sessions.discard(curr_sid)


    def __init__(self, workdir: str = ".", resume_session: str = "", **kwargs):
        super().__init__(**kwargs)
        self.settings = get_settings()
        self.workdir = os.path.abspath(workdir)
        self._startup_resume_session: str = str(resume_session or "").strip()
        self._queue_send_now_sid: Optional[str] = None
        # Orchestrator phase drives which side (planner/coder) summarizes, owns
        # the context window and is resumed. Fresh sessions start in plan.
        self._orch_phase: str = "plan"
        self._active_plan_text: str = ""
        self._compacting: bool = False
        self._post_summary_prompt: str = ""
        try:
            os.chdir(self.workdir)
        except Exception:
            pass
        self.session_manager = SessionManager(project_dir=self.workdir)
        self.current_session_id: str = f"session_{int(time.time())}"
        self.session_title: str = ""
        self._session_named_by_model: bool = False
        self._open_session_ids: List[str] = [self.current_session_id]
        # What the chat showed, in order. `messages` alone cannot rebuild a
        # session: it is the model's view, holding raw tool feedback and no
        # record of the tool cards, so a replay from it loses every tool and
        # prints tool output as if the user had typed it.
        self._transcript: List[Dict[str, Any]] = []
        self._last_escape_time: float = 0.0
        self._loop_scheduler: Any = None
        self._loop_tick_timer: Any = None
        self._loop_esc_armed_at: float = 0.0
        self._loop_locked: bool = False

        self.current_provider: str = self.settings.config.get("default_provider", "openrouter")
        if self.current_provider in ("opencode_local", "local_opencode"):
            self.current_provider = "local_gguf"
        self.current_model_id: str = self.settings.config.get("default_model", "")
        if self.current_provider == "local_gguf" and (not self.current_model_id or self.current_model_id == "default"):
            from ..core.providers import fetch_remote_models
            local_models = fetch_remote_models("local_gguf")
            if local_models:
                coder_model = next((m["id"] for m in local_models if "coder" in m["id"].lower()), local_models[0]["id"])
                self.current_model_id = coder_model

        if not self.current_model_id:
            info = PROVIDERS_CATALOG.get(self.current_provider)
            self.current_model_id = info.default_models[0] if info and info.default_models else "default"

        self.agent_mode: str = self.settings.config.get("agent", {}).get("mode", "auto")
        init_cap = get_model_capability(self.current_model_id, self.current_provider)
        # Kept from the first read so Ctrl+T never re-probes the network.
        self._cap: Optional[ModelCapability] = init_cap
        self.thinking_level = ""
        if init_cap and init_cap.thinking:
            order = cycle_order(init_cap.levels)
            stored = normalize_level(
                self.settings.config.get("generation", {}).get("reasoning_level")
            )
            self.thinking_level = (
                stored if stored in order else (init_cap.default_level or order[0])
            )
        # Otherwise: detected as a model that does not reason, and the stored
        # level is deliberately left alone so switching back to a reasoning
        # model restores the choice.
        self._meta_spinner_idx: int = 0
        # Whether the user has put thinking into play on this model. The label
        # stays hidden until then: a model that *can* reason is not a statement
        # that it *is* reasoning.
        self._thinking_invoked: bool = False
        self._pending_approval_evt: Optional[threading.Event] = None
        self._pending_approval_res: Optional[List[str]] = None
        self._pending_approval_details: Optional[Dict[str, Any]] = None
        self._prompt_queues: Dict[str, List[str]] = {}
        self._meta_spinner_timer = None
        from .ui_bus import UIUpdateBus, TeamStateStore
        self._ui_bus = UIUpdateBus()
        self._team_state_store = TeamStateStore()
        self._ui_bus_timer = None
        self._ui_thread_id: int = threading.get_ident()

        self._last_user_activity: float = time.monotonic()
        self._is_sleeping: bool = False
        self._sleep_started_at: float = 0.0
        self._sleep_modal: Optional[Any] = None
        self._sleep_had_active_agent: bool = False
        self._sleep_paused_timers: List[Tuple[Any, Any]] = []
        self._input_health_timer = None
        self._idle_sleep_timer = None

        self.system_prompt: str = self._build_base_system_prompt()

        self.messages: List[Dict[str, Any]] = []
        self._turn_counter: int = 0
        self.in_chat_mode: bool = False
        self._active_generation_sessions: set = set()
        self.abort_requested: bool = False
        # Set while prompt hooks run for a message that is already on screen.
        self._submit_pending: Optional[object] = None
        # Set while /update's worker thread is pulling. Guards against a second
        # update racing the same working tree.
        self._update_running: bool = False
        self.auto_scroll_enabled: bool = True
        self._last_user_scroll_time: float = 0.0
        self._last_auto_scroll_time: float = 0.0
        self._follow_hint_visible: bool = False

        self._hint_matches: List[str] = []
        self._hint_sel: int = -1
        self._hint_input_id: Optional[str] = None
        self._hint_rows: Dict[str, List[HintRow]] = {}
        self._hint_top: int = 0
        # "command" for the slash dropdown, "file" for @mentions. They share
        # one list and one selection index, so completion has to know which
        # kind it is completing.
        self._hint_kind: str = "command"
        self._file_cache: List[str] = []
        self._file_cache_at: float = 0.0

        self.agent_ctx = AgentContext(workdir=self.workdir)
        self.agent_ctx.mode = self.agent_mode
        self.pinned_files: Dict[str, str] = {}
        self._last_modified_files: List[str] = []
        try:
            from ..mcp.client import MCPClient, sanitize_name
            self.mcp_client = MCPClient()
            # Writable, so /mcp can offer the Add form. The model has no
            # equivalent: it can use servers you approved and cannot
            # register new ones.
            self.mcp_client.add_server = self.mcp_client._write_server
        except Exception:
            self.mcp_client = None
        self.agent_runner = AgentRunner(
            ctx=self.agent_ctx,
            on_todo_updated=self._on_todo_updated,
            mcp_client=self.mcp_client,
            # Lets the runner attach images returned by MCP tools when the
            # loaded model can actually see them, and say so when it cannot.
            vision_capable=self._model_supports_vision,
            refresh_vision_capability=self._refresh_vision_capability,
        )
        self._current_assistant_card: Optional[AssistantTurnCard] = None

        self.gguf_loader = SimpleGGUFLoader()
        self.http_server: Optional[BackgroundHTTPServer] = None
        self._tunnel_proc: Optional[Any] = None
        self._share_procs: List[Any] = []
        self._remote_stream_buffer: str = ""

        self.stats = {
            "tokens_in": 0,
            "tokens_out": 0,
            "tok_per_sec": 0.0,
            "tools_run": 0,
        }


    def compose(self) -> ComposeResult:
        yield SessionTabsBar(id="session-tabs-bar")
        with Vertical(id="hero-view"):
            with Vertical(id="hero-card"):
                yield Static("", id="hero-logo")
                with Vertical(id="hero-input-box"):
                    yield VerticalScroll(id="hero-cmd-hints")
                    yield AutoExpandingInput(id="hero-prompt-input")
                    with Horizontal(id="hero-meta-bar"):
                        yield Static("", id="hero-meta-left", classes="meta-clickable")
                        yield Static("[dim #6e7681]·[/]", classes="meta-sep")
                        yield Static("", id="hero-meta-mode", classes="meta-clickable")
                        yield Static("[dim #6e7681]·[/]", id="hero-meta-thinking-sep", classes="meta-sep")
                        yield Static("", id="hero-meta-thinking", classes="meta-clickable")
                        yield Static("", id="hero-meta-spacer")
                        yield Static("[#8b949e]● voice[/]", id="hero-meta-mic", classes="meta-clickable")
                rel_work = os.path.basename(self.workdir) or self.workdir
                yield Static(f"[dim]{rel_work}[/dim]", id="hero-meta-right")
            yield Static("", id="hero-version")

        with Vertical(id="chat-view", classes="hidden"):
            with Horizontal(id="chat-workspace"):
                with Vertical(id="chat-main"):
                    yield TimelineRail(id="chat-timeline-rail")
                    yield ChatScroll(id="chat-scroll")
                    with Vertical(id="bottom-dock"):
                        # Scrolled up, there is something below you. It used to be
                        # a Polish sentence wedged into the meta row telling you to
                        # press End: "v nowe - End aby wrocic". Four words in a
                        # language the rest of the UI does not use, describing a
                        # single click that was not wired to anything.
                        #
                        # Its own row, on the right, above the input card rather than
                        # inside it: the card is gray and this sits on the black
                        # margin, where it cannot be mistaken for input chrome.
                        # Clicking it does what End did.
                        with Horizontal(id="jump-bar"):
                            yield Static("", id="jump-spacer")
                            yield Static("", id="jump-to-new")
                        with Vertical(id="input-card"):
                            yield TodoPreviewBar(id="todo-preview-bar")
                            yield ApprovalBar(id="approval-bar")
                            yield QueueBar(id="queue-bar")
                            yield VerticalScroll(id="cmd-hints")
                            yield Static("", id="loop-lock-banner")
                            yield AutoExpandingInput(id="prompt-input")
                            with Horizontal(id="input-meta-bar"):
                                yield Static("", id="input-meta-left", classes="meta-clickable")
                                yield Static("[dim #6e7681]·[/]", classes="meta-sep")
                                yield Static("", id="input-meta-mode", classes="meta-clickable")
                                yield Static("[dim #6e7681]·[/]", id="input-meta-thinking-sep", classes="meta-sep")
                                yield Static("", id="input-meta-thinking", classes="meta-clickable")
                                yield Static("", id="input-meta-spacer")
                                yield Static("[#8b949e]● voice[/]", id="input-meta-mic", classes="meta-clickable")
                        with Horizontal(id="chat-bottom-row"):
                            yield Static("", id="input-meta-right")
                            yield BottomStatusBar(workdir=self.workdir, id="bottom-status-bar")
                yield SideChatPane(id="side-chat-pane")


    def on_mount(self) -> None:
        from ..core.environment import warm_up
        warm_up()
        try:
            sys.stdout.write("\x1b]11;#000000\x07")
            sys.stdout.flush()
        except Exception:
            pass

        try:
            from ..browser import get_browser_engine
            eng = get_browser_engine()
            def _on_b_state(st: Dict[str, Any]) -> None:
                try:
                    self.call_from_thread(self._update_browser_meta_indicator, st)
                except Exception:
                    try:
                        self._update_browser_meta_indicator(st)
                    except Exception:
                        pass
            eng.add_listener(_on_b_state)
            self._update_browser_meta_indicator(eng.get_state())
        except Exception:
            pass

        try:
            import signal
            def _sigint_handler(s, f):
                try:
                    self.call_soon(self.action_handle_interrupt)
                except Exception:
                    try:
                        self.call_from_thread(self.action_handle_interrupt)
                    except Exception:
                        pass
            signal.signal(signal.SIGINT, _sigint_handler)
        except Exception:
            pass

        self._refresh_capabilities()
        self.apply_configured_keybinds()
        self._update_meta_bars()
        from .widgets.helpers import SPINNER_INTERVAL
        self._ui_thread_id = threading.get_ident()
        self._meta_spinner_timer = self.set_interval(SPINNER_INTERVAL, self._tick_meta_spinner)
        self._ui_bus_timer = self.set_interval(0.033, self._drain_ui_bus)
        self._input_health_timer = self.set_interval(5.0, self._check_input_health)
        self._idle_sleep_timer = self.set_interval(10.0, self._check_idle_sleep)
        self.set_interval(3.0, self._autosave_live_turns)
        if not self.is_headless:
            self._close_hook = on_terminal_close(self._save_before_close, self.exit)
            self._freeze_watch = FreezeWatch(Path.home() / ".cmdai" / "freeze.log")
            if self._freeze_watch.start():
                self.set_interval(1.0, self._beat_freeze_watch)
        try:
            self.screen_change_signal.subscribe(self, lambda _s: self._sync_modal_visibility())
        except Exception:
            pass

        self.agent_runner = AgentRunner(
            self.agent_ctx,
            on_tool_start=self._on_tool_start,
            on_tool_finish=self._on_tool_finish,
            on_todo_updated=self._on_todo_updated,
            ask_handler=self._handle_agent_ask,
            mcp_client=self.mcp_client,
            # These were dropped when the runner was rebuilt on mount, which
            # made every vision call report "model does not support images".
            vision_capable=self._model_supports_vision,
            refresh_vision_capability=self._refresh_vision_capability,
        )
        try:
            if self.mcp_client is not None:
                self.mcp_client.connect_autostart(getattr(self.settings, "base_dir", os.getcwd()))
        except Exception:
            pass

        from ..core import shell
        if not shell.find_bash():
            from ..core.releases import read_pending_notice
            if os.name == "nt" and read_pending_notice():
                # Just updated from a version that did not bring Bash along.
                threading.Thread(target=shell.install_bash, daemon=True, args=(
                    lambda text: self.call_from_thread(self.notify, text, title="Bash", timeout=8.0),)).start()
            else:
                self.notify(shell.MISSING_BASH, title="Bash", severity="warning", timeout=20, markup=False)

        hero_inp = self.query_one("#hero-prompt-input", AutoExpandingInput)
        self.set_focus(hero_inp)
        self._update_terminal_title()
        self.set_timer(0.6, self._maybe_show_update_notice)
        self.set_timer(3.0, self._maybe_auto_update_check)
        self.set_timer(1.5, self._maybe_warn_about_plain_keys)
        self._refresh_hero_version()
        self._refresh_hero_version_live()
        self._refresh_session_tabs()
        try:
            self.query_one("#side-chat-pane", SideChatPane).switch_session(self.current_session_id)
        except Exception:
            pass
        self.apply_appearance_settings()
        self.set_timer(0.8, self._prefetch_models_background)
        self.set_timer(1.2, self._start_automations)
        if getattr(self, "_startup_resume_session", ""):
            self.set_timer(0.15, self._apply_startup_resume)

    def _sync_modal_visibility(self) -> None:
        try:
            modals = [s for s in self.screen_stack if isinstance(s, ModalScreen)]
            for idx, m in enumerate(modals):
                is_top = idx == len(modals) - 1
                want_vis = "visible" if is_top else "hidden"
                if not is_top and getattr(m, "STAYS_VISIBLE", False):
                    continue  # A full-screen page remains behind its own pickers.
                if is_top:
                    if hasattr(m, "_stack_saved_bg"):
                        m.styles.background = m._stack_saved_bg
                        delattr(m, "_stack_saved_bg")
                else:
                    if not hasattr(m, "_stack_saved_bg"):
                        m._stack_saved_bg = m.styles.background
                    m.styles.background = Color(0, 0, 0, 0)
                for child in m.children:
                    if str(child.styles.visibility) != want_vis:
                        child.styles.visibility = want_vis
        except Exception:
            pass

    def push_screen(self, screen, callback=None, wait_for_dismiss: bool = False, *, mode: Optional[str] = None):
        if isinstance(screen, ModalScreen):
            # Textual re-renders every app-wide notification on the new
            # screen's toast rack. Clear them so no toast paints over the
            # modal header; fresh notifications are deferred by UIMixin.notify.
            try:
                self._notifications.clear()
            except Exception:
                pass
        res = super().push_screen(screen, callback=callback, wait_for_dismiss=wait_for_dismiss, mode=mode)
        self._sync_modal_visibility()
        self.call_after_refresh(self._sync_modal_visibility)
        return res

    def pop_screen(self):
        if len(getattr(self, "_screen_stack", ())) <= 1:
            return None
        res = super().pop_screen()
        self._sync_modal_visibility()
        self.call_after_refresh(self._sync_modal_visibility)
        self._flush_deferred_toasts()
        self._restore_live_view()
        return res


    def open_side_chat(self) -> None:
        """Open the right-hand Side Chat pane and focus its input."""
        try:
            hero = self.query_one("#hero-view")
            chat = self.query_one("#chat-view")
            if not hero.has_class("hidden"):
                hero.add_class("hidden")
            if chat.has_class("hidden"):
                chat.remove_class("hidden")
        except Exception:
            pass
        try:
            pane = self.query_one("#side-chat-pane", SideChatPane)
            pane.styles.display = "block"
            pane.refresh_meta()
            self.query_one("#side-prompt-input", AutoExpandingInput).focus()
        except Exception:
            pass

    def close_side_chat(self) -> None:
        """Hide the Side Chat pane (preserving its history) and focus main input."""
        try:
            pane = self.query_one("#side-chat-pane", SideChatPane)
            pane.styles.display = "none"
        except Exception:
            pass
        try:
            self.query_one("#prompt-input", AutoExpandingInput).focus()
        except Exception:
            pass

    def action_toggle_side_chat(self) -> None:
        """Toggle the Side Chat split pane (Alt+S or /side)."""
        try:
            pane = self.query_one("#side-chat-pane", SideChatPane)
            if pane.styles.display == "block":
                self.close_side_chat()
            else:
                self.open_side_chat()
        except Exception:
            pass

    def _beat_freeze_watch(self) -> None:
        if self._freeze_watch.beat():
            self.notify(f"The interface stalled. Details are in {self._freeze_watch.path}",
                        title="Freeze", severity="warning", timeout=10.0, markup=False)

    def on_unmount(self) -> None:
        watch = getattr(self, "_freeze_watch", None)
        if watch is not None:
            watch.stop()
        # The turns of other sessions first; the visible one is flushed below.
        self._autosave_live_turns(skip_current=True)
        self._flush_live_turn_to_session()
        try:
            self.abort_requested = True
        except Exception:
            pass
        try:
            if self._tunnel_proc is not None and self._tunnel_proc.poll() is None:
                self._tunnel_proc.terminate()
        except Exception:
            pass
        try:
            if self.http_server is not None:
                self.http_server.revoke_remote()
        except Exception:
            pass
        # The session is on disk by now: stop the helpers, and do not let a
        # stuck thread keep the app alive.
        children.kill_all()
        if not self.is_headless:
            leave = threading.Timer(5.0, os._exit, (0,))
            leave.daemon = True
            leave.start()

    # --- Remote Rust Web UI & Cloudflare Tunnel Hooks ---
    def submit_remote_prompt(self, prompt: str) -> None:
        text = (prompt or "").strip()
        if not text:
            return
        self._handle_submit(text, from_hero=(not self.in_chat_mode))

    def stop_remote_generation(self) -> None:
        try:
            self.abort_requested = True
            if hasattr(self, "action_interrupt"):
                self.action_interrupt()
        except Exception:
            pass

    def set_remote_mode(self, mode: str) -> None:
        normalized = "code" if mode == "chat" else mode
        if normalized in ("auto", "plan", "code"):
            self._cmd_mode(normalized)

    def select_remote_model(self, provider_id: str, model_id: str) -> None:
        self._on_model_selected((provider_id, model_id))

    def select_remote_session(self, session_id: str) -> None:
        if hasattr(self, "_on_session_selected"):
            self._on_session_selected(session_id)

    def new_remote_session(self) -> None:
        self._cmd_new("")

    @on(ApprovalBar.ActionSelected)
    def on_approval_action_selected(self, msg: ApprovalBar.ActionSelected) -> None:
        super().on_approval_action_selected(msg)

    def _get_prompt_queue(self, session_id: Optional[str] = None) -> List[str]:
        if not hasattr(self, "_prompt_queues") or not isinstance(self._prompt_queues, dict):
            self._prompt_queues = {}
        key = str(session_id or getattr(self, "current_session_id", "") or "__default__")
        return self._prompt_queues.setdefault(key, [])

    def _refresh_queue_bar(self) -> None:
        try:
            bar = self.query_one("#queue-bar", QueueBar)
            bar.update_queue(self._get_prompt_queue())
            if hasattr(self, "_sync_dock_bar_visibility"):
                self._sync_dock_bar_visibility()
        except Exception:
            pass

    @staticmethod
    def _is_command_prompt(prompt: str) -> bool:
        text = str(prompt or "").lstrip()
        return text.startswith(("!", "$ ", "/cmd ", "/run ", "/"))

    def _queue_worker_sid(self) -> str:
        """Session id the queue should use; the active worker's if known."""
        sid = str(getattr(self, "current_session_id", "") or "")
        active = getattr(self, "_active_generation_data", None)
        if isinstance(active, dict) and active:
            if sid in active:
                return sid
            if len(active) == 1:
                return str(next(iter(active)))
        return sid

    def _drain_prompt_queue(self, expected_sid: Optional[str] = None) -> bool:
        """Start the first queued prompt.

        The post-turn edit approval does NOT block the queue: the user keeps
        Approve/Remove on screen, while the queued prompt starts like a
        manually typed message. A tool call waiting for approval, a running
        generation and compaction do block it.
        """
        curr_sid = str(getattr(self, "current_session_id", "") or "")
        if expected_sid is not None and str(expected_sid) != curr_sid:
            return False
        if self.is_generating or getattr(self, "_submit_pending", None) is not None:
            return False
        if getattr(self, "_compacting", False):
            return False
        if getattr(self, "_pending_approval_evt", None) is not None:
            return False
        q = self._get_prompt_queue(curr_sid)
        if not q:
            self._refresh_queue_bar()
            return False
        next_prompt = q.pop(0)
        self._refresh_queue_bar()
        self._handle_submit(next_prompt, from_hero=False)
        started = self.is_generating or getattr(self, "_submit_pending", None) is not None
        if not started and not self._is_command_prompt(next_prompt):
            # A hook/compaction race stopped the submit; never lose the prompt.
            if next_prompt not in q:
                q.insert(0, next_prompt)
            self._refresh_queue_bar()
            self._feedback(
                "Queued prompt did not start; it stays in the queue.",
                title="Queue",
                severity="warning",
            )
            return False
        return True

    def _send_queued_now(self) -> None:
        sid = str(getattr(self, "current_session_id", "") or "")
        if not self._get_prompt_queue(sid):
            return
        if getattr(self, "_pending_approval_evt", None) is not None:
            self.notify(
                "A tool call is waiting for Approve/Remove; the prompt stays queued.",
                title="Queue",
                severity="warning",
            )
            return
        if getattr(self, "_compacting", False):
            self.notify(
                "Summarizing is in progress; the prompt will be sent afterwards.",
                title="Queue",
                severity="warning",
            )
            return
        if self.is_generating:
            worker_sid = self._queue_worker_sid() or sid
            self._queue_send_now_sid = worker_sid
            self.notify("Stopping the current turn…", title="Queue", timeout=1.5)
            self.action_handle_interrupt()
            timer = getattr(self, "set_timer", None)
            if callable(timer):
                timer(3.0, lambda: self._retry_queue_send(worker_sid))
            return
        if self._drain_prompt_queue(sid):
            self.notify("Queued prompt sent.", title="Queue", timeout=1.5)
        else:
            self.notify(
                "Queued prompt is waiting for the current operation to finish.",
                title="Queue",
                severity="warning",
            )

    def _retry_queue_send(self, expected_sid: str, attempt: int = 0) -> None:
        """Watchdog for Send-while-generating: drain if the finish hook missed."""
        if getattr(self, "_queue_send_now_sid", None) != expected_sid:
            return
        if str(getattr(self, "current_session_id", "") or "") != expected_sid:
            return
        if self.is_generating:
            if attempt < 3:
                timer = getattr(self, "set_timer", None)
                if callable(timer):
                    timer(2.0, lambda: self._retry_queue_send(expected_sid, attempt + 1))
            return
        self._queue_send_now_sid = None
        self._drain_prompt_queue(expected_sid)

    def _drain_queue_after_turn(self, expected_sid: str, attempt: int = 0) -> None:
        """Drain after a turn, retrying briefly while the app settles."""
        if self.is_generating or getattr(self, "_compacting", False):
            if attempt < 6:
                timer = getattr(self, "set_timer", None)
                if callable(timer):
                    timer(0.15, lambda: self._drain_queue_after_turn(expected_sid, attempt + 1))
            return
        self._drain_prompt_queue(expected_sid)

    @on(QueueBar.ActionSelected)
    def on_queue_action_selected(self, msg: QueueBar.ActionSelected) -> None:
        q = self._get_prompt_queue()
        if msg.action == "send":
            self._send_queued_now()
        elif msg.action == "remove":
            self._queue_send_now_sid = None
            if q:
                q.pop(0)
            self._refresh_queue_bar()
        elif msg.action == "edit":
            self._queue_send_now_sid = None
            self.action_edit_queued_prompt()

    def action_edit_queued_prompt(self) -> None:
        q = self._get_prompt_queue()
        if not q:
            return
        self._queue_send_now_sid = None
        item = q.pop(0)
        self._refresh_queue_bar()
        try:
            sel = "#prompt-input" if getattr(self, "in_chat_mode", False) else "#hero-prompt-input"
            inp = self.query_one(sel, AutoExpandingInput)
            inp.text = item
            inp.focus()
        except Exception:
            try:
                inp = self.query_one("#prompt-input", AutoExpandingInput)
                inp.text = item
                inp.focus()
            except Exception:
                pass

    def apply_configured_keybinds(self) -> None:
        """Rebuild active App bindings from _FIXED_BINDINGS + config['keybinds']."""
        from textual.binding import BindingsMap
        from ..core.keybinds import KEYBIND_SPEC_MAP, get_effective_keybinds

        bindings = list(self._FIXED_BINDINGS)
        effective = get_effective_keybinds(self.settings)
        for kb_id, key_str in effective.items():
            spec = KEYBIND_SPEC_MAP.get(kb_id)
            if not spec or not key_str or key_str == "none":
                continue
            bindings.append(
                Binding(
                    key_str,
                    spec["action"],
                    spec["label"],
                    show=bool(spec.get("show", False)),
                    priority=True,
                )
            )
            if key_str == "shift+tab":
                bindings.append(
                    Binding(
                        "backtab",
                        spec["action"],
                        spec["label"],
                        show=False,
                        priority=True,
                    )
                )
        self._bindings = BindingsMap(bindings)
        try:
            self.refresh_bindings()
        except Exception:
            pass

    def check_action(self, action: str, parameters: Tuple[Any, ...]) -> Optional[bool]:
        """Let active modals receive configurable keys unobstructed."""
        try:
            from ..core.keybinds import KEYBIND_SPECS
            configurable_actions = {spec["action"] for spec in KEYBIND_SPECS}
            if action in configurable_actions and isinstance(self.screen, ModalScreen):
                return False
        except Exception:
            pass
        return True

    def is_keybind_key(self, kb_id: str, key_name: str) -> bool:
        """Return True if key_name matches the currently configured keybind."""
        from ..core.keybinds import get_effective_keybinds, normalize_key_name

        norm = normalize_key_name(key_name)
        bound = get_effective_keybinds(self.settings).get(kb_id, "none")
        if bound == "none":
            return False
        return norm == bound

    def _refresh_hero_logo(self) -> None:
        """Draw the start-screen logo picked in the settings, if it fits."""
        ui = self.settings.config.get("ui") or {}
        logo, rows = get_start_logo(str(ui.get("start_logo") or "classic"), *self.size)
        for screen in self.screen_stack:  # settings may be open on top of it
            for widget in screen.query("#hero-logo").results(Static):
                widget.display = bool(logo)
                widget.update(logo)
                # The input box starts at the middle, or lower if the logo needs it.
                gap = 2 if rows else 0
                widget.styles.margin = (0, 0, gap, 0)
                top = self.size.height // 2 - 1 - rows - gap
                screen.query_one("#hero-card").styles.margin = (max(0, top), 1, 0, 1)

    def on_resize(self, event: events.Resize) -> None:
        self._refresh_hero_logo()

    def apply_appearance_settings(self) -> None:
        """Apply live UI appearance preferences from config['ui']."""
        ui = (self.settings.config.get("ui") or {}) if hasattr(self, "settings") else {}
        if not isinstance(ui, dict):
            ui = {}

        surface_key = str(ui.get("surface", "pure-black") or "pure-black").lower()
        surface_hex = self.SURFACE_COLORS.get(surface_key, "#000000")
        accent_key = str(ui.get("accent", "blue") or "blue").lower()
        accent_hex = self.ACCENT_COLORS.get(accent_key, "#58a6ff")

        try:
            self.screen.styles.background = surface_hex
        except Exception:
            pass
        for wid in ("#hero-view", "#chat-view", "#chat-scroll", "#chat-timeline-rail"):
            try:
                self.query_one(wid).styles.background = surface_hex
            except Exception:
                pass

        for wid in ("#hero-meta-left", "#input-meta-left"):
            try:
                self.query_one(wid).styles.color = accent_hex
            except Exception:
                pass

        self._refresh_hero_logo()

        try:
            self.query_one("#hero-version", Static).display = bool(ui.get("show_hero_version", True))
        except Exception:
            pass

        try:
            self.query_one("#chat-timeline-rail").display = bool(ui.get("timeline_rail", True))
        except Exception:
            pass

        try:
            cs = self.query_one("#chat-scroll", ChatScroll)
            cs.styles.scrollbar_size_vertical = 1 if bool(ui.get("chat_scrollbar", False)) else 0
            density = str(ui.get("chat_density", "comfortable") or "comfortable").lower()
            pad_map = {"compact": (0, 1), "comfortable": (1, 3), "spacious": (2, 5)}
            v, h = pad_map.get(density, (1, 3))
            # No top padding: the first row of the chat sits directly under the
            # session tabs. The card/body supply their own spacing, so an extra
            # top inset here read as a second margin. The bottom inset stays.
            cs.styles.padding = (0, h, v, h)
        except Exception:
            pass

        tabs_mode = str(ui.get("session_tabs", "auto") or "auto").lower()
        try:
            tabs_bar = self.query_one("#session-tabs-bar", SessionTabsBar)
            if tabs_mode == "off":
                tabs_bar.add_class("hidden")
            elif tabs_mode == "always":
                tabs_bar.remove_class("hidden")
            elif hasattr(self, "_refresh_session_tabs"):
                self._refresh_session_tabs()
        except Exception:
            pass

    def action_help_quit(self) -> None:
        """Prevent Textual's built-in double Ctrl+C quit from closing the app."""
        self.action_handle_interrupt()

    def action_command_palette(self) -> None:
        self._cmd_help("")

    def action_open_background_tasks(self) -> None:
        self._cmd_background_tasks("")

    def action_open_models(self) -> None:
        self._cmd_models("")

    def action_open_sessions(self) -> None:
        self._cmd_sessions("")

    def action_new_session(self) -> None:
        self._cmd_new("")

    def action_open_settings(self) -> None:
        self._cmd_settings("")

    def action_open_usage(self) -> None:
        self._cmd_usage("")

    def _apply_startup_resume(self) -> None:
        target = str(getattr(self, "_startup_resume_session", "") or "").strip()
        if not target:
            return
        self._startup_resume_session = ""
        try:
            sessions = self.session_manager.list_sessions(current_dir=self.workdir)
        except Exception:
            sessions = []
        if not sessions:
            self.notify("No saved sessions found to resume in this workspace.", title="Resume", severity="warning", timeout=3.5)
            return
        chosen_id = ""
        if target == "__latest__":
            chosen_id = str(sessions[0].get("id") or "")
        else:
            t_low = target.lower()
            exact = next((s for s in sessions if str(s.get("id") or "").lower() == t_low), None)
            if exact:
                chosen_id = str(exact.get("id") or "")
            else:
                pref = next((s for s in sessions if str(s.get("id") or "").lower().startswith(t_low)), None)
                if pref:
                    chosen_id = str(pref.get("id") or "")
                else:
                    sub = next(
                        (s for s in sessions if t_low in str(s.get("id") or "").lower() or t_low in str(s.get("title") or "").lower()),
                        None,
                    )
                    if sub:
                        chosen_id = str(sub.get("id") or "")
        if not chosen_id:
            self.notify(f"Session matching '{target}' was not found.", title="Resume", severity="warning", timeout=3.5)
            return
        self._on_session_selected(chosen_id)

    @on(TimelineRail.TurnSelected)
    def on_timeline_turn_selected(self, msg: TimelineRail.TurnSelected) -> None:
        super().on_timeline_turn_selected(msg)

    @on(TimelineRail.ScrollRequested)
    def on_timeline_scroll_requested(self, msg: TimelineRail.ScrollRequested) -> None:
        super().on_timeline_scroll_requested(msg)

    @on(SessionTabsBar.TabSelected)
    def on_session_tab_selected(self, msg: SessionTabsBar.TabSelected) -> None:
        super().on_session_tab_selected(msg)

    @on(SessionTabsBar.TabClosed)
    def on_session_tab_closed(self, msg: SessionTabsBar.TabClosed) -> None:
        super().on_session_tab_closed(msg)

    @on(SessionTabsBar.NewTabRequested)
    def on_session_new_tab_requested(self, msg: SessionTabsBar.NewTabRequested) -> None:
        super().on_session_new_tab_requested(msg)

    @on(events.Click, "#input-meta-left")
    @on(events.Click, "#hero-meta-left")
    def on_model_clicked(self, event: events.Click) -> None:
        super().on_model_clicked(event)

    @on(events.Click, "#input-meta-mode")
    @on(events.Click, "#hero-meta-mode")
    def on_mode_clicked(self, event: events.Click) -> None:
        super().on_mode_clicked(event)

    @on(events.Click, "#input-meta-thinking")
    @on(events.Click, "#hero-meta-thinking")
    def on_thinking_clicked(self, event: events.Click) -> None:
        super().on_thinking_clicked(event)

    @on(events.Click, "#input-meta-browser")
    @on(events.Click, "#hero-meta-browser")
    def on_browser_meta_clicked(self, event: events.Click) -> None:
        event.stop()
        try:
            from ..browser import open_live_browser_viewer
            url = open_live_browser_viewer()
            self.notify(f"Opened Live Browser Viewer: {url}", title="Browser", timeout=3.0)
        except Exception as exc:
            self.notify(f"Browser viewer error: {exc}", title="Browser", severity="error", timeout=4.0)

    def _update_browser_meta_indicator(self, state_dict: Optional[Dict[str, Any]] = None) -> None:
        running = bool((state_dict or {}).get("running", False))
        lbl = "[#3fb950]●[/] [b #e6edf3]browser[/] [dim]· click to open[/]" if running else ""
        for wid, sep_id in (
            ("#hero-meta-browser", "#hero-meta-browser-sep"),
            ("#input-meta-browser", "#input-meta-browser-sep"),
        ):
            try:
                w = self.query_one(wid, Static)
                sep = self.query_one(sep_id, Static)
                if running:
                    w.update(lbl)
                    w.remove_class("hidden")
                    sep.remove_class("hidden")
                else:
                    w.add_class("hidden")
                    sep.add_class("hidden")
            except Exception:
                pass

    @on(events.Click, "#hero-version")
    def on_hero_version_clicked(self, event: events.Click) -> None:
        if str(getattr(self, "_pending_update_badge", "") or "").strip():
            event.stop()
            self._cmd_update("")

    @on(events.Click, "#input-meta-mic")
    @on(events.Click, "#hero-meta-mic")
    def on_mic_clicked(self, event: events.Click) -> None:
        event.stop()
        self.action_toggle_voice_dictation()

    @on(events.Click, "#hero-view")
    @on(events.Click, "#hero-card")
    @on(events.Click, "#hero-input-box")
    def _on_hero_area_click(self, event: events.Click) -> None:
        super()._on_hero_area_click(event)

    @on(events.Click, "#bottom-dock")
    @on(events.Click, "#jump-to-new")
    def _on_jump_to_new(self, event: events.Click) -> None:
        super()._on_jump_to_new(event)

    @on(events.Click, "#input-card")
    def _on_chat_area_click(self, event: events.Click) -> None:
        super()._on_chat_area_click(event)

    @on(AutoExpandingInput.Submitted, "#hero-prompt-input")
    def on_hero_input_submitted(self, event: AutoExpandingInput.Submitted) -> None:
        super().on_hero_input_submitted(event)

    @on(AutoExpandingInput.Submitted, "#prompt-input")
    def on_chat_input_submitted(self, event: AutoExpandingInput.Submitted) -> None:
        super().on_chat_input_submitted(event)

    @on(TextArea.Changed, "#hero-prompt-input")
    @on(TextArea.Changed, "#prompt-input")
    def on_input_changed(self, event: TextArea.Changed) -> None:
        self._touch_user_activity()
        super().on_input_changed(event)

    # ── Input Health Watchdog & Idle Sleep Mode ──────────────────────────────

    def _touch_user_activity(self) -> None:
        self._last_user_activity = time.monotonic()

    def on_key(self, event: events.Key) -> None:
        self._touch_user_activity()
        super().on_key(event)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._touch_user_activity()

    def on_click(self, event: events.Click) -> None:
        self._touch_user_activity()

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self._touch_user_activity()
        super().on_mouse_scroll_up(event)

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self._touch_user_activity()
        super().on_mouse_scroll_down(event)

    def on_paste(self, event: events.Paste) -> None:
        self._touch_user_activity()
        super().on_paste(event)

    def on_app_focus(self, event: events.AppFocus) -> None:
        self._touch_user_activity()
        try:
            from .input_health import reassert_terminal_modes
            reassert_terminal_modes(self)
        except Exception:
            pass

    def _check_input_health(self) -> None:
        try:
            from .input_health import ensure_event_monitor_alive, ensure_windows_console_input_mode
            ensure_windows_console_input_mode()
            ensure_event_monitor_alive(self)
        except Exception:
            pass

    def _refresh_idle_sleep_config(self) -> None:
        self._touch_user_activity()

    def _idle_sleep_settings(self) -> Tuple[bool, int, bool]:
        sdict = (self.settings.config.get("settings") or {}) if hasattr(self, "settings") else {}
        enabled = bool(sdict.get("idle_sleep_enabled", True))
        try:
            minutes = max(1, int(sdict.get("idle_sleep_minutes", 15) or 15))
        except Exception:
            minutes = 15
        wake_on_finish = bool(sdict.get("idle_sleep_wake_on_finish", True))
        return enabled, minutes, wake_on_finish

    def _check_idle_sleep(self) -> None:
        enabled, minutes, wake_on_finish = self._idle_sleep_settings()

        if getattr(self, "_is_sleeping", False):
            if getattr(self, "_sleep_had_active_agent", False) and not self.is_generating:
                self._sleep_had_active_agent = False
                modal = getattr(self, "_sleep_modal", None)
                if wake_on_finish:
                    if modal is not None:
                        try:
                            modal.dismiss(None)
                        except Exception:
                            self._wake_from_idle_sleep()
                    else:
                        self._wake_from_idle_sleep()
                elif modal is not None:
                    try:
                        modal.mark_agent_finished()
                    except Exception:
                        pass
            return

        if not enabled:
            return

        elapsed = time.monotonic() - float(getattr(self, "_last_user_activity", time.monotonic()))
        if elapsed >= (minutes * 60):
            self._enter_idle_sleep(manual=False)

    def _enter_idle_sleep(self, manual: bool = False) -> None:
        if getattr(self, "_is_sleeping", False):
            return
        if not manual:
            enabled, _, _ = self._idle_sleep_settings()
            if not enabled:
                return
            if getattr(self, "_pending_approval_evt", None) is not None:
                return
            try:
                if any(isinstance(s, AskModal) for s in (getattr(self, "screen_stack", []) or [])):
                    return
            except Exception:
                pass

        self._is_sleeping = True
        self._sleep_started_at = time.monotonic()
        self._sleep_had_active_agent = bool(self.is_generating)

        for t_attr in ("_meta_spinner_timer", "_ui_bus_timer"):
            t = getattr(self, t_attr, None)
            if t is not None:
                try:
                    t.pause()
                except Exception:
                    pass
        self._pause_local_widget_timers()
        bus = getattr(self, "_ui_bus", None)
        if bus is not None:
            try:
                bus.set_paused(True)
            except Exception:
                pass

        try:
            from .modals.idle_sleep import IdleSleepModal
            modal = IdleSleepModal(started_at=self._sleep_started_at)
            self._sleep_modal = modal
            self.push_screen(modal, self._wake_from_idle_sleep)
        except Exception:
            self._wake_from_idle_sleep()

    def _wake_from_idle_sleep(self, _res: Any = None) -> None:
        if not getattr(self, "_is_sleeping", False):
            return
        self._is_sleeping = False
        self._sleep_modal = None
        self._sleep_had_active_agent = False
        self._touch_user_activity()

        try:
            from .input_health import reassert_terminal_modes
            reassert_terminal_modes(self)
        except Exception:
            pass

        bus = getattr(self, "_ui_bus", None)
        if bus is not None:
            try:
                bus.set_paused(False)
            except Exception:
                pass
        for t_attr in ("_ui_bus_timer", "_meta_spinner_timer"):
            t = getattr(self, t_attr, None)
            if t is not None:
                try:
                    t.resume()
                except Exception:
                    pass
        self._resume_local_widget_timers()

        try:
            self._drain_ui_bus()
        except Exception:
            pass
        try:
            self._sync_subagent_bg_hints()
        except Exception:
            pass
        try:
            self._restore_live_view()
        except Exception:
            pass
        try:
            sel = "#prompt-input" if getattr(self, "in_chat_mode", False) else "#hero-prompt-input"
            inp = self.query_one(sel, AutoExpandingInput)
            self.set_focus(inp)
        except Exception:
            pass

    def _pause_local_widget_timers(self) -> None:
        paused: List[Tuple[Any, Any]] = []
        try:
            from .widgets.thinking_block import LoadingBlock
            widget_specs = (
                (ToolBlock, "_spinner_timer"),
                (AssistantTurnCard, "_spinner_timer"),
                (ThinkingBlock, "_timer"),
                (LoadingBlock, "_timer"),
                (BottomStatusBar, "_anim_timer"),
            )
            for cls, attr in widget_specs:
                try:
                    for w in self.query(cls):
                        t = getattr(w, attr, None)
                        if t is not None:
                            try:
                                t.pause()
                                paused.append((w, t))
                            except Exception:
                                pass
                except Exception:
                    pass
        except Exception:
            pass
        self._sleep_paused_timers = paused

    def _resume_local_widget_timers(self) -> None:
        paused = list(getattr(self, "_sleep_paused_timers", []) or [])
        self._sleep_paused_timers = []
        for w, t in paused:
            try:
                if not getattr(w, "is_mounted", True):
                    continue
                if isinstance(w, ToolBlock) and not getattr(w, "tool_running", False):
                    continue
                t.resume()
                if isinstance(w, ToolBlock):
                    w.update_header()
            except Exception:
                pass

    def _sync_subagent_bg_hints(self) -> None:
        try:
            running_subs = [
                b for b in self.query(ToolBlock)
                if getattr(b, "tool_running", False)
                and not getattr(b, "is_backgrounded", False)
                and (bool(getattr(b, "subagent_role", "")) or (getattr(b, "tool_name", "") or "").lower() in ("subagent", "task"))
            ]
            for idx, b in enumerate(running_subs):
                hint_w = getattr(b, "bg_hint_widget", None)
                if hint_w is None:
                    continue
                if idx < len(running_subs) - 1:
                    hint_w.styles.display = "none"
        except Exception:
            pass



