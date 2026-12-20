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


from cmdai.tui.app_parts.ui_mixin import UIMixin


class _DockApp(UIMixin, App):
    CSS = SWIFT_CSS

    def compose(self) -> ComposeResult:
        with Vertical(id="bottom-dock"):
            yield TodoPreviewBar(id="todo-preview-bar")
            yield ApprovalBar(id="approval-bar")
            yield QueueBar(id="queue-bar")
            yield VerticalScroll(id="cmd-hints")

    def _get_prompt_queue(self):
        return ["queued prompt"]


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

            # Approval opens -> todo & queue stay visible alongside approval
            approval.show_request({"action": "write", "path": "a.py"})
            await pilot.pause()
            assert todo.styles.display == "block"
            assert queue.styles.display == "block"

            # Approval closes -> todo & queue remain visible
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


def test_cmd_hints_do_not_push_input_card_down_over_bottom_status_bar():
    from cmdai.tui.widgets.input_box import AutoExpandingInput, HintRow

    class _CmdHintsDockApp(App):
        CSS = SWIFT_CSS

        def compose(self) -> ComposeResult:
            with Vertical(id="chat-view"):
                yield VerticalScroll(id="chat-scroll")
                with Vertical(id="bottom-dock"):
                    with Vertical(id="input-card"):
                        yield TodoPreviewBar(id="todo-preview-bar")
                        yield VerticalScroll(id="cmd-hints")
                        yield AutoExpandingInput(id="prompt-input")
                        with Vertical(id="input-meta-bar"):
                            yield Static("model", id="input-meta-left")
                    yield BottomStatusBar(workdir="E:/CMDAI CODE", id="bottom-status-bar")

    async def _run() -> None:
        app = _CmdHintsDockApp()
        async with app.run_test(size=(90, 28)) as pilot:
            await pilot.pause()
            bar = app.query_one("#bottom-status-bar", BottomStatusBar)
            card = app.query_one("#input-card", Vertical)
            hints = app.query_one("#cmd-hints", VerticalScroll)

            initial_bar_y = bar.region.y
            initial_card_bottom = card.region.bottom
            assert initial_bar_y == 27
            assert initial_card_bottom == initial_bar_y

            # Opening 5 command hint rows must expand #input-card upward, NOT push it down over #bottom-status-bar
            hints.mount(*[HintRow(f"/cmd{i}", hint_index=i, cmd=f"/cmd{i}") for i in range(5)])
            hints.styles.display = "block"
            await pilot.pause()

            assert bar.region.y == initial_bar_y
            assert bar.region.height == 1
            assert card.region.bottom == initial_card_bottom

    asyncio.run(_run())


def test_bottom_token_bar_keeps_tokens_after_write_tool_collapses():
    from types import SimpleNamespace
    from cmdai.tui.app_parts.ui_mixin import UIMixin

    class _CollapseTokenApp(UIMixin, App):
        CSS = SWIFT_CSS

        def __init__(self) -> None:
            super().__init__()
            self.workdir = "E:/CMDAI CODE"
            self.system_prompt = "sys"
            self.pinned_files = {}
            self.messages = [{"role": "user", "content": "create index.html"}]
            self.stats = {"tokens_in": 0, "tokens_out": 0}
            self.is_generating = True
            self.settings = SimpleNamespace(config={"ui": {}, "session": {}})
            self.card = AssistantTurnCard("test-model", has_thinking=False)
            self.card._worker_messages = list(self.messages)
            self._current_assistant_card = self.card
            self.bar = BottomStatusBar(workdir=self.workdir, id="bottom-status-bar")

        def _dynamic_limit(self, prefer=None) -> int:
            return 128000

        def compose(self) -> ComposeResult:
            yield self.card
            yield self.bar

    async def _run() -> None:
        app = _CollapseTokenApp()
        async with app.run_test(size=(80, 24)) as pilot:
            payload = "\n".join(f"<div>line {i}</div>" for i in range(1, 201))
            app.card.set_generating_tool("write", "index.html", payload)
            app._update_bottom_token_bar(force=True)
            await pilot.pause()
            during_live = app.bar.current_tokens
            assert during_live > 500

            # Worker records the native tool_call (with empty content) & tool response,
            # then ToolBlock finishes and collapses.
            app.card._worker_messages.append({
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "write", "arguments": payload}}],
            })
            app.card.add_tool("write", "index.html")
            app.card.finish_tool({"success": True, "path": "index.html", "content": payload})
            app.messages = list(app.card._worker_messages)
            app.is_generating = False
            app._update_bottom_token_bar(force=True)
            await pilot.pause()

            assert app.bar.current_tokens >= during_live

    asyncio.run(_run())


