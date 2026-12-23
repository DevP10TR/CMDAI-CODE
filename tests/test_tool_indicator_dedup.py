import asyncio
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from textual.app import App, ComposeResult

from cmdai.tui.widgets.cards import AssistantTurnCard, ToolBlock


class _CardTestApp(App):
    def __init__(self, card: AssistantTurnCard):
        super().__init__()
        self.card = card

    def compose(self) -> ComposeResult:
        yield self.card


def test_late_set_generating_tool_does_not_duplicate_running_browser_row():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)
        app = _CardTestApp(card)
        async with app.run_test():
            blk = card.add_tool("browser", "index.html")
            assert blk.tool_running is True

            # Stale generating indicator without gen_epoch arrives after block started
            card.set_generating_tool("browser", "")
            blocks = list(card.flow_container.query(ToolBlock))
            assert len(blocks) == 1
            assert not card.live_tool_widget.display

    asyncio.run(_run())


def test_add_tool_with_empty_target_reuses_running_browser_block():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)
        app = _CardTestApp(card)
        async with app.run_test():
            first = card.add_tool("browser", "index.html")
            second = card.add_tool("browser", "")

            assert second is first
            assert first.target == "index.html"
            assert first.tool_running is True
            assert len(list(card.flow_container.query(ToolBlock))) == 1

    asyncio.run(_run())
