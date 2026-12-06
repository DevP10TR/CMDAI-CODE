import asyncio
import logging

from textual.app import App, ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Static

from cmdai.core.diag_log import get_diag_logger
from cmdai.tui.modals.context import ContextInspectorModal
from cmdai.tui.modals.settings import SettingsModal
from cmdai.tui.modals.voice_model import VoiceModelModal
from cmdai.tui.styles import SWIFT_CSS
from cmdai.tui.widgets.cards import (
    AssistantTurnCard,
    ClickableMessage,
    LiveToolIndicator,
    LoadingBlock,
    ThinkingBlock,
    TodoPreviewBar,
    ToolBlock,
    UserMessageCard,
)
from cmdai.tui.widgets.input_box import ApprovalBar, QueueBar
from cmdai.tui.widgets.status_bars import BottomStatusBar


def test_cards_reexports_and_diag_logger(tmp_path):
    assert AssistantTurnCard is not None
    assert ClickableMessage is not None
    assert LiveToolIndicator is not None
    assert LoadingBlock is not None
    assert ThinkingBlock is not None
    assert TodoPreviewBar is not None
    assert ToolBlock is not None
    assert UserMessageCard is not None

    logger = get_diag_logger(log_dir=str(tmp_path))
    assert logger.name == "cmdai.diag"
    assert isinstance(logger, logging.Logger)


class _BottomBarApp(App):
    CSS = SWIFT_CSS

    def __init__(self) -> None:
        super().__init__()
        self.bar = BottomStatusBar(workdir="E:/CMDAI CODE", id="bottom-status-bar")

    def compose(self) -> ComposeResult:
        yield self.bar


def test_bottom_status_bar_formatting_and_animation():
    async def _run() -> None:
        app = _BottomBarApp()
        async with app.run_test(size=(80, 20)) as pilot:
            app.bar.set_tokens(176300, max_context=980000, fmt_mode="short", animate=False)
            await pilot.pause()
            txt = app.bar.query_one("#bottom-token-counter", Static).render().plain
            assert txt == "176.3K (18%)"
            assert "▪" not in txt and "▫" not in txt
            wd = app.bar.query_one("#bottom-workdir", Static).render().plain
            assert "CMDAI CODE" in wd

            # Rolling odometer animation transitions digits toward target without bar glyphs
            app.bar.set_tokens(220000, max_context=980000, fmt_mode="short", animate=True)
            await pilot.pause(0.8)
            txt2 = app.bar.query_one("#bottom-token-counter", Static).render().plain
            assert txt2 == "220.0K (22%)"

            app.bar.set_tokens(50000, max_context=100000, fmt_mode="percent", animate=False)
            await pilot.pause()
            assert "50%" in app.bar.query_one("#bottom-token-counter", Static).render().plain

            app.bar.set_tokens(
                50000,
                max_context=100000,
                fmt_mode="session",
                session_in=12500,
                session_out=3400,
                animate=False,
            )
            await pilot.pause()
            sess_txt = app.bar.query_one("#bottom-token-counter", Static).render().plain
            assert "12.5K in / 3.4K out" in sess_txt

    asyncio.run(_run())


class _DockApp(App):
    CSS = SWIFT_CSS

    def compose(self) -> ComposeResult:
        with Vertical(id="bottom-dock"):
            yield TodoPreviewBar(id="todo-preview-bar")
            yield ApprovalBar(id="approval-bar")
            yield QueueBar(id="queue-bar")
            yield VerticalScroll(id="cmd-hints")

    def _get_prompt_queue(self):
        return ["queued prompt"]

    def _sync_dock_bar_visibility(self) -> None:
        approval_vis = self.query_one("#approval-bar").styles.display == "block"
        hints_vis = self.query_one("#cmd-hints").styles.display == "block"
        suppress = approval_vis or hints_vis
        todo = self.query_one("#todo-preview-bar", TodoPreviewBar)
        queue = self.query_one("#queue-bar", QueueBar)
        todo.styles.display = "none" if suppress else ("block" if todo.steps else "none")
        queue.styles.display = "none" if suppress else ("block" if self._get_prompt_queue() else "none")


def test_dock_auto_hides_todo_and_queue_during_approval_and_hints():
    async def _run() -> None:
        app = _DockApp()
        async with app.run_test(size=(80, 24)) as pilot:
            todo = app.query_one("#todo-preview-bar", TodoPreviewBar)
            queue = app.query_one("#queue-bar", QueueBar)
            approval = app.query_one("#approval-bar", ApprovalBar)
            hints = app.query_one("#cmd-hints", VerticalScroll)

            todo.update_steps([{"text": "Step 1", "done": False}])
            queue.update_queue(["queued prompt"])
            app._sync_dock_bar_visibility()
            await pilot.pause()
            assert todo.styles.display == "block"
            assert queue.styles.display == "block"

            # Approval opens -> todo & queue hide
            approval.show_request({"action": "write", "path": "a.py"})
            await pilot.pause()
            assert todo.styles.display == "none"
            assert queue.styles.display == "none"

            # Approval closes -> todo & queue return
            approval.hide_request()
            await pilot.pause()
            assert todo.styles.display == "block"
            assert queue.styles.display == "block"

            # Command hints open -> todo & queue hide
            hints.styles.display = "block"
            app._sync_dock_bar_visibility()
            await pilot.pause()
            assert todo.styles.display == "none"
            assert queue.styles.display == "none"

    asyncio.run(_run())