def test_bottom_token_bar_keeps_tokens_for_server_tool_without_tool_calls_in_messages():
    from types import SimpleNamespace
    from cmdai.tui.app_parts.ui_mixin import UIMixin

    class _ServerToolTokenApp(UIMixin, App):
        CSS = SWIFT_CSS

        def __init__(self) -> None:
            super().__init__()
            self.workdir = "E:/CMDAI CODE"
            self.system_prompt = "sys"
            self.pinned_files = {}
            self.messages = [{"role": "user", "content": "create index.html"}]
            self.stats = {"tokens_in": 0, "tokens_out": 0}
            self.is_generating = True
            self.settings = SimpleNamespace(config={"ui": {}, "session": {}})
            self.card = AssistantTurnCard("test-model", has_thinking=False)
            self._current_assistant_card = self.card
            self.bar = BottomStatusBar(workdir=self.workdir, id="bottom-status-bar")

        def _dynamic_limit(self, prefer=None) -> int:
            return 128000

        def compose(self) -> ComposeResult:
            with VerticalScroll(id="chat-scroll"):
                yield self.card
            yield self.bar

    async def _run() -> None:
        app = _ServerToolTokenApp()
        async with app.run_test(size=(80, 24)) as pilot:
            payload = "\n".join(f"<div>line {i}</div>" for i in range(1, 201))
            app.card.set_generating_tool("write", "index.html", payload)
            app._update_bottom_token_bar(force=True)
            await pilot.pause()
            during_live = app.bar.current_tokens
            assert during_live > 500

            # Server-side tool completes with short "completed" status and NO tool_calls in messages
            app.card.add_tool("write", "index.html")
            app.card.finish_tool({"success": True, "result": "completed"})
            app.is_generating = False
            app._update_bottom_token_bar(force=True)
            await pilot.pause()

            assert app.card.tool_blocks[-1].is_expanded is False
            assert app.bar.current_tokens >= during_live

    asyncio.run(_run())


def test_bottom_token_bar_keeps_tokens_after_thinking_collapses():
    from types import SimpleNamespace
    from cmdai.tui.app_parts.ui_mixin import UIMixin

    class _ThinkingTokenApp(UIMixin, App):
        CSS = SWIFT_CSS

        def __init__(self) -> None:
            super().__init__()
            self.workdir = "E:/CMDAI CODE"
            self.system_prompt = "sys"
            self.pinned_files = {}
            self.messages = [{"role": "user", "content": "explain"}]
            self.stats = {"tokens_in": 0, "tokens_out": 0}
            self.is_generating = True
            self.settings = SimpleNamespace(config={"ui": {}, "session": {}})
            self.card = AssistantTurnCard("test-model", has_thinking=True)
            self._current_assistant_card = self.card
            self.bar = BottomStatusBar(workdir=self.workdir, id="bottom-status-bar")

        def _dynamic_limit(self, prefer=None) -> int:
            return 128000

        def compose(self) -> ComposeResult:
            with VerticalScroll(id="chat-scroll"):
                yield self.card
            yield self.bar

    async def _run() -> None:
        app = _ThinkingTokenApp()
        async with app.run_test(size=(80, 24)) as pilot:
            app.card.start_thinking()
            tb = app.card.thinking_block
            tb.append_chunk("reasoning step " * 200)
            app._update_bottom_token_bar(force=True)
            await pilot.pause()
            during_thinking = app.bar.current_tokens
            assert during_thinking > 700

            app.card.finish_thinking()
            app.is_generating = False
            app._update_bottom_token_bar(force=True)
            await pilot.pause()

            assert tb.is_finished is True
            assert tb.is_expanded is False
            assert app.card.thinking_block is None
            assert app.bar.current_tokens >= during_thinking

    asyncio.run(_run())


def test_queue_bar_buttons_match_edit_approval_palette():
    assert "#1b3826" in QueueBar.DEFAULT_CSS
    assert "#7ee787" in QueueBar.DEFAULT_CSS
    assert "#1c2430" in QueueBar.DEFAULT_CSS
    assert "#79c0ff" in QueueBar.DEFAULT_CSS
    assert "#3a1d20" in QueueBar.DEFAULT_CSS
    assert "#f85149" in QueueBar.DEFAULT_CSS


