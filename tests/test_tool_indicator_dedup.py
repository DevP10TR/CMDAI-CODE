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


def test_shots_truncated_target_reuses_materialized_block():
    async def _run() -> None:
        full_url = "https://www.capcut.com/my-edit?from_page=landing_page&start_tab=video"
        trunc_url = full_url[:37] + "…"
        card = AssistantTurnCard("test-model", has_thinking=False)
        app = _CardTestApp(card)
        async with app.run_test():
            card.set_generating_tool("shots", full_url, "", call_idx=0)
            card.set_generating_tool("webfetch", "OpenCode Go models", "", call_idx=1)
            blk = card.add_tool("shots", trunc_url, allow_concurrent=True)

            shots_blocks = [
                b for b in card.flow_container.query(ToolBlock)
                if (b.tool_name or "").lower() == "shots"
            ]
            assert len(shots_blocks) == 1
            assert shots_blocks[0] is blk
            assert blk.target == full_url

    asyncio.run(_run())


def test_empty_running_block_reused_when_full_target_arrives():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)
        app = _CardTestApp(card)
        async with app.run_test():
            first = card.add_tool("shots", "")
            second = card.add_tool("shots", "https://example.com")

            assert second is first
            assert first.target == "https://example.com"
            assert len(list(card.flow_container.query(ToolBlock))) == 1

    asyncio.run(_run())


def test_set_generating_tool_with_call_idx_does_not_duplicate_running_block():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)
        app = _CardTestApp(card)
        async with app.run_test():
            blk = card.add_tool("shots", "https://example.com")
            assert blk.tool_running is True

            card.set_generating_tool("shots", "", "", call_idx=0)
            assert len(list(card.flow_container.query(ToolBlock))) == 1
            assert not card.live_tool_widget.display

    asyncio.run(_run())


def test_finish_tool_cleans_up_orphaned_empty_running_blocks():
    async def _run() -> None:
        card = AssistantTurnCard("test-model", has_thinking=False)
        app = _CardTestApp(card)
        async with app.run_test():
            orphan = ToolBlock("shots", "")
            card.tool_blocks.append(orphan)
            card.flow_container.mount(orphan)
            real = card.add_tool("shots", "https://example.com")

            card.finish_tool({"success": True, "captures": []}, tool_name="shots", target="https://example.com")
            remaining = list(card.flow_container.query(ToolBlock))
            assert len(remaining) == 1
            assert remaining[0] is real
            assert real.tool_running is False

    asyncio.run(_run())
