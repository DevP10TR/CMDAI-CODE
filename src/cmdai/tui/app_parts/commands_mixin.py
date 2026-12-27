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
from ...core.path_utils import normalize_separators, to_posix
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
from ..modals.prompts import SystemPromptModal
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



class CommandsMixin:
    """Mixin for CMDAICodeTUI."""

    def _cmd_background_tasks(self, arg: str = "") -> None:
        from ..modals.background_tasks import BackgroundTasksModal
        self.push_screen(BackgroundTasksModal())


    def _handle_submit(self, prompt: str, from_hero: bool = False) -> None:
        prompt = prompt.strip()
        if not prompt:
            return

        # `@path` is the explicit way to put a file in context. Ordinary
        # prose that happens to look like a filename is left alone.
        self._pin_mentions(prompt)

        if prompt.startswith("!") or prompt.startswith("$ ") or prompt.startswith("/cmd ") or prompt.startswith("/run "):
            if prompt.startswith("!"):
                cmd = prompt[1:].strip()
            elif prompt.startswith("$ "):
                cmd = prompt[2:].strip()
            elif prompt.startswith("/cmd "):
                cmd = prompt[5:].strip()
            else:
                cmd = prompt[5:].strip()
            self._hide_hints()
            self.execute_terminal_command(cmd)
            return

        if prompt.startswith("/"):
            self._hide_hints()
            if self._dispatch_command(prompt):
                return

        if self.is_generating or getattr(self, "_submit_pending", None) is not None:
            self._hide_hints()
            queue = self._get_prompt_queue()
            if self.is_generating and self.abort_requested:
                # The current turn is already being stopped, so this is the next
                # message. Older queued prompts keep waiting for the user.
                queue.insert(0, prompt)
                self._queue_send_now_sid = self._queue_worker_sid()
            else:
                queue.append(prompt)
            self._refresh_queue_bar()
            return

        if getattr(self, "_compacting", False):
            self._hide_hints()
            self._post_summary_prompt = prompt
            self.notify(
                "Summarizing in progress — your message will be put back in the input.",
                title="Summarize",
                severity="warning",
                timeout=3.0,
            )
            return

        self._hide_hints()
        if from_hero or not self.in_chat_mode:
            self._switch_to_chat()

        now_ts = time.time()
        now_str = time.strftime("%H:%M", time.localtime(now_ts))
        try:
            chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
            self._turn_counter += 1
            user_msg = UserMessageCard(prompt, turn_id=self._turn_counter, time_str=now_str, timestamp=now_ts)
            chat_scroll.mount(user_msg)
            chat_scroll.scroll_end(animate=False)
        except Exception:
            pass

        pending_imgs = list(getattr(self, "_pending_user_images", None) or [])
        self._pending_user_images = []

        # Hooks are external programs and may take seconds. The message is
        # already on screen; they run off the UI thread and the turn follows.
        try:
            from ...core.custom_extensions import load_hooks
            has_hooks = bool(load_hooks(self.workdir).get("UserPromptSubmit"))
        except Exception:
            has_hooks = False
        if not has_hooks:
            self._begin_user_turn(prompt, "", pending_imgs, now_str, now_ts)
            return

        token = object()
        self._submit_pending = token
        sid, turn_id, workdir = self.current_session_id, self._turn_counter, self.workdir

        def _done(res: Dict[str, Any]) -> None:
            if self._submit_pending is not token:
                return
            self._submit_pending = None
            if self.current_session_id != sid:
                # The user moved to another session: keep the message there.
                self._get_prompt_queue(sid).insert(0, prompt)
                self.notify("Message kept in the queue of the previous session.", title="Queue")
                return
            if res.get("blocked"):
                self._take_back_user_message(prompt, turn_id)
                self._feedback(
                    res.get("reason") or "Prompt blocked by UserPromptSubmit hook.",
                    title="Hook",
                    severity="warning",
                )
                return
            self._begin_user_turn(prompt, str(res.get("context") or ""), pending_imgs, now_str, now_ts)

        def _run() -> None:
            res: Dict[str, Any] = {}
            try:
                from ...core.custom_extensions import run_user_prompt_hooks
                res = run_user_prompt_hooks(workdir, prompt) or {}
            except Exception:
                pass
            try:
                self.call_from_thread(_done, res)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True, name="cmdai-prompt-hooks").start()


    def _take_back_user_message(self, prompt: str, turn_id: int) -> None:
        """Undo a message that never started a turn and return its text."""
        try:
            for child in list(self.query_one("#chat-scroll", VerticalScroll).children):
                if isinstance(child, UserMessageCard) and getattr(child, "turn_id", -1) == turn_id:
                    child._pruning = True
                    child.remove()
        except Exception:
            pass
        if self._turn_counter == turn_id:
            self._turn_counter -= 1
        try:
            inp = self.query_one("#prompt-input", AutoExpandingInput)
            # Never overwrite something typed in the meantime.
            inp.text = f"{prompt}\n{inp.text}" if inp.text.strip() else prompt
            inp._update_auto_height()
        except Exception:
            self._get_prompt_queue().insert(0, prompt)
            self._refresh_queue_bar()


    def _begin_user_turn(
        self,
        prompt: str,
        hook_context: str,
        pending_imgs: List[str],
        now_str: str,
        now_ts: float,
    ) -> None:
        """Record a message that is already on screen and start the answer."""
        if pending_imgs and self.current_provider == "local_gguf":
            from ...core.model_paths import resolve_model_file
            from ...core.model_worker import find_matching_mmproj
            mpath = resolve_model_file(self.current_model_id)
            if not mpath or not find_matching_mmproj(mpath):
                self.notify(
                    "No matching mmproj*.gguf found for this local_gguf model; place its mmproj in models/ or use an API vision model.",
                    title="Images",
                    severity="warning",
                    timeout=4.0,
                )

        model_prompt = prompt
        if hook_context:
            model_prompt = f"{prompt}\n\n[USER PROMPT HOOK CONTEXT]\n{hook_context}"
        if re.search(r"(?:^|\s)#side\b", prompt, re.IGNORECASE):
            try:
                side_pane = self.query_one("#side-chat-pane")
                if hasattr(side_pane, "format_transcript_for_main"):
                    side_ctx = side_pane.format_transcript_for_main()
                    if side_ctx:
                        model_prompt = f"{model_prompt}\n\n{side_ctx}"
            except Exception:
                pass

        user_entry: Dict[str, Any] = {"role": "user", "content": model_prompt, "turn_id": self._turn_counter, "time": now_str, "timestamp": now_ts}
        if pending_imgs:
            user_entry["images"] = pending_imgs
        self.messages.append(user_entry)
        self._record_user_turn(prompt, self._turn_counter, time_str=now_str, timestamp=now_ts)
        self._active_view_turn_idx = None
        self._refresh_timeline_rail()
        bad_titles = ("new session", "untitled", "untitled session", "session", "tool", "mock", "tool mock")
        if not self.session_title.strip() or self.session_title.strip().lower() in bad_titles or self.session_title.startswith("Session session_"):
            from ...core.sessions import clean_title_from_prompt
            self.session_title = clean_title_from_prompt(prompt)
            self._session_named_by_model = False
            self._update_terminal_title()
            if self.current_provider != "local_gguf":
                self._maybe_auto_name_session()
        self._save_current_session()
        self._refresh_session_tabs()
        self.start_generation(model_prompt)


    def handle_submit(self, text: str) -> None:
        self._handle_submit(text, from_hero=(not self.in_chat_mode))


    def _dispatch_command(self, raw: str) -> bool:
        parts = raw.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        handlers = {
            "/help": self._cmd_help,
            "/side": self._cmd_side,
            "/mode": self._cmd_mode,
            "/thinking": self._cmd_thinking,
            "/new": self._cmd_new,
            "/branch": self._cmd_branch,
            "/worktree": self._cmd_worktree,
            "/git": self._cmd_git,
            "/commit": self._cmd_commit,
            "/revert": self._cmd_revert,
            "/diff": self._cmd_diff,
            "/verify": self._cmd_verify,
            "/editor": self._cmd_editor,
            "/todo": self._cmd_plan,
            "/plan": self._cmd_plan,
            "/bg": self._cmd_background_tasks,
            "/add": self._cmd_add,
            "/drop": self._cmd_drop,
            "/cd": self._cmd_cd,
            "/models": self._cmd_models,
            "/installmodels": self._cmd_install_models,
            "/pull": self._cmd_install_models,
            "/hf": self._cmd_install_models,
            "/voice": self._cmd_voicemodel,
            "/voicemodel": self._cmd_voicemodel,
            "/modelinfo": self._cmd_modelinfo,
            "/tools": self._cmd_tools,
            "/status": self._cmd_status,
            "/sessions": self._cmd_sessions,
            "/tunnel": self._cmd_tunnel,
            "/tunel": self._cmd_tunnel,
            "/share": self._cmd_share,
            "/unshare": self._cmd_unshare,
            "/live": self._cmd_live,
            "/spectate": self._cmd_live,
            "/browser": self._cmd_browser,
            "/params": self._cmd_params,
            "/settings": self._cmd_settings,
            "/sleep": self._cmd_sleep,
            "/summarize": self._cmd_summarize,
            "/system": self._cmd_system,
            "/ctx": self._cmd_context,
            "/map": self._cmd_map,
            "/stats": self._cmd_stats,
            "/usage": self._cmd_usage,
            "/activity": self._cmd_usage,
            "/changelog": self._cmd_releases,
            "/update": self._cmd_update,
            "/mcp": self._cmd_mcp,
            "/oauth": self._cmd_oauth,
            "/custom": self._cmd_custom,
            "/plugins": self._cmd_plugins,
            "/memory": self._cmd_memory,
            "/rules": self._cmd_rules,
            "/agents": self._cmd_rules,
            "/loop": self._cmd_loop,
            "/automations": self._cmd_automations,
            "/automation": self._cmd_automations,
            "/loader": self._cmd_loader,
            "/exit": self._cmd_quit,
        }
        handler = handlers.get(cmd)
        if handler is None:
            from ...core.custom_extensions import get_custom_command_body
            custom_prompt = get_custom_command_body(self.workdir, cmd, arg)
            if custom_prompt:
                self._handle_submit(custom_prompt, from_hero=(not self.in_chat_mode))
                return True
            self.notify(f"Unknown command: {cmd} — type /help for the list", title="Command", severity="warning", timeout=3.0)
            return True
        handler(arg)
        return True

    def _cmd_oauth(self, arg: str = "") -> None:
        from ..modals.oauth import OAuthModal

        self.push_screen(OAuthModal())

    def _ensure_loop_scheduler(self):
        sched = getattr(self, "_loop_scheduler", None)
        if sched is None:
            from ...core.scheduler import LoopScheduler
            sched = LoopScheduler(self.workdir)
            self._loop_scheduler = sched
        return sched

    def _format_loop_countdown(self, seconds: float) -> str:
        s = max(0, int(seconds))
        if s >= 3600:
            h, rem = divmod(s, 3600)
            m = rem // 60
            return f"{h}h {m}m"
        if s >= 60:
            m, sec = divmod(s, 60)
            return f"{m}m {sec}s"
        return f"{s}s"

    def _refresh_loop_banner(self) -> None:
        try:
            banner = self.query_one("#loop-lock-banner", Static)
        except Exception:
            return
        sched = self._ensure_loop_scheduler()
        jobs = sched.list_jobs()
        if not jobs or not getattr(self, "_loop_locked", False):
            banner.styles.display = "none"
            banner.remove_class("armed")
            return
        job = jobs[0]
        now = time.time()
        armed_at = float(getattr(self, "_loop_esc_armed_at", 0.0) or 0.0)
        is_armed = armed_at > 0.0 and (time.monotonic() - armed_at) <= 2.5
        if is_armed:
            banner.add_class("armed")
        else:
            banner.remove_class("armed")
            self._loop_esc_armed_at = 0.0

        countdown = self._format_loop_countdown(job.next_run_at - now)
        running_lbl = "running · " if (job.running or getattr(self, "is_generating", False)) else ""
        if is_armed:
            banner.update(
                f"[bold #d29922]⟳ Loop (#{job.iteration}) · {running_lbl}next in {countdown} · Press Esc again to stop[/]"
            )
        else:
            banner.update(
                f"[#58a6ff]⟳[/] [#8b949e]Loop (#{job.iteration}) · {running_lbl}next in {countdown} · Esc ×2 to stop[/]"
            )
        banner.styles.display = "block"

    def _start_loop_ui_lock(self) -> None:
        if not getattr(self, "in_chat_mode", False):
            self._switch_to_chat()
        self._loop_locked = True
        self._loop_esc_armed_at = 0.0
        try:
            inp = self.query_one("#prompt-input", AutoExpandingInput)
            inp.disabled = True
            inp.styles.display = "none"
        except Exception:
            pass
        self._refresh_loop_banner()
        if getattr(self, "_loop_tick_timer", None) is None:
            try:
                self._loop_tick_timer = self.set_interval(1.0, self._tick_loop_scheduler)
            except Exception:
                self._loop_tick_timer = None

    def _stop_loop_ui_lock(self, cancel_generation: bool = True) -> int:
        sched = self._ensure_loop_scheduler()
        stopped = sched.stop_all(include_persistent=False)
        if stopped == 0:
            stopped = sched.stop_all(include_persistent=True)
        self._loop_locked = False
        self._loop_esc_armed_at = 0.0
        if getattr(self, "_loop_tick_timer", None) is not None:
            try:
                self._loop_tick_timer.stop()
            except Exception:
                pass
            self._loop_tick_timer = None
        if cancel_generation and getattr(self, "is_generating", False):
            self.abort_requested = True
            self.is_generating = False
            if getattr(self, "_current_assistant_card", None):
                try:
                    self._current_assistant_card.abort_requested = True
                    self._current_assistant_card.abort()
                except Exception:
                    pass
        try:
            banner = self.query_one("#loop-lock-banner", Static)
            banner.styles.display = "none"
            banner.remove_class("armed")
        except Exception:
            pass
        try:
            inp = self.query_one("#prompt-input", AutoExpandingInput)
            inp.disabled = False
            inp.styles.display = "block"
            self.set_focus(inp)
        except Exception:
            pass
        self._update_meta_bars()
        return stopped

    def _tick_loop_scheduler(self) -> None:
        if not getattr(self, "_loop_locked", False):
            return
        sched = self._ensure_loop_scheduler()
        if not sched.has_active_loop():
            self._stop_loop_ui_lock(cancel_generation=False)
            return
        if not getattr(self, "is_generating", False):
            due = sched.poll_due_jobs()
            if due:
                job = due[0]
                self._run_loop_iteration(job)
        self._refresh_loop_banner()

    def _run_loop_iteration(self, job: Any) -> None:
        sched = self._ensure_loop_scheduler()
        try:
            self._dispatch_prompt_turn(job.prompt)
        finally:
            sched.mark_finished(job.job_id)

    def _dispatch_prompt_turn(self, prompt: str) -> None:
        """Launch a normal assistant turn without going through slash-command parsing."""
        if not getattr(self, "in_chat_mode", False):
            self._switch_to_chat()
        now_ts = time.time()
        now_str = time.strftime("%H:%M", time.localtime(now_ts))
        try:
            chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
            self._turn_counter = int(getattr(self, "_turn_counter", 0) or 0) + 1
            user_msg = UserMessageCard(prompt, turn_id=self._turn_counter, time_str=now_str, timestamp=now_ts)
            chat_scroll.mount(user_msg)
            chat_scroll.scroll_end(animate=False)
        except Exception:
            pass
        self.messages.append({
            "role": "user",
            "content": prompt,
            "turn_id": getattr(self, "_turn_counter", 0),
            "time": now_str,
            "timestamp": now_ts,
        })
        try:
            self._record_user_turn(prompt, getattr(self, "_turn_counter", 0), time_str=now_str, timestamp=now_ts)
            self._refresh_timeline_rail()
        except Exception:
            pass
        if not getattr(self, "session_title", ""):
            from ...core.sessions import clean_title_from_prompt
            self.session_title = clean_title_from_prompt(prompt)
        try:
            self._save_current_session()
            self._refresh_session_tabs()
        except Exception:
            pass
        self.start_generation(prompt)

    def _cmd_loop(self, arg: str = "") -> None:
        raw = (arg or "").strip()
        sched = self._ensure_loop_scheduler()
        if not raw or raw.lower() in ("help", "?"):
            self._feedback(
                "Usage: /loop <interval|cron> <prompt> (e.g. /loop 5m check tests) · /loop list · /loop stop",
                title="Loop",
            )
            return
        low = raw.lower()
        if low == "stop" or low.startswith("stop "):
            jid = raw[4:].strip()
            if jid:
                ok = sched.remove_job(jid)
                if not sched.has_active_loop():
                    self._stop_loop_ui_lock(cancel_generation=False)
                self._feedback(f"Stopped loop {jid}." if ok else f"Loop '{jid}' not found.", title="Loop")
            else:
                cnt = self._stop_loop_ui_lock(cancel_generation=True)
                self._feedback(f"Stopped {cnt} loop(s)." if cnt else "No active loops.", title="Loop")
            return
        if low == "list":
            jobs = sched.list_jobs()
            if not jobs:
                self._feedback("No active scheduled loops.", title="Loop")
            else:
                summary = " · ".join(f"{j.job_id} ({j.schedule_spec}): {j.prompt[:32]}" for j in jobs)
                self._feedback(summary, title="Active Loops", timeout=5.0)
            return

        parts = raw.split()
        spec = ""
        prompt_text = ""
        if len(parts) >= 6 and all(p for p in parts[:5]):
            from ...core.scheduler import is_valid_cron
            cand_cron = " ".join(parts[:5])
            if is_valid_cron(cand_cron):
                spec = cand_cron
                prompt_text = " ".join(parts[5:]).strip()
        if not spec and parts[0].lower() == "in" and len(parts) >= 3:
            spec = f"in {parts[1]}"
            prompt_text = " ".join(parts[2:]).strip()
        if not spec and len(parts) >= 2:
            spec = parts[0]
            prompt_text = " ".join(parts[1:]).strip()

        if not spec or not prompt_text:
            self._feedback("Usage: /loop <interval> <prompt> (e.g. /loop 5m run pytest)", title="Loop", severity="warning")
            return

        try:
            job = sched.add_job(spec, prompt_text, persistent=False, run_immediately=True)
        except Exception as exc:
            self._feedback(str(exc), title="Loop Error", severity="error")
            return

        self._start_loop_ui_lock()
        self._feedback(f"Loop started ({job.schedule_spec}). Press Esc twice to stop.", title="Loop")
        self._tick_loop_scheduler()

    def _cmd_automations(self, arg: str = "") -> None:
        from ...core import automations_part as part

        if not part.ready():
            self.notify("Automations are not installed yet. Press Enter to install them.", title="Automations")
            self._cmd_settings("sys_automations_install")
            return
        window = part.load("window")
        window.use_style(self)
        self.push_screen(window.AutomationsModal(self.workdir, self.current_provider, self.current_model_id))

    def _start_automations(self) -> None:
        self._automations_busy = False
        self._automations_greeted = False
        self._check_automations()
        self.set_interval(20.0, self._check_automations)

    def _check_automations(self) -> None:
        """Start due automations and report finished ones, off the UI thread."""
        from ...core import automations_part as part

        if self._automations_busy or not part.ready():
            return
        automations = part.load("automations")
        if not (automations.root_dir() / "items").is_dir():
            return
        self._automations_busy = True

        def _work() -> None:
            finished: List[Any] = []
            try:
                automations.tick()
                try:
                    part.load("cloud").update()
                except Exception:
                    import logging
                    logging.exception("GitHub automations check failed")
                finished = automations.unseen_runs()
            except Exception:
                import logging
                logging.exception("Automations check failed")
            finally:
                self._automations_busy = False
            if finished:
                try:
                    self.call_from_thread(self._report_automations, finished)
                except RuntimeError:
                    pass  # The app closed meanwhile; they stay unseen.

        threading.Thread(target=_work, daemon=True, name="cmdai-automations").start()

    def _report_automations(self, runs: List[Any]) -> None:
        from ...core import automations_part as part

        if not part.ready():
            return
        store, window = part.load("automations"), part.load("window")

        if not self._automations_greeted:
            if len(self.screen_stack) > 1 or self.is_generating:
                self.set_timer(3.0, self._check_automations)
                return
            self._automations_greeted = True
            window.use_style(self)
            self.push_screen(window.AutomationNoticeModal(runs))
        elif not part.load("background").supported():
            # Windows has already shown its own message.
            for run in runs[:3]:
                self.notify(f"{store.outcome_text(run)}. Open /automations", title=run.name, timeout=6.0)
        store.mark_seen([r.id for r in runs])

    def _cmd_custom(self, arg: str = "") -> None:
        from ..modals.custom_commands import CustomCommandsModal
        self.push_screen(CustomCommandsModal(self.workdir), self._on_custom_modal_closed)

    def _cmd_plugins(self, arg: str = "") -> None:
        from ..modals.plugins import PluginsModal
        self.push_screen(PluginsModal(self.workdir))

    def _cmd_memory(self, arg: str = "") -> None:
        from ..modals.memory import MemoryModal
        self.push_screen(MemoryModal(self.workdir))

    def _cmd_verify(self, arg: str = "") -> None:
        from ..modals.verify import VerifyModal
        self.push_screen(VerifyModal(self.workdir, initial_command=arg), self._on_verify_modal_closed)

    def _on_verify_modal_closed(self, result: Any) -> None:
        if not (isinstance(result, dict) and result.get("action") == "fix"):
            return
        cmd = str(result.get("command") or "")
        if cmd == "__syntax_scan__":
            cmd = "built-in syntax scan"
        out = str(result.get("output") or "")
        tail = "\n".join(out.splitlines()[-80:])
        prompt = (
            f"The verification command `{cmd}` failed (exit {result.get('returncode', 1)}).\n"
            f"Fix the root cause in the code, then re-run `{cmd}` to confirm it passes.\n\n"
            f"Error output (last lines):\n```\n{tail}\n```"
        )
        self._handle_submit(prompt, from_hero=(not self.in_chat_mode))

    def _cmd_rules(self, arg: str = "") -> None:
        from ..modals.rules import RulesModal
        self.push_screen(RulesModal(self.workdir))

    def _cmd_worktree(self, arg: str = "") -> None:
        from ...core.worktree import (
            _common_repo_root,
            create_worktree,
            list_worktrees,
            merge_worktree,
            remove_worktree,
        )

        raw = (arg or "").strip()
        parts = raw.split(maxsplit=1)
        sub = parts[0].lower() if parts else "list"
        rest = parts[1].strip() if len(parts) > 1 else ""

        if sub in ("list", "ls", ""):
            wts = list_worktrees(self.workdir)
            if not wts:
                self.notify("No git worktrees found (not a git repo or no worktrees).", title="Worktree", severity="warning", timeout=4.0)
                return
            lines = []
            cur_norm = os.path.abspath(self.workdir)
            for wt in wts:
                tag = "[CMDAI] " if wt.get("managed") else ("[MAIN] " if wt.get("is_main") else "")
                cur = " (active)" if os.path.abspath(wt["path"]) == cur_norm else ""
                lines.append(f"{tag}{wt['branch']} -> {wt['path']}{cur}")
            self.notify("\n".join(lines) + "\n\nUsage: /worktree create [name] | merge <name> | remove <name>", title="Git Worktrees", timeout=7.0)
            return

        if sub in ("create", "new", "add"):
            res = create_worktree(self.workdir, rest or "session")
            if not res.get("ok"):
                self.notify(str(res.get("error") or "Failed to create worktree"), title="Worktree", severity="error", timeout=4.5)
                return
            self._cmd_cd(res["path"])
            self.notify(f"Switched into isolated worktree:\nBranch: {res['branch']}\nPath: {res['path']}", title="Worktree Ready", timeout=5.0)
            return

        if sub == "merge":
            if not rest:
                self.notify("Usage: /worktree merge <name-or-branch>", title="Worktree", severity="warning", timeout=3.5)
                return
            repo_root = _common_repo_root(self.workdir)
            base_dir = str(repo_root) if repo_root else self.workdir
            if repo_root and os.path.abspath(self.workdir) != str(repo_root):
                self._cmd_cd(str(repo_root))
            res = merge_worktree(base_dir, rest)
            if not res.get("ok"):
                self.notify(str(res.get("error") or "Merge failed"), title="Worktree Merge Error", severity="error", timeout=6.0)
                return
            note = f"Merged {res['merged_branch']} -> {res['into_branch']}"
            if res.get("cleaned_up"):
                note += " (worktree removed)"
            self.notify(note, title="Worktree Merged", timeout=5.0)
            return

        if sub in ("remove", "rm", "delete"):
            if not rest:
                self.notify("Usage: /worktree remove <name-or-branch>", title="Worktree", severity="warning", timeout=3.5)
                return
            repo_root = _common_repo_root(self.workdir)
            base_dir = str(repo_root) if repo_root else self.workdir
            if repo_root and os.path.abspath(self.workdir) != str(repo_root):
                self._cmd_cd(str(repo_root))
            res = remove_worktree(base_dir, rest)
            if not res.get("ok"):
                self.notify(str(res.get("error") or "Failed to remove worktree"), title="Worktree", severity="error", timeout=4.5)
                return
            self.notify(f"Removed worktree: {res['removed_path']}", title="Worktree Removed", timeout=4.0)
            return

        self.notify("Usage: /worktree [list | create [name] | merge <name> | remove <name>]", title="Worktree", severity="warning", timeout=4.0)

    def _cmd_map(self, arg: str = "") -> None:
        target = os.path.join(self.workdir, arg.strip()) if arg.strip() else self.workdir
        map_script = os.path.abspath(os.path.join(os.path.dirname(os.path.dirname(__file__)), "map_app.py"))
        try:
            self._spawn_terminal_window(map_script, "CMDAI CODE Mind Map", target)
        except Exception as e:
            self.notify(f"Failed to launch Mind Map: {e}", severity="error")

    def _on_custom_modal_closed(self, result: Any) -> None:
        if isinstance(result, dict) and result.get("action") == "ai_generate":
            from ...core.custom_extensions import build_ai_extension_prompt
            prompt = build_ai_extension_prompt(
                kind=str(result.get("kind", "command")),
                description=str(result.get("description", "")),
            )
            self._handle_submit(prompt, from_hero=(not self.in_chat_mode))


    def _cmd_quit(self, arg: str = "") -> None:
        self.action_quit_app()


    def _cmd_side(self, arg: str = "") -> None:
        if hasattr(self, "action_toggle_side_chat"):
            self.action_toggle_side_chat()

    def _cmd_help(self, arg: str = "") -> None:
        self.push_screen(HelpModal(), self._on_help_command)


    def _cmd_mode(self, arg: str = "") -> None:
        arg = (arg or "").strip().lower()
        if not arg:
            self.cycle_mode()
            return
        if arg in ("auto", "plan", "code"):
            self.agent_mode = arg
            self.settings.config.setdefault("agent", {})["mode"] = self.agent_mode
            self.settings.save_config()
            self.agent_ctx.mode = self.agent_mode
            self._update_meta_bars()
            self.notify(f"Switched to {self.agent_mode.upper()} mode", title="Agent Mode", timeout=2.0)
        else:
            self.notify("Supported modes: auto, plan, code", title="Agent Mode", severity="warning", timeout=3.0)


    def _cmd_thinking(self, arg: str = "") -> None:
        """`/thinking` - pick a level, or set one by name.

        No argument opens the picker, which is the same shape as `/models`: a
        list you arrow through and take. A named level sets it directly, in any
        spelling, so `/thinking xHigh` and `/thinking max` are the same request
        as far as the model is concerned.
        """
        cap = self._capability()
        levels = cycle_order(cap.levels) if (cap and cap.thinking) else []
        if not levels:
            self.notify(
                f"{self._display_model_name(self.current_model_id, self.current_provider)} does not reason",
                severity="warning",
                timeout=3.0,
            )
            return

        arg = (arg or "").strip()
        if not arg:
            def on_picked(level: Optional[str]) -> None:
                if level:
                    self._cmd_thinking(level)

            self.push_screen(
                ThinkingModal(self.thinking_level, self._display_model_name(self.current_model_id, self.current_provider),
                              self.current_provider, cap=cap),
                on_picked,
            )
            return

        arg = normalize_level(arg)
        if arg in levels:
            self.thinking_level = arg
            self._thinking_invoked = True
            self.settings.config.setdefault("generation", {})["reasoning_level"] = arg
            self.settings.save_config()
            self._update_meta_bars()
            self.notify(f"Thinking set to: {arg}", timeout=2.0)
        else:
            self.notify(f"Thinking levels: {', '.join(levels)}", severity="warning", timeout=3.0)


    def _on_help_command(self, cmd: Optional[str]) -> None:
        if not cmd:
            return
        self._dispatch_command(cmd)


    def _cmd_new(self, arg: str = "") -> None:
        if not self.messages and not self._transcript and (not self.session_title or self.session_title == "New session"):
            # Already on an empty new session - don't duplicate
            try:
                if not self.in_chat_mode:
                    self.query_one("#hero-prompt-input", AutoExpandingInput).focus()
                else:
                    self.query_one("#prompt-input", AutoExpandingInput).focus()
            except Exception:
                pass
            return
        if self.messages:
            self._save_current_session()
        self.messages = []
        self._transcript = []
        self._orch_phase = "plan" if self.current_provider == "orchestrator" else ""
        self._active_plan_text = ""
        self.current_session_id = f"session_{int(time.time())}"
        try:
            self.query_one("#side-chat-pane").switch_session(self.current_session_id)
        except Exception:
            pass
        self.session_title = ""
        self._session_named_by_model = False
        self.stats = {
            "tokens_in": 0,
            "tokens_out": 0,
            "tok_per_sec": 0.0,
            "tools_run": 0,
        }
        self._current_assistant_card = None
        try:
            self.query_one("#chat-scroll", VerticalScroll).remove_children()
        except Exception:
            pass
        self._switch_to_hero()
        self._update_terminal_title()
        if hasattr(self, "_open_session_ids"):
            if self.current_session_id not in self._open_session_ids:
                self._open_session_ids.append(self.current_session_id)
        self._refresh_session_tabs()


    def reset_session(self) -> None:
        self._cmd_new()


    def _cmd_models(self, arg: str = "") -> None:
        self.push_screen(
            ModelSelectModal(self.current_provider, self.current_model_id),
            self._on_model_selected,
        )

    def _cmd_install_models(self, arg: str = "") -> None:
        from ..modals.install_models import InstallModelsModal

        def _on_installed(res: Optional[str]) -> None:
            if not res:
                return
            if res == "__IMPORT_LOCAL__":
                self._import_local_gguf_dialog()
                return
            fname = os.path.basename(res)
            self._on_model_selected(("local_gguf", fname))
            self.notify(f"Active local model: {fname}", title="Models", timeout=3.0)

        self.push_screen(InstallModelsModal(initial_query=arg or ""), _on_installed)

    def _import_local_gguf_dialog(self) -> None:
        import shutil
        import subprocess
        from ...core.model_paths import resolve_models_dir

        def _worker() -> None:
            ps_cmd = (
                "[System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms') | Out-Null; "
                "$f = New-Object System.Windows.Forms.OpenFileDialog; "
                "$f.Filter = 'GGUF Model Files (*.gguf)|*.gguf|All Files (*.*)|*.*'; "
                "$f.Title = 'Import Local GGUF Model'; "
                "if ($f.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.FileName }"
            )
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_cmd],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                src_path = (proc.stdout or "").strip()
                if not src_path or not os.path.isfile(src_path):
                    return
                dest_dir = resolve_models_dir()
                os.makedirs(dest_dir, exist_ok=True)
                dest_path = os.path.join(dest_dir, os.path.basename(src_path))
                if os.path.abspath(src_path) != os.path.abspath(dest_path):
                    shutil.copy2(src_path, dest_path)
                fname = os.path.basename(dest_path)
                self.call_from_thread(self._on_model_selected, ("local_gguf", fname))
                self.call_from_thread(self.notify, f"Imported local model: {fname}", title="Models", timeout=3.0)
            except Exception as exc:
                self.call_from_thread(self.notify, f"Import failed: {exc}", title="Models", severity="error", timeout=4.0)

        threading.Thread(target=_worker, daemon=True).start()

    def _cmd_voicemodel(self, arg: str = "") -> None:
        from ..modals.voice_model import VoiceModelModal

        def _on_voice_selected(res: Any) -> None:
            if isinstance(res, dict):
                self.notify(
                    f"Voice model: {res.get('provider')}:{res.get('model')} ({res.get('language')})",
                    title="Voice",
                    timeout=3.0,
                )

        tab = "settings" if str(arg or "").strip().lower() in ("settings", "config", "deps") else "models"
        self.push_screen(VoiceModelModal(initial_tab=tab), _on_voice_selected)


    def _cmd_sessions(self, arg: str = "") -> None:
        if getattr(self, "messages", None) or getattr(self, "_transcript", None):
            try:
                self._save_current_session()
            except Exception:
                pass
        self.push_screen(SessionsModal(workdir=self.workdir), self._on_session_selected)

    def _web_ui_guard(self, cmd: str) -> bool:
        """True when the web UI is usable; otherwise explain how to install it.

        /tunnel, /share and /live all drive the Rust web host. Before this they
        started a tunnel window and failed deep inside the launcher when the
        binary was missing; now the very first thing they do is check.
        """
        try:
            from ...core.components import web_ui_ready
            from ...core.tunnel import get_app_root
            if web_ui_ready(get_app_root()):
                return True
        except Exception:
            return True
        try:
            from ...core.components import get_component, print_web_install_screen
            print_web_install_screen(get_component("web_ui"), get_app_root())
        except Exception:
            pass
        self.notify(
            "Web UI is not installed - run: cmdai code --web install",
            title=cmd,
            severity="warning",
            timeout=8.0,
        )
        return False

    def _cmd_tunnel(self, arg: str = "") -> None:
        if (arg or "").strip().lower() not in ("stop", "off", "close"):
            if not self._web_ui_guard("/tunnel"):
                return
        from ...core.tunnel import find_cloudflared
        from ..modals.share_modal import CloudflaredInstallModal

        sub = (arg or "").strip().lower()
        if sub in ("stop", "off", "close"):
            proc = getattr(self, "_tunnel_proc", None)
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            self._tunnel_proc = None
            if self.http_server is not None:
                self.http_server.revoke_remote()
            self.notify("Remote tunnel disconnected and token revoked.", title="Tunnel", timeout=3.0)
            return

        if not find_cloudflared():
            def _after_install(installed: bool) -> None:
                if installed:
                    self._launch_tunnel_now()

            self.push_screen(CloudflaredInstallModal(feature_name="/tunnel"), _after_install)
            return

        self._launch_tunnel_now()

    def _launch_tunnel_now(self) -> None:
        from ...core.tunnel import launch_tunnel_terminal

        if self.http_server is None:
            port = self.settings.config.get("server", {}).get("port", 8080)
            self.http_server = BackgroundHTTPServer(port=port, app_ref=self)
        if not self.http_server.is_running:
            self.http_server.start()

        # Terminate previous tunnel window if still open
        old = getattr(self, "_tunnel_proc", None)
        if old is not None and old.poll() is None:
            try:
                old.terminate()
            except Exception:
                pass

        token, pin = self.http_server.enable_remote()
        try:
            self._tunnel_proc = launch_tunnel_terminal(
                mode="tunnel",
                backend_port=self.http_server.port,
                token=token,
                pin=pin,
                title=getattr(self, "session_title", "") or self.current_session_id,
                session_id=self.current_session_id,
            )
            self.notify(
                f"Remote Rust Web UI tunnel opened in a new terminal (PIN: {pin}). Close that terminal or run /tunnel stop to disconnect.",
                title="Remote Tunnel",
                timeout=6.0,
            )
        except Exception as exc:
            self.notify(f"Failed to launch tunnel terminal: {exc}", title="Tunnel Error", severity="error", timeout=4.0)

    def _cmd_live(self, arg: str = "") -> None:
        if (arg or "").strip().lower() not in ("stop", "off", "close"):
            if not self._web_ui_guard("/live"):
                return
        if (arg or "").strip().lower() not in ("stop", "off", "close"):
            if not self._web_ui_guard("/live"):
                return
        from ...core.tunnel import find_cloudflared
        from ..modals.share_modal import CloudflaredInstallModal

        sub = (arg or "").strip().lower()
        if sub in ("stop", "off", "close"):
            proc = getattr(self, "_live_proc", None)
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            self._live_proc = None
            if self.http_server is not None:
                self.http_server.revoke_spectate()
            self.notify("Live spectate stream stopped and token revoked.", title="Live Spectate", timeout=3.0)
            return

        if not find_cloudflared():
            def _after_install(installed: bool) -> None:
                if installed:
                    self._launch_live_now()

            self.push_screen(CloudflaredInstallModal(feature_name="/live"), _after_install)
            return

        self._launch_live_now()

    def _launch_live_now(self) -> None:
        from ...core.tunnel import launch_tunnel_terminal

        if self.http_server is None:
            port = self.settings.config.get("server", {}).get("port", 8080)
            self.http_server = BackgroundHTTPServer(port=port, app_ref=self)
        if not self.http_server.is_running:
            self.http_server.start()

        old = getattr(self, "_live_proc", None)
        if old is not None and old.poll() is None:
            try:
                old.terminate()
            except Exception:
                pass

        token = self.http_server.enable_spectate()
        try:
            self._live_proc = launch_tunnel_terminal(
                mode="live",
                backend_port=self.http_server.port,
                token=token,
                title=getattr(self, "session_title", "") or self.current_session_id,
                session_id=self.current_session_id,
            )
            self.notify(
                "Live Read-Only Spectate tunnel opened in a new terminal (auto-copied URL + QR). Close that window or run /live stop to disconnect.",
                title="Live Spectate",
                timeout=6.0,
            )
        except Exception as exc:
            self.notify(f"Failed to launch live spectate terminal: {exc}", title="Live Spectate Error", severity="error", timeout=4.0)

    def _cmd_share(self, arg: str = "") -> None:
        if not self._web_ui_guard("/share"):
            return
        if not self._web_ui_guard("/share"):
            return
        from ...core.exporter import summarize_session_counts
        from ...core.sessions import clean_title_from_prompt
        from ..modals.share_modal import ShareSessionModal

        try:
            self._save_current_session()
        except Exception:
            pass

        cur_title = getattr(self, "session_title", "") or "Current Session"
        if cur_title in ("", "New session") and self.messages:
            for m in self.messages:
                if m.get("role") == "user" and m.get("content"):
                    cur_title = clean_title_from_prompt(str(m["content"])) or "Current Session"
                    break

        cur_counts = summarize_session_counts(self.messages)
        entries: List[Dict[str, Any]] = []
        if self.messages:
            entries.append({
                "id": self.current_session_id,
                "title": cur_title,
                "is_current": True,
                "msg_count": len(self.messages),
                "turn_count": cur_counts["turns"],
                "tool_count": cur_counts["tools"],
                "updated_rel": "now",
                "dir_name": os.path.basename(self.workdir.rstrip("\\/")) or "",
                "is_current_dir": True,
                "model": self.current_model_id,
            })
        seen = {self.current_session_id} if self.messages else set()
        try:
            saved = self.session_manager.list_sessions(current_dir=self.workdir) or []
            for s in saved[:60]:
                sid = str(s.get("id") or "")
                if not sid or sid in seen:
                    continue
                seen.add(sid)
                turn_count = None
                tool_count = None
                try:
                    loaded_s = self.session_manager.load_session(sid) or {}
                    raw_m = loaded_s.get("messages") or []
                    if not raw_m:
                        continue
                    c_info = summarize_session_counts(raw_m)
                    turn_count = c_info["turns"]
                    tool_count = c_info["tools"]
                except Exception:
                    pass
                entries.append({
                    "id": sid,
                    "title": s.get("title") or sid,
                    "is_current": False,
                    "msg_count": int(s.get("msg_count") or s.get("message_count") or 0),
                    "turn_count": turn_count,
                    "tool_count": tool_count,
                    "updated_rel": s.get("relative_time") or "",
                    "updated_at": s.get("updated_ts") or s.get("last_written_ts"),
                    "dir_name": s.get("dir_name") or "",
                    "is_current_dir": bool(s.get("is_current_dir", True)),
                    "model": s.get("model_id") or s.get("model") or self.current_model_id,
                })
        except Exception:
            pass
        if not entries:
            entries.append({
                "id": self.current_session_id,
                "title": cur_title,
                "is_current": True,
                "msg_count": 0,
                "turn_count": 0,
                "tool_count": 0,
                "updated_rel": "now",
                "dir_name": os.path.basename(self.workdir.rstrip("\\/")) or "",
                "is_current_dir": True,
                "model": self.current_model_id,
            })

        self.push_screen(
            ShareSessionModal(sessions=entries, current_session_id=self.current_session_id),
            self._on_share_session_chosen,
        )

    def _on_share_session_chosen(self, chosen: Optional[Dict[str, Any]]) -> None:
        if not chosen:
            return
        from ...core.tunnel import find_cloudflared
        from ..modals.share_modal import CloudflaredInstallModal

        if not find_cloudflared():
            def _after_install(installed: bool) -> None:
                if installed:
                    self._launch_share_for_session(chosen)

            self.push_screen(CloudflaredInstallModal(feature_name="/share"), _after_install)
            return

        self._launch_share_for_session(chosen)

    def _launch_share_for_session(self, chosen: Dict[str, Any]) -> None:
        from ...core.exporter import render_session_html
        from ...core.tunnel import launch_tunnel_terminal, write_temp_share_html

        sid = str(chosen.get("id") or self.current_session_id)
        title = str(chosen.get("title") or sid)
        if chosen.get("is_current"):
            msgs = list(self.messages)
            model_id = self.current_model_id
            stats = dict(getattr(self, "stats", {}) or {})
        else:
            loaded = self.session_manager.load_session(sid) or {}
            msgs = list(loaded.get("messages") or [])
            meta = loaded.get("metadata") or {}
            model_id = str(
                loaded.get("model")
                or loaded.get("model_id")
                or meta.get("model")
                or chosen.get("model")
                or self.current_model_id
            )
            stats = dict(loaded.get("stats") or {})

        html_doc = render_session_html(
            session_id=sid,
            messages=msgs,
            stats=stats,
            model_id=model_id,
            workdir=self.workdir,
            redact=True,
        )
        tmp_path = write_temp_share_html(html_doc, session_id=sid)
        try:
            proc = launch_tunnel_terminal(
                mode="share",
                share_html_path=tmp_path,
                title=title,
                session_id=sid,
            )
            self._share_procs.append(proc)
            self.notify(
                f"Sharing '{title}' in a new terminal with QR code & HTTPS link. Close that window or run /unshare to stop.",
                title="Session Share",
                timeout=6.0,
            )
        except Exception as exc:
            self.notify(f"Failed to launch share terminal: {exc}", title="Share Error", severity="error", timeout=4.0)

    def _cmd_browser(self, arg: str = "") -> None:
        from ...browser import get_browser_engine
        raw = (arg or "").strip()
        parts = raw.split(None, 1)
        sub = parts[0].lower() if parts else "status"
        rest = parts[1].strip() if len(parts) > 1 else ""
        b_cfg = self.settings.config.setdefault("browser", {})

        if sub in ("on", "enable"):
            b_cfg["enabled"] = True
            self.settings.save_config()
            self.notify("Browser Control (Headless CDP) enabled. Agent can now use <tool:browser>.", title="Browser Control", timeout=4.0)
            return
        if sub in ("off", "disable"):
            b_cfg["enabled"] = False
            self.settings.save_config()
            get_browser_engine().close()
            self.notify("Browser Control disabled and headless browser closed.", title="Browser Control", timeout=4.0)
            return
        if sub in ("view", "show"):
            from ...browser import open_live_browser_viewer
            url = open_live_browser_viewer()
            self.notify(f"Opened Live Browser Viewer: {url}", title="Browser Control", timeout=3.5)
            return
        if sub == "close":
            get_browser_engine().close()
            self.notify("Headless browser closed.", title="Browser Control", timeout=3.0)
            return
        if sub == "open" and rest:
            b_cfg["enabled"] = True
            self.settings.save_config()
            res = get_browser_engine().open_url(rest)
            if res.get("success"):
                errs = len(res.get("console_errors") or [])
                self.notify(
                    f"Opened: {res.get('url')} ({res.get('elements_count', 0)} elements, {errs} console errors)",
                    title="Browser Control",
                    timeout=5.0,
                )
            else:
                self.notify(f"Failed: {res.get('error')}", title="Browser Error", severity="error", timeout=4.0)
            return

        st = get_browser_engine().get_state()
        enabled_lbl = "ON" if b_cfg.get("enabled", False) else "OFF"
        run_lbl = f"Running ({st.get('url')})" if st.get("running") else "Idle"
        self.notify(
            f"Browser Control: {enabled_lbl} · {run_lbl} · {st.get('console_errors', 0)} errors\n"
            f"Usage: /browser on | off | open <url> | close",
            title="Browser Control",
            timeout=5.0,
        )

    def _cmd_unshare(self, arg: str = "") -> None:
        procs = list(getattr(self, "_share_procs", []) or [])
        stopped = 0
        for p in procs:
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                    stopped += 1
                except Exception:
                    pass
        self._share_procs = []
        if stopped:
            self.notify(f"Stopped {stopped} active share terminal(s).", title="Unshare", timeout=3.0)
        else:
            self.notify("No active share terminals running.", title="Unshare", timeout=2.5)


    def _cmd_params(self, arg: str = "") -> None:
        arg = (arg or "").strip()
        if not arg:
            self.push_screen(ParamsModal(self.current_model_id, self.current_provider), lambda _: None)
            return
        parts = arg.split(maxsplit=1)
        name = parts[0].lower()
        param_specs = {
            "temperature": ("temperature", float, 0.0, 2.0),
            "temp": ("temperature", float, 0.0, 2.0),
            "top_p": ("top_p", float, 0.0, 1.0),
            "top-p": ("top_p", float, 0.0, 1.0),
            "max_tokens": ("max_tokens", int, 1, 32768),
            "tokens": ("max_tokens", int, 1, 32768),
            "repetition_penalty": ("repetition_penalty", float, 1.0, 2.0),
            "rep": ("repetition_penalty", float, 1.0, 2.0),
        }
        spec = param_specs.get(name)
        if spec is None:
            self._feedback(f"Unknown parameter: [b]{name}[/] — one of: temperature, top_p, max_tokens, repetition_penalty")
            return
        key, cast, lo, hi = spec
        gen = self.settings.config.setdefault("generation", {})
        if len(parts) < 2 or not parts[1].strip():
            self._feedback(f"[b #58a6ff]•[/] {key}: {gen.get(key, 0.6)}")
            return
        val_str = parts[1].strip()
        try:
            val = cast(val_str)
        except ValueError:
            self._feedback(f"Invalid value for {key}: [b]{val_str}[/]")
            return
        if val < lo or val > hi:
            self._feedback(f"{key} must be between {lo} and {hi}")
            return
        old = gen.get(key, 0.6)
        gen[key] = val
        self.settings.save_config()
        self._feedback(f"[b #58a6ff]•[/] {key}: {old} → {val}")


    def _cmd_sleep(self, arg: str = "") -> None:
        if hasattr(self, "_enter_idle_sleep"):
            self._enter_idle_sleep(manual=True)

    def _cmd_settings(self, arg: str = "") -> None:
        prev_loader = str(self.settings.config.get("active_loader", "cpu") or "cpu").strip().lower()

        def _on_settings_closed(_result: Any = None) -> None:
            new_loader = str(self.settings.config.get("active_loader", "cpu") or "cpu").strip().lower()
            if new_loader != prev_loader:
                self._on_loader_selected(new_loader)
            try:
                cfg_mode = str(self.settings.config.get("agent", {}).get("mode") or "").strip().lower()
                if cfg_mode in ("auto", "plan", "code") and cfg_mode != getattr(self, "agent_mode", ""):
                    self.agent_mode = cfg_mode
                    if getattr(self, "agent_ctx", None) is not None:
                        self.agent_ctx.mode = cfg_mode
            except Exception:
                pass
            if hasattr(self, "apply_configured_keybinds"):
                try:
                    self.apply_configured_keybinds()
                except Exception:
                    pass
            if hasattr(self, "apply_appearance_settings"):
                try:
                    self.apply_appearance_settings()
                except Exception:
                    pass
            if hasattr(self, "_update_meta_bars"):
                try:
                    self._update_meta_bars()
                except Exception:
                    pass

        # A setting's id opens the window on that row.
        item = arg if str(arg).startswith("sys_") else ""
        self.push_screen(SettingsModal("system" if item else "appearance", item), _on_settings_closed)


    def _cmd_summarize(self, arg: str = "") -> None:
        if getattr(self, "_compacting", False):
            self.notify("Summarizing already in progress.", title="Summarize", severity="warning", timeout=2.5)
            return
        if self.is_generating:
            self.notify("Generation in progress — stop it first (Esc).", title="Summarize", severity="warning", timeout=3.0)
            return
        if not self.messages:
            self.notify("Nothing to summarize.", title="Summarize", severity="information", timeout=2.5)
            return
        if not self.in_chat_mode:
            self._switch_to_chat()
        self.trigger_summarize(focus=arg)


    def _cmd_system(self, arg: str = "") -> None:
        """/system - pick or create a system prompt; /system reset - built-in one."""
        from ...core.system_prompts import DEFAULT_PROMPT_NAME, active_prompt_name

        wanted = arg.strip()
        if wanted.lower() in ("reset", "default"):
            self._on_prompt_selected({"name": DEFAULT_PROMPT_NAME})
            return
        modal = SystemPromptModal(active_name=active_prompt_name(self.settings.config))
        if wanted:
            match = next((p for p in modal.prompts if p["name"].lower() == wanted.lower()), None)
            if match is None:
                self.notify(f"No system prompt named: {wanted}", title="System Prompt", severity="warning", timeout=3.0)
                return
            self._on_prompt_selected(match)
            return
        self.push_screen(modal, self._on_prompt_selected)


    def _cmd_stats(self, arg: str = "") -> None:
        from ...core.model_labels import display_model_label, resolve_runtime_model

        payload = dict(getattr(self, "stats", None) or {})
        mod_id = str(getattr(self, "current_model_id", "") or "")
        prov_id = str(getattr(self, "current_provider", "") or "")
        msgs = list(getattr(self, "messages", None) or [])
        eff_mod, eff_prov = mod_id, prov_id
        if prov_id == "orchestrator" or mod_id.startswith("orch_"):
            phase = str(getattr(self, "_orch_phase", "plan") or "plan")
            prefer = "coder" if phase == "exec" else "planner"
            eff_prov, eff_mod, _label = resolve_runtime_model(
                prov_id, mod_id, self.settings, prefer=prefer
            )
            disp_name = display_model_label(mod_id, prov_id, self.settings)
        else:
            disp_name = clean_model_name(mod_id) if mod_id else "—"
        try:
            max_ctx = get_dynamic_context_limit(eff_mod, eff_prov)
        except Exception:
            max_ctx = 8192
        try:
            ctx_tok = estimate_token_count(msgs)
        except Exception:
            ctx_tok = 0
        payload.update({
            "model_id": mod_id,
            "model_name": disp_name,
            "max_context": max_ctx,
            "context_tokens": ctx_tok,
            "message_count": len(msgs),
        })
        self.push_screen(StatsModal(payload), lambda _: None)


    def _cmd_usage(self, arg: str = "") -> None:
        from ..modals.usage import UsageModal
        raw = str(arg or "").strip().lower()
        init_tab = "details" if any(k in raw for k in ("detail", "model")) else "overview"
        init_year = None
        for tok in raw.split():
            if tok.isdigit() and len(tok) == 4:
                init_year = int(tok)
                break
        sess_mgr = getattr(self, "session_manager", None)
        sess_dir = getattr(sess_mgr, "repo_sessions_dir", "") or ""
        self.push_screen(
            UsageModal(
                sessions_dir=sess_dir,
                settings=self.settings,
                initial_tab=init_tab,
                initial_year=init_year,
            )
        )


    def _check_for_updates(self, silent_if_current: bool = False) -> None:
        """Look for newer GitHub Releases or commits on the configured channel.

        With `auto_update` on, the list of changes opens by itself instead of a
        toast. Installing always needs a yes.
        """
        from ...core.releases import get_bundled_release, get_display_version, get_release_list, get_releases
        from ...core.updater import check_remote_commits_behind, get_current_branch, resolve_app_root
        from ..modals.update_settings import channel_to_branch, get_update_config

        def _work() -> None:
            try:
                ucfg = get_update_config(self.settings)
                target_branch = channel_to_branch(ucfg.get("channel", "stable"))
                app_root = resolve_app_root(getattr(self.settings, "base_dir", None))
                cur_branch = get_current_branch(app_root)
                commits_behind = check_remote_commits_behind(app_root, branch=target_branch)

                latest_tag = ""
                current_tag = str(get_display_version() or get_bundled_release().get("tag", ""))
                fetched, _src = get_releases(refresh=True)
                if fetched:
                    newest = get_release_list(fetched)
                    if newest:
                        latest_tag = str(newest[0].get("tag", ""))

                has_new_tag = bool(latest_tag and (not current_tag or _is_newer(latest_tag, current_tag)))
                branch_diff = bool(cur_branch and cur_branch != target_branch)

                if not has_new_tag and commits_behind <= 0 and not branch_diff:
                    self._pending_update_badge = ""
                    try:
                        self.call_from_thread(self._refresh_hero_version)
                    except Exception:
                        pass
                    if not silent_if_current:
                        self.call_from_thread(self.notify, "CMDAI CODE is up to date.", timeout=2.5)
                    return

                if ucfg.get("auto_update") and silent_if_current:
                    self.call_from_thread(self._cmd_update, "", True)
                    return

                if branch_diff:
                    badge = f"↑ switch to {target_branch}"
                    toast = f"[b #f0883e]{target_branch}[/] [dim]channel selected[/] [dim](run /update)[/]"
                elif has_new_tag:
                    badge = f"↑ {latest_tag}"
                    toast = (
                        f"[b #f0883e]{latest_tag}[/] [dim]-->[/] [#8b949e]{current_tag}[/]"
                        if current_tag
                        else f"[b #f0883e]{latest_tag}[/]"
                    )
                else:
                    lbl = "update" if commits_behind == 1 else "updates"
                    badge = f"↑ {commits_behind} {lbl}"
                    toast = f"[b #f0883e]{commits_behind} new {lbl}[/] on [#8b949e]{target_branch}[/] [dim](run /update)[/]"

                self._pending_update_badge = badge
                try:
                    self.call_from_thread(self._refresh_hero_version)
                except Exception:
                    pass
                self.call_from_thread(
                    self.notify,
                    toast,
                    timeout=6.0,
                )
            except Exception:
                pass

        threading.Thread(target=_work, daemon=True).start()


    def _maybe_warn_about_plain_keys(self) -> None:
        """Say once per set of files that API keys are kept as plain text."""
        try:
            files = self.settings.plain_text_key_files()
            if not files or files == self.settings.config.get("key_warning_shown"):
                return
            self.notify(self.settings.key_storage_warning(), title="API keys",
                        severity="warning", timeout=12.0, markup=False)
            self.settings.config["key_warning_shown"] = files
            self.settings.save_config()
        except Exception:
            pass

    def _maybe_auto_update_check(self) -> None:
        """Startup check, gated on the user's own settings.

        Runs on every launch (see is_check_due). When `auto_update` is ON the
        check ends in the list of changes and a question.
        """
        try:
            from ..modals.update_settings import is_check_due
            if is_check_due():
                self._check_for_updates(silent_if_current=True)
        except Exception:
            pass

    def _cmd_releases(self, arg: str = "") -> None:
        self.push_screen(ReleasesModal(), lambda _: None)


    def _cmd_update(self, arg: str = "", at_start: bool = False) -> None:
        """/update -> show what is new, ask, then run the same update `cmdai code --update` runs.

        `at_start` keeps quiet when there is nothing to offer. Both go through core.updater.run_update, so they cannot drift apart.
        The only difference is who draws the steps: the terminal animator on the
        CLI, a progress window here. Nothing on this path may print - escape
        codes on stdout land inside the rendered frame.
        """
        from ...core.components import (
            component_channel,
            default_update_names,
            list_components,
            save_component_channel,
        )
        from ...core.releases import write_pending_notice
        from ...core.updater import check_update, resolve_app_root, run_update
        from ..modals.update import TuiReporter, UpdateOfferModal, UpdateProgressModal
        from ..modals.update_settings import save_update_config

        if getattr(self, "_update_running", False):
            self.notify("An update is already running.", severity="warning", timeout=3.0)
            return
        if self.is_generating:
            self.notify("Finish the current turn before updating.", severity="warning", timeout=3.0)
            return

        arg_norm = str(arg or "").strip().lower()
        channels: Dict[str, str] = {}
        if arg_norm in ("demo", "beta"):
            # `/update demo` switches BOTH components; `/update cli demo` or
            # `/update web demo` switches only that one.
            for comp_name in ("cli", "web_ui"):
                try:
                    save_component_channel(self.settings, comp_name, "demo")
                except Exception:
                    pass
                channels[comp_name] = "demo"
            save_update_config({"channel": "demo"}, settings=self.settings)
        elif arg_norm in ("main", "stable"):
            for comp_name in ("cli", "web_ui"):
                try:
                    save_component_channel(self.settings, comp_name, "stable")
                except Exception:
                    pass
                channels[comp_name] = "stable"
            save_update_config({"channel": "stable"}, settings=self.settings)
        else:
            try:
                channels = {
                    c.name: component_channel(self.settings, c.name)
                    for c in list_components()
                }
            except Exception:
                channels = {"cli": "stable", "web_ui": "stable"}

        app_root = resolve_app_root(getattr(self.settings, "base_dir", None))
        names = default_update_names(app_root)
        self._update_running = True

        def _check() -> None:
            try:
                offer = check_update(app_root, components=names, channels=channels)
            except Exception as exc:
                self.call_from_thread(self._finish_update, None, str(exc))
                return
            self.call_from_thread(_ask, offer)

        def _ask(offer: Any) -> None:
            if not offer.items:
                self._update_running = False
                if offer.error and not at_start:
                    self.notify(offer.error, title="Update", severity="error", timeout=6.0)
                elif not at_start:
                    self.notify(f"CMDAI CODE is up to date ({offer.version_before}).", timeout=3.0)
                return
            self.push_screen(UpdateOfferModal(offer), lambda yes: _answer(offer, bool(yes)))

        def _answer(offer: Any, yes: bool) -> None:
            if not yes:
                self._update_running = False
                return
            if self.is_generating:
                self._update_running = False
                self.notify("Finish the current turn before updating.", severity="warning", timeout=3.0)
                return
            modal = UpdateProgressModal()
            self.push_screen(modal, lambda _: None)
            threading.Thread(target=_run, args=(offer, modal), daemon=True).start()

        def _run(offer: Any, modal: Any) -> None:
            reporter = TuiReporter(self, modal)
            try:
                result = run_update(
                    app_root,
                    reporter=reporter,
                    on_updated=write_pending_notice,
                    components=names,
                    channels=channels,
                    offer=offer,
                )
            except Exception as e:
                reporter.message(f"[#f85149]Update failed: {e}[/]")
                self.call_from_thread(self._finish_update, None, str(e))
                return
            self.call_from_thread(self._finish_update, result, "")

        if not at_start:
            self.notify("Checking for updates...", timeout=2.0)
        threading.Thread(target=_check, daemon=True).start()


    def _finish_update(self, result: Any, error: str) -> None:
        """Report the outcome once the updater's thread is done."""
        self._update_running = False
        if error:
            self.notify(f"Update failed: {error}", severity="error", timeout=6.0)
            return
        if result is None or not getattr(result, "ok", False):
            self.notify("Update failed. See the window for details.",
                        severity="error", timeout=6.0)
            return
        if result.changed or result.cli_updated:
            self.notify(f"{result.summary} - restart CMDAI CODE to run the new code.",
                        timeout=8.0)
        else:
            self.notify(result.summary, timeout=4.0)


    def show_user_actions(self, turn_id: int) -> None:
        from ..modals.actions import ActionMenuModal
        self.push_screen(
            ActionMenuModal(),
            lambda act: self._on_user_action_safe(act, turn_id),
        )

    def _on_user_action_safe(self, action: object, turn_id: int) -> None:
        """Run a card action without ever taking the whole app down.

        Textual calls the screen result callback synchronously, before the
        modal is popped.  An exception here used to propagate into the event
        loop and close the app (the revert path trips over paths outside the
        workspace).  A failed action now becomes a toast.
        """
        try:
            self._on_user_action(action, turn_id)
        except Exception as exc:
            try:
                self.notify(
                    f"Action failed: {exc}",
                    title="Message action",
                    severity="error",
                    timeout=5.0,
                )
            except Exception:
                pass


    def show_assistant_actions(self, turn_id: int) -> None:
        # Disabled: clicking model response does not show action menu (only user cards do)
        return


    def _restore_prompt_to_input(self, text: str) -> None:
        """Puts text back into the prompt input field and focuses it."""
        if not text:
            return
        try:
            target_input = None
            if self.in_chat_mode:
                try:
                    target_input = self.query_one("#prompt-input", AutoExpandingInput)
                except Exception:
                    pass
            if target_input is None:
                try:
                    target_input = self.query_one("#hero-prompt-input", AutoExpandingInput)
                except Exception:
                    try:
                        target_input = self.query_one("#prompt-input", AutoExpandingInput)
                    except Exception:
                        pass

            if target_input is not None:
                target_input.text = text
                lines = text.splitlines()
                last_row = max(0, len(lines) - 1)
                last_col = len(lines[-1]) if lines else 0
                target_input.cursor_location = (last_row, last_col)
                if hasattr(target_input, "_update_auto_height"):
                    target_input._update_auto_height()
                self.set_focus(target_input)
        except Exception:
            pass


    def _on_user_action(self, action: object, turn_id: int) -> None:
        if not action or int(turn_id) <= 0:
            return
        if action == "copy":
            try:
                text = next((str(m.get("content", "")) for m in self.messages if m.get("role") == "user" and int(m.get("turn_id") or -1) == int(turn_id)), "")
                if not text:
                    for t in self._transcript:
                        if isinstance(t, dict) and t.get("kind") == "user" and int(t.get("turn_id") or -1) == int(turn_id):
                            text = str(t.get("prompt", "") or t.get("content", "")).strip()
                            break
                if text and copy_text_to_clipboard(text):
                    self.notify("User message copied.", timeout=2.0)
            except Exception:
                pass
            return
        if action in ("revert", "delete"):
            if action == "revert":
                user_prompt = ""
                for m in self.messages:
                    if not isinstance(m, dict):
                        continue
                    try:
                        m_turn = int(m.get("turn_id") or -1)
                    except (TypeError, ValueError):
                        continue
                    if m.get("role") == "user" and m_turn == int(turn_id):
                        user_prompt = str(m.get("content", "")).strip()
                        break
                if not user_prompt:
                    for t in self._transcript:
                        if isinstance(t, dict) and t.get("kind") == "user" and int(t.get("turn_id") or -1) == int(turn_id):
                            user_prompt = str(t.get("prompt", "") or t.get("content", "")).strip()
                            break
                if not user_prompt:
                    try:
                        chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
                        for child in chat_scroll.children:
                            if isinstance(child, UserMessageCard) and int(getattr(child, "turn_id", -1)) == int(turn_id):
                                user_prompt = getattr(child, "prompt", "")
                                break
                    except Exception:
                        pass

                self._delete_turn(int(turn_id), keep_user=False, notify=False)
                if user_prompt:
                    self._restore_prompt_to_input(user_prompt)
                self.notify(f"Reverted turn {turn_id} — restoring files…", timeout=2.0)

                def _bg_revert() -> None:
                    err_msg = ""
                    reverted_list: List[str] = []
                    try:
                        reverted_list = self._revert_files(from_turn=int(turn_id))
                    except Exception as exc:
                        err_msg = str(exc)

                    def _done() -> None:
                        if err_msg:
                            self.notify(
                                f"Files could not be reverted: {err_msg}",
                                severity="warning",
                                timeout=4.0,
                            )
                        elif reverted_list:
                            self.notify(
                                f"Reverted {len(reverted_list)} file(s) from turn {turn_id}.",
                                timeout=2.5,
                            )

                    try:
                        self.call_from_thread(_done)
                    except Exception:
                        pass

                threading.Thread(target=_bg_revert, daemon=True).start()
            else:
                self._delete_turn(int(turn_id), keep_user=False)


    def _maybe_show_update_notice(self) -> None:
        """Show what changed, once, on the first launch after the version moved.

        Two ways in. The flag written by `cmdai code --update` is authoritative:
        it proves an update actually ran. The version comparison catches
        everything the flag misses - a `git pull` by hand, a tag switch, another
        installer - because it only compares against the last recorded launch.
        """
        try:
            from ...core.releases import (
                clear_pending_notice,
                detect_version_change,
                get_display_version,
                mark_version_seen,
                read_pending_notice,
                resolve_release_for_version,
            )

            pending = read_pending_notice()
            if pending:
                clear_pending_notice()
                version = pending.get("version", "")
                mark_version_seen(version)
            else:
                change = detect_version_change(get_display_version())
                if not change:
                    return
                version = change.get("version", "")

            release = resolve_release_for_version(version)
            if not release:
                # Nothing bundled and no way to say what changed. Stay quiet
                # rather than opening an empty window.
                return
            self.push_screen(UpdateNoticeModal(version=version, release=release))
        except Exception:
            pass


    def _build_base_system_prompt(self, vision: Optional[bool] = None, list_tools: bool = False) -> str:
        """Introduction of the system prompt: the user's own (/system) or the built-in one.

        list_tools adds the text-tag tool list. The agent instructions carry their
        own list, so it is needed only when those are switched off.
        """
        from ...core.system_prompts import get_active_system_prompt

        intro = (
            get_active_system_prompt(self.settings.config)
            or "You are CMDAI CODE, an AI coding assistant running on Windows."
        )
        head = f"{intro}\nCurrent working directory: {getattr(self, 'workdir', '.')}\n"
        if not list_tools:
            return head
        if vision is None:
            vision = self._model_supports_vision()
        try:
            disabled = {
                str(t).strip().lower()
                for t in (self.settings.config.get("disabled_tools") or [])
                if str(t).strip()
            }
        except Exception:
            disabled = set()

        tool_defs = [
            ("ls", "- <tool:ls path=\".\" /> : List files in directory"),
            ("read", "- <tool:read path=\"file.py\" lines=\"1-50\" /> : Read file contents"),
            ("glob", "- <tool:glob pattern=\"*.py\" dir=\".\" /> : Find files matching glob"),
            ("search", "- <tool:search query=\"text\" path=\".\" /> : Search text across files"),
            ("write", "- <tool:write path=\"file.py\">content</tool:write> : Create or overwrite file"),
            ("edit", "- <tool:edit path=\"file.py\"><old>exact_code</old><new>replacement_code</new></tool:edit> : Edit code"),
            ("command", "- <tool:command>shell_command</tool:command> : Run terminal command. To run in background: <tool:command background=\"true\">cmd</tool:command>"),
            ("fetch", "- <tool:web query=\"...\" /> or <tool:web url=\"...\" /> : Web search or page fetch"),
            ("todo", "- <tool:scratch action=\"add|done|clear\">step note</tool:scratch> : Update TODO queue"),
            ("ask", "- <tool:ask question=\"Question to user\" options=\"Option 1|Option 2|Option 3\" /> : Prompt user for choice/confirmation"),
            ("subagent", "- <tool:subagent name=\"Code Reviewer\" system=\"Inspect project files...\">task</tool:subagent> : Spawn subagent. To run in background: <tool:subagent background=\"true\" name=\"...\">task</tool:subagent>"),
            ("mcp", "- <tool:mcp /> : List MCP servers. Then <tool:mcp open server=\"NAME\" /> reveals that server's tools; call them as <tool:mcp__NAME__TOOL>{\"arg\":\"v\"}</tool:mcp__NAME__TOOL>"),
        ]
        tools_list = [desc for tname, desc in tool_defs if tname not in disabled]
        if vision:
            tools_list.append("- <tool:screenshot target=\"active_window\" /> : Capture screen or active window to PNG")
            tools_list.append("- <tool:vision image_path=\"file.png\" question=\"what to inspect\" /> : Inspect and analyze an image using vision")

        tools_str = "\n".join(tools_list)

        return f"{head}\nAVAILABLE XML TOOLS:\n{tools_str}\n"


    def _active_cap_model(self) -> Tuple[str, str]:
        """The model actually serving the current turn and its provider.

        In orchestrator mode `current_provider` stays ``orchestrator`` while the
        worker swaps in the planner/coder model. Capability checks must follow
        the swapped model; at idle they follow the last phase (planner on a
        fresh session).
        """
        runner = getattr(self, "agent_runner", None)
        prov = str(getattr(runner, "provider_id", "") or "")
        mod = str(getattr(runner, "model_id", "") or "")
        if getattr(self, "is_generating", False) and prov and mod and prov.lower() != "orchestrator":
            return mod, prov

        from ...core.model_labels import resolve_runtime_model

        phase = str(getattr(self, "_orch_phase", "plan") or "plan")
        prefer = "coder" if phase == "exec" else "planner"
        p, m, _label = resolve_runtime_model(
            self.current_provider, self.current_model_id, self.settings, prefer=prefer
        )
        return m, p


    def _refresh_vision_capability(self) -> bool:
        """Re-read the active provider's metadata before rejecting a vision call."""
        try:
            from ...core.capabilities import (
                get_model_capability,
                refresh_model_capability,
            )
            mod, prov = self._active_cap_model()
            if not mod or not prov:
                return False
            cap = None
            if prov not in ("orchestrator", "local_gguf", "localllmapi"):
                cap = refresh_model_capability(
                    prov, mod, self.settings.get_api_key(prov)
                )
            if cap is None:
                cap = get_model_capability(mod, prov)
            if cap is not None:
                self._cap = cap
            return bool(cap and cap.vision)
        except Exception:
            return False


    def _model_supports_vision(self) -> bool:
        """Whether the model currently loaded can accept images."""
        try:
            mod, prov = self._active_cap_model()
            if (mod, prov) == (self.current_model_id, self.current_provider):
                return bool(getattr(self._capability(), "vision", False))
            from ...core.capabilities import get_model_capability
            cap = get_model_capability(mod, prov)
            return bool(cap and cap.vision)
        except Exception:
            return False


    def _cmd_mcp(self, arg: str = "") -> None:
        parts = (arg or "").split()
        if self.mcp_client is None:
            self._feedback("[dim]MCP unavailable.[/dim]")
            return
        if len(parts) >= 2 and parts[0] == "restart":
            ok = self.mcp_client.restart(parts[1])
            self._feedback(f"[b #58a6ff]/mcp restart {parts[1]}:[/] {'connected' if ok else 'failed'}")
            return
        if len(parts) >= 2 and parts[0] == "logs":
            # The registry key is sanitized, so a server configured as
            # "my-server" is stored as "my_server". Looking up the raw
            # argument meant `/mcp logs my-server` always reported
            # "unknown server".
            key = sanitize_name(parts[1])
            srv = self.mcp_client.servers.get(key)
            if srv is None:
                known = ", ".join(self.mcp_client.server_names()) or "(none)"
                self._feedback(f"[b #58a6ff]/mcp logs:[/] [warn]no server named "
                               f"'{parts[1]}'[/]. Known: {known}")
                return
            logs = srv.stderr_log[-20:] or ["(stderr is empty)"]
            self._feedback("[b #58a6ff]/mcp logs:[/]\n" + "\n".join(logs))
            return
        # Bare /mcp opens a window. It is listed among the modal commands, so
        # printing a line of text here was the only entry in that list that
        # did not behave like the rest.
        from ..modals.mcp_servers import MCPServerModal
        self.push_screen(MCPServerModal(self.mcp_client, self.mcp_client.config_file()))


    def _subagent_target(self) -> Tuple[str, str]:
        """Which provider and model a subagent runs on.

        In Orchestrator mode the active provider is the orchestrator itself,
        which is not a model backend. Subagents therefore run on the preset's
        Coder; Planner is the fallback when no Coder is configured.
        """
        if getattr(self, "current_provider", "") == "orchestrator":
            try:
                preset = self.settings.get_orchestrator_preset(self.current_model_id)
            except Exception:
                preset = None
            if preset:
                prov = str(preset.get("coder_provider") or "").strip()
                mod = str(preset.get("coder_model") or "").strip()
                if not (prov and mod):
                    prov = str(preset.get("planner_provider") or "").strip()
                    mod = str(preset.get("planner_model") or "").strip()
                if prov and mod:
                    return (prov, mod)
            return ("", "")
        return (self.current_provider, self.current_model_id)


    def _cmd_modelinfo(self, arg: str = "") -> None:
        self.push_screen(InfoModal("Model info", self._build_modelinfo_body()))


    def _cmd_loader(self, arg: str = "") -> None:
        arg = (arg or "").strip().lower()
        if arg in ("cpu", "cuda", "vulkan"):
            self._on_loader_selected(arg)
        else:
            if arg:
                self.notify(
                    f"Unsupported loader '{arg}'. Choose cpu, cuda, or vulkan.",
                    title="Loader",
                    severity="warning",
                    timeout=3.5,
                )
            self.push_screen(LoaderModal(), self._on_loader_selected)


    def _find_model_file(self, model_id: str) -> str:
        try:
            from ...core.resource_limits import find_local_model_file
            m_dir = getattr(getattr(self, "gguf_loader", None), "models_dir", "models")
            return find_local_model_file(model_id, models_dir=m_dir, workdir=getattr(self, "workdir", ""))
        except Exception:
            return ""


    def _resolve_context_limit(self, prefer: Optional[str] = None) -> Tuple[int, bool, str]:
        """Resolve the window for the active phase (or an explicit phase).

        During a turn the runner already points at the phase model (planner in
        plan, coder in exec), so that answer is used. At idle, or when a phase
        is requested explicitly, the orchestrator preset is resolved first —
        otherwise ``provider="orchestrator"`` fell through to the 32k fallback.
        """
        try:
            from ...core.model_labels import resolve_runtime_model
            from ...core.resource_limits import resolve_context_limit

            runner = getattr(self, "agent_runner", None)
            r_prov = str(getattr(runner, "provider_id", "") or "")
            r_mod = str(getattr(runner, "model_id", "") or "")
            if (
                prefer is None
                and getattr(self, "is_generating", False)
                and r_prov and r_mod and r_prov.lower() != "orchestrator"
            ):
                prov, mod = r_prov, r_mod
            else:
                phase = str(prefer or getattr(self, "_orch_phase", "plan") or "plan")
                pref = "coder" if phase == "exec" else "planner"
                prov, mod, _label = resolve_runtime_model(
                    self.current_provider, self.current_model_id, self.settings, prefer=pref
                )

            def _lookup() -> Tuple[int, bool, str]:
                api_key = ""
                try:
                    api_key = self.settings.get_api_key(prov) if prov else ""
                except Exception:
                    api_key = ""
                m_dir = getattr(getattr(self, "gguf_loader", None), "models_dir", "models")
                return resolve_context_limit(
                    mod,
                    prov,
                    model_path=self._find_model_file(mod) or None,
                    api_key=api_key,
                    models_dir=m_dir,
                    workdir=getattr(self, "workdir", ""),
                )

            key = (str(prov), str(mod))
            if threading.get_ident() != getattr(self, "_ui_thread_id", None):
                # Asking again right after a failed lookup only delays the turn.
                known, stamp = getattr(self, "_context_limit_cache", {}).get(key, (None, 0.0))
                if known and not known[1] and time.monotonic() - stamp <= self._CONTEXT_LIMIT_TTL:
                    return known
                return _lookup()
            return self._context_limit_for_ui(key, _lookup)
        except Exception:
            return 8192, False, "fallback"


    _CONTEXT_LIMIT_TTL = 60.0

    def _context_limit_for_ui(self, key: Tuple[str, str], lookup: Any) -> Tuple[int, bool, str]:
        """The last known window; a missing or old one is refreshed in the background.

        The lookup asks the provider over the network. The status bar needs this
        number several times a second, so doing that here froze the whole
        interface while a custom provider was selected.
        """
        cache = self.__dict__.setdefault("_context_limit_cache", {})
        pending = self.__dict__.setdefault("_context_limit_pending", set())
        known, stamp = cache.get(key, (None, 0.0))
        if (known is None or time.monotonic() - stamp > self._CONTEXT_LIMIT_TTL) and key not in pending:
            pending.add(key)

            def _store(result: Tuple[int, bool, str]) -> None:
                pending.discard(key)
                cache[key] = (result, time.monotonic())
                if known is None or known[0] != result[0]:
                    self._tok_max_ctx_cache = None
                    self._update_bottom_token_bar(force=True)

            def _run() -> None:
                try:
                    result = lookup()
                except Exception:
                    result = known or (8192, False, "fallback")
                try:
                    self.call_from_thread(_store, result)
                except Exception:
                    pending.discard(key)

            threading.Thread(target=_run, daemon=True, name="cmdai-context-limit").start()
        return known or (128000, False, "pending")


    def _dynamic_limit(self, prefer: Optional[str] = None) -> int:
        limit, _, _ = self._resolve_context_limit(prefer=prefer)
        return limit


    def _build_modelinfo_body(self) -> str:
        import psutil
        from ...core.capabilities import budget_for, clamp_effort, normalize_level
        from ...core.resource_limits import (
            estimate_kv_cache_bytes_per_token,
            read_gguf_metadata,
        )

        vm = psutil.virtual_memory()
        total_ram_gb = vm.total / (1024**3)
        avail_ram_gb = vm.available / (1024**3)

        model_file = self._find_model_file(self.current_model_id) if (
            self.current_provider == "local_gguf"
        ) else ""
        if model_file and os.path.exists(model_file):
            meta = read_gguf_metadata(model_file)
            model_size_gb = float(meta.get("file_size_gb", 0.0) or 0.0)
            ram_after_model = max(0.5, avail_ram_gb - model_size_gb)
            cache_budget_70 = ram_after_model * 0.70
            bytes_per_tok = estimate_kv_cache_bytes_per_token(meta)
            tokens_70_ram = int(cache_budget_70 * (1024**3) / bytes_per_tok)
        else:
            cache_budget_70 = max(0.5, (avail_ram_gb * 0.70))
            tokens_70_ram = int(cache_budget_70 * 128_000)

        dyn_limit, known, _ = self._resolve_context_limit()
        cap = self._capability()
        gen = self.settings.config.get("generation", {})
        active_reasoning = normalize_level(gen.get("reasoning_level")) or (
            cap.default_level if cap else ""
        )

        lines = [
            f"[dim]name[/]         [b white]{self._display_model_name(self.current_model_id, self.current_provider)}[/]",
            f"[dim]provider[/]     {self.current_provider}",
            f"[dim]loader[/]       {self.settings.config.get('active_loader', 'cpu')}",
            f"[dim]code agent[/]   {'[b #3fb950]ON[/]' if self.settings.config.get('agent', {}).get('enabled', True) else '[dim]OFF[/]'}",
        ]

        gguf = getattr(self, "gguf_loader", None)
        if gguf and getattr(gguf, "current_model_path", None):
            actual_loader = getattr(gguf, "current_loader", None) or self.settings.config.get("active_loader", "cpu")
            lines += [
                f"[dim]engine[/]       GGUF Engine ({actual_loader})",
                f"[dim]file path[/]    {gguf.current_model_path}",
            ]

        lines.append("\n[bold white]Thinking & Reasoning Support:[/]")
        if cap and cap.thinking:
            # `budget_for`, not `BUDGET_MAP[level]`. This line read the fixed
            # ladder directly, so a local model was shown `32,768` next to a
            # level whose request carried a sixth of that.
            budget = budget_for(
                self.current_provider, active_reasoning, cap.context_limit
            )
            lines += [
                f"  [b #58a6ff]•[/] [dim]thinking[/]     [b #3fb950]Supported[/]",
                f"  [b #58a6ff]•[/] [dim]levels[/]       {', '.join(cycle_order(cap.levels))}",
                f"  [b #58a6ff]•[/] [dim]active level[/] [b white]{active_reasoning}[/]",
                f"  [b #58a6ff]•[/] [dim]budget[/]       [b #bc8cff]{budget:,} tokens[/]",
                f"  [b #58a6ff]•[/] [dim]api effort[/]   {clamp_effort(active_reasoning)}",
                f"  [b #58a6ff]•[/] [dim]param style[/]  {cap.param_style}",
            ]
            if cap.param_style == "variant":
                # A variant is a name the server recognises. No token count is
                # sent with it, so printing a budget implies one is.
                lines.append(
                    "  [dim]• the level goes out as a variant name; "
                    "no token budget is sent[/]"
                )
        else:
            lines.append("  [dim]• thinking:     Not supported for this model[/dim]")

        lines.append("\n[bold white]Context & Hardware Safety (70% RAM Rule):[/]")
        safe = f"[b #58a6ff]{dyn_limit:,} tokens[/]" if known else (
            f"[b #58a6ff]{dyn_limit:,}[/] [dim]fallback - nobody published this window[/]"
        )
        lines += [
            f"  [b #58a6ff]•[/] [dim]safe context[/] {safe}",
            f"  [b #58a6ff]•[/] [dim]system ram[/]   {total_ram_gb:.1f} GB total · {avail_ram_gb:.1f} GB free",
            f"  [b #58a6ff]•[/] [dim]70% cache[/]    {cache_budget_70:.1f} GB safe headroom (~{tokens_70_ram:,} tokens max)",
        ]

        lines.append("\n[bold white]Generation Parameters:[/]")
        lines.append(
            f"  [b #58a6ff]•[/] temp {gen.get('temperature', 0.6)} · "
            f"top_p {gen.get('top_p', 0.95)} · "
            f"max_tokens {gen.get('max_tokens', 2048)}"
        )
        return "\n".join(lines)


    def _cmd_tools(self, arg: str = "") -> None:
        from ..modals.tools import ToolsModal
        self.push_screen(ToolsModal())


    def _cmd_status(self, arg: str = "") -> None:
        self.push_screen(InfoModal("Workspace Status", self._build_status_body()))


    @staticmethod
    def _is_silent_tool_call(tool_name: str, target: str = "") -> bool:
        """True for tool calls that run but should not draw a card.

        Only one case: a bare `<tool:mcp />`, which asks which MCP servers
        exist. It does no work, it fires on nearly every MCP turn, and the
        answer is one keystroke away in the /mcp window. Drawing a card for it
        buried the real tool calls.

        Deliberately not silent:
          * `<tool:mcp open server="X" />` - returns that server's tool
            schemas, the step the model actually needs to see happen
          * `<tool:mcp__server__tool>` - a real call
        """
        name = str(tool_name or "").strip().lower()
        return name in ("mcp", "mcps") and not str(target or "").strip()


    def _build_status_body(self) -> str:
        agent_on = self.settings.config.get("agent", {}).get("enabled", True)
        cap = self._capability()
        lines = [
            f"[dim]Workspace:[/]    [b white]{self.workdir}[/]",
            f"[dim]Active Model:[/] [b #58a6ff]{self._display_model_name(self.current_model_id, self.current_provider)}[/]",
            f"[dim]Provider:[/]     {self.current_provider}",
            f"[dim]Loader:[/]       {self.settings.config.get('active_loader', 'cpu')}",
            f"[dim]Code Agent:[/]   {'[b #3fb950]ENABLED[/]' if agent_on else '[dim]DISABLED[/]'}",
            f"[dim]Current View:[/] {'Chat view' if self.in_chat_mode else 'Hero view'}",
            f"[dim]History:[/]      {len(self.messages)} turns",
            f"[dim]Generating:[/]   {'[b #f0883e]IN PROGRESS[/]' if self.is_generating else '[dim]IDLE[/]'}",
        ]

        # Whether this model reasons is detected, so the line is a fact about
        # the model rather than a preference. Ctrl+T walks what is listed here.
        if cap and cap.thinking:
            levels = cycle_order(cap.levels)
            lines.append(
                f"[dim]Thinking:[/]     [b #58a6ff]{self.thinking_level or cap.default_level}[/]"
                f" [dim]({'/'.join(levels)} - Ctrl+T)[/]"
            )
        else:
            lines.append("[dim]Thinking:[/]     [dim]not available for this model[/]")

        if hasattr(self, "stats"):
            lines.append(f"[dim]Total Tokens:[/] {self.stats.get('total_tokens', 0)}")
            lines.append(f"[dim]Tool Calls:[/]   {self.stats.get('tool_calls', 0)}")
        return "\n".join(lines)


    def _cmd_init(self, arg: str = "") -> None:
        if self.is_generating:
            self.notify("Generation in progress — wait or press Esc first.", title="Init", severity="warning", timeout=3.0)
            return
        if not self.in_chat_mode:
            self._switch_to_chat()
        target = f" ({arg})" if arg else ""
        prompt = f"Inspect project structure{target} and create AGENTS.md with architecture overview, file hierarchy, project instructions, and next steps."
        self._handle_submit(prompt, from_hero=False)


    def _cmd_run(self, arg: str = "") -> None:
        arg = (arg or "").strip()
        if arg:
            self.execute_terminal_command(arg)
        else:
            self._feedback("Usage: [b]/cmd <command>[/] (e.g. [dim]/cmd dir[/] or [dim]/cmd git status[/])")


    def _spawn_terminal_window(self, script_path: str, title: str, *args: str) -> Any:
        import subprocess
        clean_args = [normalize_separators(str(a)).rstrip(os.sep) for a in args if str(a).strip()]
        flags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
        src_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        env = os.environ.copy()
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{prev_pp}" if prev_pp else src_dir
        return subprocess.Popen(
            [sys.executable, script_path, *clean_args],
            creationflags=flags,
            cwd=self.workdir,
            env=env,
        )


    def _cmd_checkpoints(self, arg: str = "") -> None:
        from ..modals.checkpoints import CheckpointsModal
        self.push_screen(CheckpointsModal(workdir=self.workdir))


    def _git_window(self, view: str = "diff") -> None:
        """Open the git branches modal or single-file diff in the upgraded editor."""
        if view == "diff":
            self._open_diff_window()
            return
        from ..modals.git_modal import GitBranchesModal
        self.push_screen(GitBranchesModal(workdir=self.workdir))


    def _new_subagent_block(self, card: Any, role: str, goal: str, system: str, index: int, total: int, subagent_id: str = "") -> Any:
        """Create one chat marker for a subagent and label it with its role."""
        def _create():
            try:
                card.finish_thinking()
            except Exception:
                pass
            blk = card.add_tool("subagent", "starting", allow_concurrent=True)
            if blk is not None:
                if subagent_id:
                    blk.subagent_id = subagent_id
                blk.subagent_role = role
                blk.subagent_goal = goal
                blk.subagent_system = system
                blk.subagent_index = index
                blk.subagent_total = total
                blk.subagent_live_tool = "starting"
                blk.subagent_started = time.monotonic()
                blk.update_header()
            return blk

        try:
            if threading.current_thread() is threading.main_thread():
                block = _create()
            else:
                block = self.call_from_thread(_create)
        except Exception:
            return None
        if block is None:
            return None
        try:
            if subagent_id:
                block.subagent_id = subagent_id
            block.subagent_role = role
            block.subagent_goal = goal
            block.subagent_system = system
            block.subagent_index = index
            block.subagent_total = total
            if threading.current_thread() is threading.main_thread():
                self._scroll_chat_to_end_if_enabled()
            else:
                self.call_from_thread(self._scroll_chat_to_end_if_enabled)
        except Exception:
            pass
        return block


    def _open_shared_teams_window(self, active_team: str) -> None:
        """Open TeamWorkspaceModal in the same CMDAI window (in-memory, zero subprocess/JSON overhead)."""
        from ..modals.team_workspace import TeamWorkspaceModal

        sid = str(getattr(self, "current_session_id", "") or "default")
        blocks_by_team: Dict[str, List[Any]] = {}
        card = getattr(self, "_current_assistant_card", None)
        if card is not None:
            for tb in (getattr(card, "tool_blocks", None) or []):
                tnm = str(getattr(tb, "subagent_team", "") or "").strip()
                if tnm:
                    blocks_by_team[tnm] = list(getattr(tb, "team_member_blocks", None) or [])
        self.push_screen(
            TeamWorkspaceModal(
                team_name=active_team,
                session_id=sid,
                member_blocks=blocks_by_team.get(active_team, []),
                teams_blocks=blocks_by_team,
            )
        )

    def action_open_teams_hub(self) -> None:
        """Open the shared Teams terminal window (Ctrl+T)."""
        try:
            from ...agent.subagents.team_board import TeamBoardRegistry

            sid = str(getattr(self, "current_session_id", "") or "default")
            boards = TeamBoardRegistry.get_instance().list_session_boards(sid)
            if not boards:
                self.notify("No active teams in this session.", title="Teams (Ctrl+T)", timeout=2.0)
                return
            self._open_shared_teams_window("All Teams")
        except Exception as e:
            self.notify(f"Cannot open Teams Hub: {e}", severity="error")

    def _open_subagent_chat(self, block: Any, siblings_override: Optional[List[Any]] = None) -> None:
        """Push the subagent chat (or open/switch the shared Teams modal for a team block)."""
        team_name = str(getattr(block, "subagent_team", "") or "").strip()
        if team_name and siblings_override is None:
            try:
                self._open_shared_teams_window(team_name)
                return
            except Exception as e:
                self.notify(f"Cannot open team window: {e}", severity="error")
                return
        try:
            from ..modals.subagent_chat import SubagentChatModal
        except Exception as e:
            self.notify(f"Cannot load subagent chat: {e}", severity="error")
            return
        try:
            if siblings_override is not None:
                siblings = list(siblings_override)
            else:
                card = next((a for a in getattr(block, "ancestors", []) if isinstance(a, AssistantTurnCard)), None)
                if card is None:
                    card = self._current_assistant_card
                siblings = [b for b in getattr(card, "tool_blocks", []) if getattr(b, "subagent_role", "") or (getattr(b, "tool_name", "") or "").lower() in ("subagent", "task")] if card else []
            if not siblings or block not in siblings:
                siblings = [block]
            try:
                idx = siblings.index(block) + 1
            except ValueError:
                idx = 1
            from ...agent.tasks import BackgroundTaskManager
            _bg_mgr_chat = BackgroundTaskManager.get_instance()
            agents = []
            for b in siblings:
                b_sid = getattr(b, "subagent_id", "")
                jsonl_p = str(getattr(b, "stream_jsonl_path", "") or "").strip()
                b_info = _bg_mgr_chat.get_subagent(b_sid) if b_sid else None
                res_d = getattr(b, "result_data", {}) or {}
                if isinstance(res_d, dict) and not b_info and res_d.get("subagent_id"):
                    b_info = _bg_mgr_chat.get_subagent(res_d["subagent_id"])
                evs = list(getattr(b, "subagent_events", []) or [])
                nts = list(getattr(b, "subagent_notes", []) or [])
                fnds = list(getattr(b, "subagent_findings", []) or [])
                hsty = list(getattr(b, "subagent_history", []) or [])
                summ = str(res_d.get("summary", "") or (b_info.get("result", "") if b_info else "") or "")
                started = getattr(b, "subagent_started", None)
                live_elapsed = max(0.0, time.monotonic() - float(started)) if started else 0.0
                wall_elapsed = 0.0
                if isinstance(b_info, dict):
                    started_wall = float(b_info.get("start_time") or 0.0)
                    if started_wall > 0:
                        wall_elapsed = max(0.0, time.time() - started_wall)
                elapsed_val = max(
                    float(getattr(b, "subagent_elapsed", 0.0) or 0.0),
                    float(b_info.get("elapsed", 0.0) if b_info else 0.0),
                    live_elapsed,
                    wall_elapsed,
                )
                # thinking_elapsed is a reasoning-phase duration measured by the
                # window from stream timestamps; it must not be inflated to the
                # subagent's total runtime (that made a finished "Thinking" row
                # keep counting).
                think_val = float(getattr(b, "subagent_thinking_elapsed", 0.0) or 0.0)
                if b_info and isinstance(b_info, dict):
                    if b_info.get("events") and len(b_info["events"]) > len(evs):
                        evs = list(b_info["events"])
                    if b_info.get("notes") and len(b_info["notes"]) > len(nts):
                        nts = list(b_info["notes"])
                    if b_info.get("findings") and len(b_info["findings"]) > len(fnds):
                        fnds = list(b_info["findings"])
                    if b_info.get("history") and len(b_info["history"]) > len(hsty):
                        hsty = list(b_info["history"])
                agents.append({
                    "subagent_id": b_sid,
                    "role": getattr(b, "subagent_role", "") or getattr(b, "target", "") or "Subagent",
                    "goal": getattr(b, "subagent_goal", "") or (b_info.get("task") if b_info else "") or "",
                    "system_prompt": getattr(b, "subagent_system", "") or "",
                    "summary": summ,
                    "history": hsty,
                    "findings": fnds,
                    "notes": nts,
                    "events": evs,
                    "status": getattr(b, "subagent_status", "running" if getattr(b, "tool_running", False) else "completed"),
                    "elapsed": elapsed_val,
                    "thinking_elapsed": think_val,
                    "tokens": int(getattr(b, "subagent_tokens", 0) or 0),
                    "error": getattr(b, "error_msg", "") if getattr(b, "has_error", False) else "",
                    "thinking": str(getattr(b, "thinking", "") or (b_info.get("thinking") if b_info else "") or ""),
                    "stream": getattr(b, "subagent_stream", None) or (b_info.get("stream") if b_info else None),
                    "stream_jsonl_path": jsonl_p,
                })
            running = bool(getattr(block, "tool_running", False))
            try:
                from ...agent.tasks import BackgroundTaskManager
                _bid = str(getattr(block, "subagent_id", "") or "")
                _binfo = BackgroundTaskManager.get_instance().get_subagent(_bid) if _bid else None
                if isinstance(_binfo, dict) and str(_binfo.get("status", "")).lower() == "running":
                    running = True
                    block.tool_running = True
                    block.subagent_status = "running"
            except Exception:
                pass
            current_agent = agents[idx - 1] if agents else {}
            goal_val = (
                str(getattr(block, "subagent_goal", "") or "").strip()
                or str(current_agent.get("goal") or "").strip()
            )
            if not goal_val:
                for msg in list(current_agent.get("history") or []):
                    if isinstance(msg, dict) and msg.get("role") == "user":
                        cand = str(msg.get("content") or "").strip()
                        if cand and not cand.startswith("[tool:"):
                            goal_val = cand[:500]
                            break
            self.push_screen(SubagentChatModal(
                role=getattr(block, "subagent_role", "") or getattr(block, "target", "") or "Subagent",
                goal=goal_val,
                system_prompt=getattr(block, "subagent_system", "") or "",
                history=list(getattr(block, "subagent_history", []) or list(current_agent.get("history") or [])),
                findings=list(getattr(block, "subagent_findings", []) or list(current_agent.get("findings") or [])),
                agent_index=idx,
                agent_total=len(agents),
                agents=agents,
                live_agent=block if running else None,
                live_agents=siblings,
                thinking=str(getattr(block, "thinking", "") or ""),
            ))
        except Exception as e:
            self.notify(f"Could not open subagent view: {e}", severity="error")


    def _cmd_git(self, arg: str = "") -> None:
        """/git -> the git window: changed files, diff and the commit bar."""
        self._git_window("diff")


    def _cmd_branches(self, arg: str = "") -> None:
        """/branches -> the same window, straight into the branch list."""
        self._git_window("git")


    def _cmd_branch(self, arg: str = "") -> None:
        arg = (arg or "").strip()
        if not arg:
            self._cmd_branches()
            return
        import subprocess
        try:
            res = subprocess.run(["git", "checkout", "-b", arg], cwd=self.workdir, capture_output=True, text=True)
            if res.returncode == 0:
                self.notify(f"Created and checked out branch: {arg}", severity="information")
            else:
                self.notify(f"Git: {res.stderr.strip() or res.stdout.strip()}", severity="warning")
        except Exception as e:
            self.notify(f"Failed to create branch: {e}", severity="error")


    def _cmd_fork(self, arg: str = "") -> None:
        self._cmd_branch(arg)


    def _cmd_diff(self, arg: str = "") -> None:
        """/diff [file] -> open the upgraded editor in single-file diff mode."""
        self._open_diff_window(arg)


    def _on_diff_closed(self, action: Any) -> None:
        if action == "commit":
            self.push_screen(CommitModal(self.workdir), self._on_commit_done)


    def _cmd_editor(self, arg: str = "") -> None:
        arg = (arg or "").strip()
        target_path = os.path.join(self.workdir, arg) if arg else self.workdir
        try:
            editor_py = self._get_editor_main_path()
            self._spawn_terminal_window(editor_py, "CMDAI CODE Editor", target_path)
        except Exception as e:
            self.notify(f"Failed to launch editor: {e}", severity="error")


    def _cmd_revert(self, arg: str = "") -> None:
        """/revert or /undo: revert files and remove user + model messages/cards from revert point onwards."""
        if self.is_generating:
            self.notify("Generation in progress — stop it first (Esc).", severity="warning", timeout=2.5)
            return

        arg = (arg or "").strip()
        target_turn = -1
        if arg.isdigit():
            target_turn = int(arg)
        else:
            # Revert the last user turn if no turn number is passed
            for m in reversed(self.messages):
                if m.get("role") == "user":
                    target_turn = int(m.get("turn_id") or -1)
                    break

        if target_turn > 0:
            user_prompt = ""
            for m in self.messages:
                if m.get("role") == "user" and int(m.get("turn_id") or -1) == int(target_turn):
                    user_prompt = str(m.get("content", "")).strip()
                    break
            reverted = self._revert_files(from_turn=target_turn)
            self._delete_turn(target_turn, keep_user=False, notify=False)
            if user_prompt:
                self._restore_prompt_to_input(user_prompt)
            if reverted:
                self.notify(f"Reverted turn {target_turn} and {len(reverted)} file(s).", timeout=2.5)
            else:
                self.notify(f"Reverted turn {target_turn} (no file modifications).", timeout=2.0)
        else:
            reverted = self._revert_files(from_turn=self._turn_counter if self._turn_counter > 0 else -1)
            if self._turn_counter > 0:
                user_prompt = ""
                for m in self.messages:
                    if m.get("role") == "user" and int(m.get("turn_id") or -1) == int(self._turn_counter):
                        user_prompt = str(m.get("content", "")).strip()
                        break
                self._delete_turn(self._turn_counter, keep_user=False, notify=False)
                if user_prompt:
                    self._restore_prompt_to_input(user_prompt)
            if reverted:
                self.notify(f"Reverted {len(reverted)} file(s).", timeout=2.5)
            else:
                self.notify("Nothing to revert.", timeout=2.0)


    def _revert_session_files(self, arg: str = "") -> None:
        self._cmd_revert(arg)


    def _cmd_test(self, arg: str = "") -> None:
        arg = (arg or "").strip()
        if arg:
            test_cmd = arg
        elif os.path.exists(os.path.join(self.workdir, "pytest.ini")) or os.path.exists(os.path.join(self.workdir, "tests")):
            test_cmd = "python -m pytest"
        elif os.path.exists(os.path.join(self.workdir, "package.json")):
            test_cmd = "npm test"
        elif os.path.exists(os.path.join(self.workdir, "Cargo.toml")):
            test_cmd = "cargo test"
        elif os.path.exists(os.path.join(self.workdir, "go.mod")):
            test_cmd = "go test ./..."
        else:
            test_cmd = "python -m unittest discover"

        self.notify(f"Running test suite: {test_cmd}", severity="information")
        self.execute_terminal_command(test_cmd)


    def _cmd_commit(self, arg: str = "") -> None:
        arg = (arg or "").strip()
        self.push_screen(CommitModal(self.workdir, suggested_msg=arg), self._on_commit_done)


    def _on_commit_done(self, msg: Optional[str]) -> None:
        if msg:
            self._feedback(f"[b #3fb950]✔ Committed successfully:[/] [white]{msg}[/]")


    def _cmd_review(self, arg: str = "") -> None:
        if self.is_generating:
            self.notify("Generation in progress — wait or press Esc first.", severity="warning")
            return
        if not self.in_chat_mode:
            self._switch_to_chat()
        target = f" ({arg})" if arg else ""
        prompt = f"Perform a comprehensive code review of recent changes (git diff){target}: check security, potential bugs, performance, and code quality."
        self._handle_submit(prompt, from_hero=False)


    def _cmd_plan(self, arg: str = "") -> None:
        current_tasks = []
        for step in (getattr(self.agent_ctx, "todo_list", None) or []):
            if isinstance(step, dict):
                current_tasks.append((bool(step.get("done")), str(step.get("text", "")).strip()))
            else:
                current_tasks.append((False, str(step).strip()))
        current_tasks = [t for t in current_tasks if t[1]]

        def _on_plan_changed(new_tasks):
            todo_steps = [{"text": t[1], "done": t[0]} for t in new_tasks]
            self.agent_ctx.todo_list = todo_steps
            self._on_todo_updated([t[1] for t in new_tasks if not t[0]])

        self.push_screen(PlanModal(tasks=current_tasks, on_change=_on_plan_changed, workdir=self.workdir), self._on_plan_closed)


    def _on_plan_closed(self, result: Any) -> None:
        if isinstance(result, list):
            todo_steps = [{"text": t[1], "done": t[0]} for t in result]
            self.agent_ctx.todo_list = todo_steps
            self._on_todo_updated([t[1] for t in result if not t[0]])


    def _plan_steps(self) -> List[Dict[str, Any]]:
        """The agent's checklist as `{"text", "done"}` rows."""
        rows: List[Dict[str, Any]] = []
        for step in (getattr(self.agent_ctx, "todo_list", None) or []):
            if isinstance(step, dict):
                rows.append({
                    "text": str(step.get("text", "")).strip(),
                    "done": bool(step.get("done")),
                })
            else:
                rows.append({"text": str(step).strip(), "done": False})
        return [r for r in rows if r["text"]]


    def _save_plan_to_file(self) -> int:
        """No-op: tasks/plans are purely managed in memory/session without .md files."""
        return 0


    def _persist_plan_after_turn(self) -> int:
        """No-op: tasks/plans are purely managed in memory/session without .md files."""
        return 0


    def _load_plan_from_file(self) -> int:
        """No-op: tasks/plans are purely managed in memory/session without .md files."""
        return 0


    def _cmd_implement(self, arg: str = "") -> None:
        """`/implement` - switch to code mode and execute the plan checklist.

        The opencode way round: plan first, build after. The checklist made in
        PLAN mode stays in the agent context, so the agent already knows what
        the work order is - it only needs a mode where writing is allowed.
        """
        if self.is_generating:
            self.notify(
                "Generation in progress - stop it first (Esc).",
                severity="warning",
                timeout=2.5,
            )
            return

        pending = [s for s in self._plan_steps() if not s.get("done")]
        if not pending:
            # A restart empties the context, not the file.
            self._load_plan_from_file()
            pending = [s for s in self._plan_steps() if not s.get("done")]
        if not pending:
            self.notify(
                "No plan to implement. Use /mode plan, let the agent make a plan, then /implement.",
                severity="warning",
                timeout=3.5,
            )
            return

        # The same switch /mode code does, so the choice survives a restart.
        self.agent_mode = "code"
        self.settings.config.setdefault("agent", {})["mode"] = self.agent_mode
        self.settings.save_config()
        self.agent_ctx.mode = self.agent_mode
        self._update_meta_bars()

        # The checklist lives in the context, not in the prompt, so the steps go
        # into the message itself. Without them a plan resumed from the file
        # would be invisible to the model - the todo tool only reports the list
        # back when it is called. Indices are the ones `tool_scratch` uses
        # (0-based), because that is what "done" takes.
        indexed = "\n".join(
            f"{i}. {s['text']}"
            for i, s in enumerate(self._plan_steps())
            if not s.get("done")
        )
        extra = f"\nDodatkowe wytyczne: {arg.strip()}" if arg.strip() else ""
        self._handle_submit(
            "Zaimplementuj plan z checklisty krok po kroku:\n"
            f"{indexed}\n"
            "Po ukończeniu każdego kroku oznacz go przez "
            "<tool:todo action=\"done\" index=\"N\" />, gdzie N to numer kroku "
            "z listy powyżej. Na końcu zweryfikuj wynik."
            f"{extra}",
            from_hero=False,
        )


    def _cmd_debug(self, arg: str = "") -> None:
        from ...agent.verifier import scan_project_bugs
        report = scan_project_bugs(self.workdir)
        scanned = report.get("scanned_files", 0)
        errors = report.get("errors", {})
        if not errors:
            self._feedback(f"[b #3fb950]✔ Debug Syntax Check Passed![/] Scanned [b]{scanned}[/] files with [b #3fb950]0 errors[/].")
        else:
            lines = [f"[b #f85149]⚠️ Syntax Errors Detected[/] ({len(errors)} file(s) with errors out of {scanned} scanned):\n"]
            for fpath, errs in errors.items():
                lines.append(f"[b white]• {fpath}[/]")
                for e in errs:
                    lines.append(f"  [#f85149]{e}[/]")
            self._feedback("\n".join(lines))


    def _cmd_index(self, arg: str = "") -> None:
        try:
            from ...indexer.ast_indexer import ProjectIndexer
            indexer = ProjectIndexer(self.workdir)
            stats = indexer.index_all()
            self.notify("Workspace indexed successfully.", title="Index", timeout=2.5)
        except Exception as e:
            self.notify(f"Indexing failed: {e}", title="Index", severity="error", timeout=4.0)


    def _cmd_context(self, arg: str = "") -> None:
        from ...core.model_labels import resolve_runtime_model

        phase = str(getattr(self, "_orch_phase", "plan") or "plan")
        prefer = "coder" if phase == "exec" else "planner"
        prov, mod, label = resolve_runtime_model(
            self.current_provider, self.current_model_id, self.settings, prefer=prefer
        )
        max_ctx = self._dynamic_limit(prefer=phase)

        def _on_context_close(updated_pinned: Optional[Dict[str, str]] = None) -> None:
            if updated_pinned is not None:
                self.pinned_files = updated_pinned
                cnt = len(self.pinned_files)
                self.notify(f"Context updated ({cnt} file{'s' if cnt != 1 else ''} pinned)", timeout=2.5)
        self.push_screen(
            ContextInspectorModal(
                model_id=mod,
                system_prompt=getattr(self, "_last_system_content", "") or self.system_prompt,
                messages=self.messages,
                pinned_files=dict(self.pinned_files),
                max_context=max_ctx,
                provider=prov,
                display_name=label,
                workdir=self.workdir,
                session_stats=dict(self.stats or {}),
            ),
            _on_context_close,
        )


    def _cmd_export(self, arg: str = "") -> None:
        target_path = normalize_separators(arg.strip()) if arg else ""
        if not target_path:
            exports_dir = os.path.join(self.workdir, "exports")
            os.makedirs(exports_dir, exist_ok=True)
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            target_path = os.path.join(exports_dir, f"session_{ts}.html")
        elif not os.path.isabs(target_path):
            target_path = os.path.join(self.workdir, target_path)

        try:
            out_file = export_session_to_html(
                session_id=self.current_session_id or "default",
                messages=self.messages,
                stats=self.stats,
                model_id=self.current_model_id,
                workdir=self.workdir,
                output_path=target_path,
            )
            rel = os.path.relpath(out_file, self.workdir)
            if self.is_running:
                self._feedback(f"[b #3fb950]Session exported successfully:[/] [b white]{rel}[/]")
                self.notify(f"Exported to {rel}", timeout=3.5)
            send_desktop_notification("CMDAI CODE", f"Session exported: {rel}")
        except Exception as e:
            if self.is_running:
                self._feedback(f"[#f85149]Failed to export session:[/] {e}")


    def _cmd_add(self, arg: str = "") -> None:
        arg = normalize_separators((arg or "").strip())
        if arg and os.path.isfile(os.path.join(self.workdir, arg)):
            self._add_file_to_context(arg)
        else:
            try:
                target_dir = os.path.normpath(self.workdir)
                if arg and os.path.isdir(os.path.join(self.workdir, arg)):
                    target_dir = os.path.normpath(os.path.join(self.workdir, arg))
                os.startfile(target_dir)
                self._feedback(f"[b #58a6ff]•[/] Opened Windows Explorer in: [b white]{target_dir}[/]")
            except Exception as e:
                self.notify(f"Failed to open Windows Explorer: {e}", severity="error")


    def _on_file_selected_for_add(self, rel_path: Optional[str]) -> None:
        if rel_path:
            self._add_file_to_context(rel_path)


    def _add_file_to_context(self, rel_path: str) -> None:
        rel_path = normalize_separators(rel_path)
        full_p = os.path.join(self.workdir, rel_path) if not os.path.isabs(rel_path) else rel_path
        if not os.path.exists(full_p):
            self._feedback(f"[#f85149]File not found:[/] {rel_path}")
            return

        try:
            with open(full_p, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            clean_rel = to_posix(os.path.relpath(full_p, self.workdir))
            self.pinned_files[clean_rel] = content
            lines = len(content.splitlines())
            self._feedback(f"[b #3fb950]+ Pinned to context:[/] [b white]{clean_rel}[/] [dim]({lines} lines)[/dim]")
        except Exception as e:
            self._feedback(f"[#f85149]Error reading file:[/] {e}")


    def _cmd_drop(self, arg: str = "") -> None:
        arg = to_posix((arg or "").strip())

        if not self.pinned_files:
            self._feedback("[dim]No files currently pinned in context.[/dim]")
            return

        if not arg or arg.lower() == "all":
            cnt = len(self.pinned_files)
            self.pinned_files.clear()
            self._feedback(f"[b #f0883e]- Unpinned all {cnt} files from context.[/]")
            return

        matched = [k for k in self.pinned_files if arg.lower() in k.lower()]
        if matched:
            for k in matched:
                del self.pinned_files[k]
            self._feedback(f"[b #f0883e]- Unpinned from context:[/] {', '.join(matched)}")
        else:
            self._feedback(f"[dim]File not pinned:[/] {arg} (pinned: {', '.join(self.pinned_files.keys())})")


    def _cmd_cd(self, arg: str = "") -> None:
        target = (arg or "").strip()
        if not target:
            self.notify(f"{self.workdir}\nUsage: /cd <path>", title="Working Directory", timeout=3.0)
            return

        if (target.startswith('"') and target.endswith('"')) or (target.startswith("'") and target.endswith("'")):
            target = target[1:-1].strip()

        target = normalize_separators(target)
        target = os.path.expanduser(target)
        target = os.path.expandvars(target)

        if not os.path.isabs(target):
            new_path = os.path.abspath(os.path.join(self.workdir, target))
        else:
            new_path = os.path.abspath(target)

        if not os.path.exists(new_path):
            self.notify(f"No such directory: {target}", title="Working Directory", severity="error", timeout=3.0)
            return

        if not os.path.isdir(new_path):
            self.notify(f"Not a directory: {target}", title="Working Directory", severity="error", timeout=3.0)
            return

        self.workdir = new_path
        try:
            os.chdir(new_path)
        except Exception:
            pass

        self.session_manager = SessionManager(project_dir=self.workdir)

        
        if getattr(self, "agent_ctx", None):
            self.agent_ctx.workdir = self.workdir
            self.agent_ctx.current_cwd = self.workdir
        if getattr(self, "agent_runner", None):
            self.agent_runner.workdir = self.workdir

        if hasattr(self, "system_prompt") and "Current working directory:" in self.system_prompt:
            self.system_prompt = re.sub(
                r"Current working directory: [^\n]+",
                lambda _: f"Current working directory: {self.workdir}",
                self.system_prompt,
            )

        self._update_meta_bars()

        self.notify(f"Changed to: {self.workdir}", title="Working Directory", timeout=2.5)


    def execute_command(self, cmd_text: str) -> None:
        self._dispatch_command(cmd_text)


    def execute_terminal_command(self, cmd_line: str) -> None:
        cmd_line = cmd_line.strip()
        if not cmd_line or self.is_generating:
            return

        if not self.in_chat_mode:
            self._switch_to_chat()
        try:
            chat_scroll = self.query_one("#chat-scroll", VerticalScroll)
            self._turn_counter += 1
            now_ts = time.time()
            now_str = time.strftime("%H:%M", time.localtime(now_ts))
            user_msg = UserMessageCard(f"!{cmd_line}", turn_id=self._turn_counter, time_str=now_str, timestamp=now_ts)
            chat_scroll.mount(user_msg)
            card = AssistantTurnCard("Terminal", turn_id=self._turn_counter)
            chat_scroll.mount(card)
            chat_scroll.scroll_end(animate=False)
            self._run_terminal_worker(card, cmd_line)
        except Exception:
            pass


    @work(thread=True)
    def _run_terminal_worker(self, card: AssistantTurnCard, cmd_line: str) -> None:
        from ...agent.tools import tool_command
        self.call_from_thread(card.add_tool, "command", cmd_line)
        res = tool_command(self.agent_ctx, cmd_line)
        self.call_from_thread(card.finish_tool, res)
        self.call_from_thread(card.finish, 0.1, 0, 0.0)


    def _on_loader_selected(self, loader: Optional[str]) -> None:
        if loader:
            norm = str(loader).strip().lower()
            self.settings.config["active_loader"] = norm
            self.settings.save_config()
            reloaded_note = ""
            if self.gguf_loader.llm is not None:
                self.gguf_loader.unload()
                reloaded_note = " (model unloaded — will reload on next turn)"
            self.notify(
                f"Active GGUF loader set to {norm.upper()}{reloaded_note}.",
                title="Loader",
                severity="information",
                timeout=3.0,
            )


    def _on_model_selected(self, result: Tuple[str, str]) -> None:
        if result and result[0] and result[1]:
            old_model = self.current_model_id
            self.current_provider, self.current_model_id = result
            self.settings.config["default_provider"] = self.current_provider
            self.settings.config["default_model"] = self.current_model_id
            self.settings.save_config()
            # A new model starts a new context: orchestrator begins in the
            # planner phase, and a stored coder plan must not leak across.
            self._orch_phase = "plan" if self.current_provider == "orchestrator" else ""
            self._active_plan_text = ""
            try:
                if getattr(self, "agent_runner", None) is not None:
                    self.agent_runner.provider_id = self.current_provider
                    self.agent_runner.model_id = self.current_model_id
            except Exception:
                pass
            try:
                from ...core.model_directory import record_recent_model
                record_recent_model(self.current_provider, self.current_model_id)
            except Exception:
                pass
            self.update_meta_bars()
            if old_model != self.current_model_id and self.gguf_loader.llm is not None:
                self.gguf_loader.unload()
            self._check_and_warn_model_memory(self.current_provider, self.current_model_id)


    def _check_and_warn_model_memory(self, provider: str, model_id: str) -> None:
        if provider != "local_gguf":
            return
        found_path = self._find_model_file(model_id) or None
        if not found_path:
            return

        try:
            mem = estimate_model_memory(found_path)
            req = mem.get("total_required_gb", 0)
            avail = mem.get("system_available_gb", 0)
            total = mem.get("system_total_gb", 0)
            fits = mem.get("fits_comfortably", True)

            if not fits or req > avail:
                self.notify(
                    f"{model_id}: ~{req} GB required vs {avail}/{total} GB available. Risk of slow swap.",
                    title="Memory Warning",
                    severity="warning",
                    timeout=5.5,
                )
        except Exception:
            pass


    def _handle_agent_ask(self, question: str, options: List[str]) -> str:
        """Ask the user something from a worker thread and wait for the answer.

        The wait is bounded. An unbounded `evt.wait()` here hangs the whole
        agent loop when the modal never reports back, and the app looks frozen
        with no error anywhere. Three ways that happens, all reproduced:

          * `call_from_thread` is a no-op because the event loop is busy
          * `push_screen` raises while the screen is being mounted
          * the screen mounts but its dismiss callback never fires

        In every case the tool call now fails loudly with a message the model
        can act on, instead of the app going silent forever. Returning "" is
        deliberate: the gate treats that as "declined", so the safe outcome
        (no tool runs) is also the one that keeps the turn moving.
        """
        evt = threading.Event()
        mounted_evt = threading.Event()
        res = [""]
        modal_ref: List[Any] = [None]
        failures: List[str] = []

        def _on_modal_dismiss(val: Any) -> None:
            res[0] = "" if val is None else str(val)
            evt.set()

        def _open_modal() -> None:
            try:
                modal = AskModal(question, options=options)
                modal_ref[0] = modal
                self.push_screen(modal, _on_modal_dismiss)
            except Exception as exc:
                # Without this the exception surfaces on the Textual side and
                # this thread waits for an event nobody will ever set.
                failures.append(f"could not open the prompt: {exc}")
                evt.set()
            finally:
                mounted_evt.set()

        try:
            self.call_from_thread(_open_modal)
        except Exception as exc:
            failures.append(f"could not reach the UI thread: {exc}")
            mounted_evt.set()
            evt.set()

        if not mounted_evt.wait(timeout=10.0):
            failures.append("confirmation prompt did not mount within 10s")
        elif not failures:
            # Wait indefinitely while AskModal is open so the agent never runs
            # ahead before the user approves/declines; only exit early on abort
            # or if the modal was unexpectedly removed from screen_stack.
            while not evt.wait(timeout=0.25):
                if getattr(self, "abort_requested", False):
                    def _dismiss_on_abort() -> None:
                        try:
                            m = modal_ref[0]
                            if m is not None and m in getattr(self, "screen_stack", []):
                                m.dismiss("")
                        except Exception:
                            pass
                    try:
                        self.call_from_thread(_dismiss_on_abort)
                    except Exception:
                        pass
                    break
                m = modal_ref[0]
                if m is not None:
                    try:
                        stack = list(getattr(self, "screen_stack", []) or [])
                        if m not in stack:
                            break
                    except Exception:
                        pass

        if failures:
            detail = "; ".join(failures)
            message = (f"Agent question went unanswered ({detail}). "
                       f"Treated as declined.")
            # Guarded: reporting the failure uses the same channel that just
            # failed, so an unguarded notify here would raise inside the worker
            # and lose the one message that explains what went wrong. When the
            # channel is dead entirely, print instead - a line in the terminal
            # beats silence.
            try:
                self.call_from_thread(self.notify, message,
                                      title="Timeout", timeout=6.0)
            except Exception:
                try:
                    print(f"[CMDAI] {message}", file=sys.stderr)
                except Exception:
                    pass
        return res[0]


    def _on_prompt_selected(self, result: Any) -> None:
        """Remember the chosen prompt; it applies from the next message on."""
        if not isinstance(result, dict) or not result.get("name"):
            return
        from ...core.system_prompts import DEFAULT_PROMPT_NAME

        name = str(result["name"])
        self.settings.config["active_system_prompt"] = "default" if name == DEFAULT_PROMPT_NAME else name
        self.settings.save_config()
        self.system_prompt = self._build_base_system_prompt()
        self._last_system_content = ""
        self.notify(f"Active system prompt: {name}", title="System Prompt", timeout=2.5)