def test_rapid_sequential_tools_materialize_immediately_and_deduplicate():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)

        class _CardApp(App):
            CSS = SWIFT_CSS

            def compose(self) -> ComposeResult:
                yield card

        app = _CardApp()
        async with app.run_test(size=(80, 24)) as pilot:
            card.set_generating_tool("read", "a.py", "a.py")
            await pilot.pause()
            assert len(card.tool_blocks) == 0

            # Rapidly switching to b.py materializes a.py immediately
            card.set_generating_tool("read", "b.py", "b.py")
            await pilot.pause()
            assert len(card.tool_blocks) == 1
            assert card.tool_blocks[0].target.endswith("a.py")

            # Rapidly switching to c.py materializes b.py immediately
            card.set_generating_tool("read", "c.py", "c.py")
            await pilot.pause()
            assert len(card.tool_blocks) == 2
            assert card.tool_blocks[1].target.endswith("b.py")

            # Subsequent execution of a.py and b.py deduplicates without creating extra rows
            b_a = card.add_tool("read", "a.py")
            b_b = card.add_tool("read", "b.py")
            b_c = card.add_tool("read", "c.py")
            await pilot.pause()
            assert b_a is card.tool_blocks[0]
            assert b_b is card.tool_blocks[1]
            assert len(card.tool_blocks) == 3
            assert b_c is card.tool_blocks[2]

    asyncio.run(_run())


def test_hero_hints_fast_path_skips_redundant_style_updates():
    from cmdai.tui.app_parts.ui_mixin import UIMixin
    from cmdai.tui.widgets.input_box import AutoExpandingInput

    class _HeroFastApp(UIMixin, App):
        CSS = SWIFT_CSS

        def compose(self) -> ComposeResult:
            with Vertical(id="hero-view"):
                yield VerticalScroll(id="hero-cmd-hints")
                yield AutoExpandingInput(id="hero-prompt-input")

    async def _run() -> None:
        app = _HeroFastApp()
        async with app.run_test(size=(80, 24)) as pilot:
            inp = app.query_one("#hero-prompt-input", AutoExpandingInput)
            hints = app.query_one("#hero-cmd-hints", VerticalScroll)
            hints.styles.display = "none"
            await pilot.pause()

            inp.text = "hello world"
            app._refresh_command_hints(inp)
            assert hints.styles.display == "none"
            assert getattr(app, "_hint_matches", []) == []

    asyncio.run(_run())


def test_server_and_finish_tools_never_drop_from_turn_card():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)

        class _CardApp(App):
            CSS = SWIFT_CSS

            def compose(self) -> ComposeResult:
                yield card

        app = _CardApp()
        async with app.run_test(size=(80, 24)) as pilot:
            # 1. Server tool generating -> done("ok") must keep a visible ToolBlock with its target
            card.note_server_tool("edit", "generating", "scripts/_probe_hotkeys.py")
            card.note_server_tool("edit", "done", "ok")
            await pilot.pause()
            assert len(card.tool_blocks) == 1
            assert "scripts/_probe_hotkeys.py" in card.tool_blocks[0].target
            assert card.tool_blocks[0].tool_running is False

            # 2. finish_tool called without prior add_tool must materialize and finish a ToolBlock
            card.finish_tool(
                {"success": True, "path": "src/main.py", "content": "print(1)"},
                tool_name="write",
                target="src/main.py",
            )
            await pilot.pause()
            assert len(card.tool_blocks) == 2
            assert card.tool_blocks[1].tool_name == "write"
            assert "src/main.py" in card.tool_blocks[1].target
            assert card.tool_blocks[1].tool_running is False

    asyncio.run(_run())


def test_voice_modal_shows_installing_indicator_next_to_downloading_model():
    from textual.widgets import OptionList
    from cmdai.tui.modals.voice_model import VoiceModelModal

    class _VoiceHostApp(App):
        def compose(self) -> ComposeResult:
            return []

    async def _run() -> None:
        app = _VoiceHostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            modal = VoiceModelModal(initial_tab="models")
            app.push_screen(modal)
            await pilot.pause()

            modal._installing = True
            modal._installing_model = "large-v3-turbo"
            modal.rebuild()
            await pilot.pause()

            ol = modal.query_one("#modal-list", OptionList)
            opt = ol.get_option("voice_local_large-v3-turbo")
            assert "installing..." in str(opt.prompt)

            modal._installing = False
            modal._installing_model = None
            modal.rebuild()
            await pilot.pause()
            opt_after = ol.get_option("voice_local_large-v3-turbo")
            assert "installing..." not in str(opt_after.prompt)

    asyncio.run(_run())
