import asyncio
from textual.app import App, ComposeResult

from cmdai.tui.styles import SWIFT_CSS
from cmdai.tui.widgets.cards import AssistantTurnCard


class _WriteCardTestApp(App):
    CSS = SWIFT_CSS

    def __init__(self, card: AssistantTurnCard) -> None:
        super().__init__()
        self.card = card

    def compose(self) -> ComposeResult:
        yield self.card


def test_write_live_indicator_expands_visibly_and_respects_user_toggle():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)
        app = _WriteCardTestApp(card)
        async with app.run_test(size=(80, 30)) as pilot:
            card.set_generating_tool("write", "demo.py", "line1\nline2\nline3")
            await pilot.pause()

            live = card.live_tool_widget
            assert live.is_expanded is True
            assert live.details_widget.styles.display == "block"
            assert live.size.height > 1

            # Clicking collapses it and sets _user_toggled so subsequent streaming
            # chunks do not force it back open.
            await pilot.click(live)
            await pilot.pause()
            assert live._user_toggled is True
            assert live.is_expanded is False
            assert live.details_widget.styles.display == "none"

            card.set_generating_tool("write", "demo.py", "line1\nline2\nline3\nline4")
            await pilot.pause()
            assert live.is_expanded is False
            assert live.details_widget.styles.display == "none"

    asyncio.run(_run())


def test_write_tool_block_expands_while_running_collapses_on_finish_and_reopens_on_click():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)
        app = _WriteCardTestApp(card)
        async with app.run_test(size=(80, 30)) as pilot:
            card.set_generating_tool("write", "demo.py", "line1\nline2\nline3")
            await pilot.pause()

            block = card.add_tool("write", "demo.py")
            await pilot.pause()
            assert block.is_expanded is True
            assert block.details_widget.styles.display == "block"

            card.finish_tool({"success": True, "path": "demo.py", "content": "line1\nline2\nline3"})
            await pilot.pause()
            assert block.is_expanded is False
            assert block.details_widget.styles.display == "none"

            # Clicking the finished ToolBlock header re-expands it.
            await pilot.click(block.header_widget)
            await pilot.pause()
            assert block.is_expanded is True
            assert block.details_widget.styles.display == "block"

    asyncio.run(_run())