def test_context_inspector_breakdown_and_unpin(tmp_path):
    modal = ContextInspectorModal(
        model_id="test-model",
        system_prompt="sys " * 40,
        messages=[
            {"role": "user", "content": "hello " * 20},
            {"role": "assistant", "content": "world " * 30},
            {"role": "tool", "content": "[tool:read] " + ("x" * 400)},
        ],
        pinned_files={"a.py": "print(1)\n" * 50},
        max_context=10000,
        workdir=str(tmp_path),
    )
    info = modal._render_info_content()
    assert "User Messages:" in info
    assert "Assistant Turns:" in info
    assert "Tool Outputs:" in info
    assert "MCP & Schemas" in info
    assert "Rules & Memory:" in info
    assert "Auto-Compact:" in info
    assert "97%" in info
    assert "Top 3 Heaviest" in info

    modal.action_unpin_all()
    assert modal.pinned_files == {}


def test_voice_modal_tabs_and_settings_defaults():
    async def _run() -> None:
        app = _BottomBarApp()
        async with app.run_test(size=(90, 30)) as pilot:
            vm = VoiceModelModal()
            app.push_screen(vm)
            await pilot.pause()
            assert vm.active_tab == "models"
            # Active model row uses hexagon glyph ⌬ instead of '*'
            ol = vm.query_one("#modal-list")
            prompts = [str(ol.get_option_at_index(i).prompt) for i in range(ol.option_count)]
            assert any("⌬" in p for p in prompts)
            assert not any(p.startswith("*") for p in prompts)
            vm.action_next_tab()
            await pilot.pause()
            assert vm.active_tab == "settings"
            assert any(e.get("kind") == "install_deps" for e in vm._row_entries)
            vm.action_prev_tab()
            await pilot.pause()
            assert vm.active_tab == "models"
            vm.dismiss(None)

            sm = SettingsModal()
            app.push_screen(sm)
            await pilot.pause()
            by_id = {it["id"]: it for it in sm._catalog}
            assert by_id["sess_auto_compact_threshold"]["get"]() == "97%"
            assert by_id["sess_auto_retry_count"]["get"]() == "10x"
            assert by_id["sess_checkpoint_limit"]["get"]() == "unlimited"
            assert by_id["sess_workspace_write_guard"]["get"]() == "ask"
            assert by_id["sys_diag_log_level"]["get"]() == "errors"
            sm.dismiss(False)

    asyncio.run(_run())


def test_live_write_and_thinking_update_bottom_token_bar():
    from types import SimpleNamespace
    from cmdai.tui.app_parts.ui_mixin import UIMixin

    class _LiveApp(UIMixin, App):
        CSS = SWIFT_CSS

        def __init__(self) -> None:
            super().__init__()
            self.workdir = "E:/CMDAI CODE"
            self.system_prompt = "sys"
            self.pinned_files = {}
            self.messages = []
            self.stats = {"tokens_in": 0, "tokens_out": 0}
            self.is_generating = True
            self.settings = SimpleNamespace(config={"ui": {}, "session": {}})
            self.card = AssistantTurnCard("test-model", has_thinking=True)
            self._current_assistant_card = self.card
            self.bar = BottomStatusBar(workdir=self.workdir, id="bottom-status-bar")
            self.limit_calls = 0
            self.scroll_calls = 0

        def _dynamic_limit(self, prefer=None) -> int:
            self.limit_calls += 1
            return 128000

        def _scroll_chat_to_end_if_enabled(self, force: bool = False) -> None:
            self.scroll_calls += 1

        def compose(self) -> ComposeResult:
            yield self.card
            yield self.bar

    async def _run() -> None:
        app = _LiveApp()
        async with app.run_test(size=(80, 24)) as pilot:
            app._update_bottom_token_bar(force=True)
            await pilot.pause()
            base_tokens = app.bar.current_tokens

            app.card.start_thinking()
            app.card.thinking_block.append_chunk("reasoning " * 200)
            app._update_bottom_token_bar(force=True)
            await pilot.pause()
            assert app.bar.current_tokens > base_tokens

            after_think = app.bar.current_tokens
            prev_scrolls = app.scroll_calls
            long_code = "\n".join(f"<div>line {i}</div>" for i in range(1, 251))
            app.card.set_generating_tool("write", "index.html", long_code)
            app._update_bottom_token_bar(force=True)
            await pilot.pause()
            assert app.bar.current_tokens > after_think
            assert app.scroll_calls > prev_scrolls
            assert app.limit_calls == 1
            live_rendered = app.card.live_tool_widget.details_widget.render().plain
            assert "earlier line" not in live_rendered
            assert "line 1" in live_rendered
            assert "line 250" in live_rendered

    asyncio.run(_run())
