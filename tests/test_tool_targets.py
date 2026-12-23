import asyncio
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from textual.app import App, ComposeResult
from textual.widgets import Static

from cmdai.tui.app import CMDAICodeTUI
from cmdai.tui.widgets.cards import ToolBlock
from cmdai.tui.widgets.live_tool import LiveToolIndicator
from cmdai.tui.widgets.side_chat import SideChatPane, _tool_target_preview


def test_side_chat_tool_target_preview_all_aliases():
    assert _tool_target_preview({"file_path": "src/a.py"}, "read") == "src/a.py"
    assert _tool_target_preview({"TargetFile": "src/b.py"}, "edit") == "src/b.py"
    assert _tool_target_preview({"cmd": "pytest -q"}, "command") == "pytest -q"
    assert _tool_target_preview({"query": "def foo"}, "search") == "def foo"
    assert _tool_target_preview({"pattern": "*.py"}, "glob") == "*.py"
    assert _tool_target_preview({"url": "https://example.com"}, "web") == "https://example.com"
    assert _tool_target_preview({}, "ls") == "."


def test_live_tool_indicator_preserves_target_and_extracts_all_tools():
    class _Host(App):
        def compose(self) -> ComposeResult:
            yield LiveToolIndicator(id="lti")

    async def _run() -> None:
        app = _Host()
        async with app.run_test():
            lti = app.query_one("#lti", LiveToolIndicator)
            lti.update_state("write", "src/app.py", "print(1)")
            assert lti.target == "src/app.py"
            # Subsequent delta without target must NOT wipe existing target
            lti.update_state("write", "", "print(1)\nprint(2)")
            assert lti.target == "src/app.py"

            lti.update_state("command", "", '{"cmd": "npm test"}')
            assert lti.target == "npm test"

            lti.update_state("search", "", '{"query": "handle_submit"}')
            assert lti.target == "handle_submit"

            lti.update_state("glob", "", '{"pattern": "**/*.py"}')
            assert lti.target == "**/*.py"

    asyncio.run(_run())


def test_tool_block_finish_backfills_empty_target_and_renders_header():
    class _Host(App):
        def compose(self) -> ComposeResult:
            yield ToolBlock("read", "")
            yield ToolBlock("write", "")
            yield ToolBlock("edit", "")

    async def _run() -> None:
        app = _Host()
        async with app.run_test():
            blocks = list(app.query(ToolBlock))
            for blk in blocks:
                blk.finish({"success": True, "path": "src/app.py"})
                assert blk.target == "src/app.py"
                hdr = str(blk.header_widget.render())
                assert "src/app.py" in hdr

    asyncio.run(_run())


def test_side_chat_spinner_only_animates_when_side_is_generating():
    async def _run() -> None:
        app = CMDAICodeTUI()
        async with app.run_test(size=(120, 35)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            app.open_side_chat()

            # Main chat generating, Side Chat idle -> static ⌬
            app.is_generating = True
            pane._is_generating = False
            pane.refresh_meta()
            await pilot.pause()
            assert "⌬" in str(pane.query_one("#side-meta-left", Static).render())

            # Side Chat generating -> alternates ⌬ and ✻ on its own tick
            pane._is_generating = True
            pane._spinner_idx = 1
            pane.refresh_meta()
            await pilot.pause()
            assert "✻" in str(pane.query_one("#side-meta-left", Static).render())

            pane._is_generating = False
            pane._stop_meta_spinner()
            pane.refresh_meta()
            await pilot.pause()
            assert "⌬" in str(pane.query_one("#side-meta-left", Static).render())

    asyncio.run(_run())
