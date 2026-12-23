import asyncio
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from textual.app import App, ComposeResult

from cmdai.tui.widgets.cards import AssistantTurnCard, ThinkingBlock


class _CardTestApp(App):
    def __init__(self, card: AssistantTurnCard):
        super().__init__()
        self.card = card

    def compose(self) -> ComposeResult:
        yield self.card


def test_round1_thinking_stays_above_answer():
    async def _run():
        card = AssistantTurnCard("test-model", has_thinking=True)
        app = _CardTestApp(card)
        async with app.run_test():
            card.sync_thinking("Let me think about this.")
            assert any(isinstance(c, ThinkingBlock) for c in card.thinking_container.children)
            assert not any(isinstance(c, ThinkingBlock) for c in card.flow_container.children)

            card.update_content("Final answer.")
            # update_content must close the active thinking block
            assert card.thinking_block is None
            assert card._thinking_closed_for_turn is True
            assert len(list(card.thinking_container.children)) == 1
            assert isinstance(list(card.thinking_container.children)[0], ThinkingBlock)
            assert not any(isinstance(c, ThinkingBlock) for c in card.flow_container.children)
            assert len(card.body_widgets) == 1

    asyncio.run(_run())


def test_round2_thinking_detaches_previous_body_so_answer_renders_below():
    async def _run():
        card = AssistantTurnCard("test-model", has_thinking=True)
        app = _CardTestApp(card)
        async with app.run_test():
            card.update_content("First paragraph before thinking.")
            assert card.current_body_widget is not None
            first_body = card.current_body_widget

            # Round 2: flow_container already has content, so ThinkingBlock mounts in flow_container
            card.prepare_for_next_turn()
            tb = card.start_thinking()
            assert tb is not None
            assert card.current_body_widget is None
            assert card._pre_tool_body_widget is None
            assert card.raw_text == ""
            card.append_thinking("Second round reasoning.")

            card.update_content("Second answer after thinking.")
            children = list(card.flow_container.children)
            assert first_body in children
            assert tb in children
            assert card.current_body_widget in children
            assert card.current_body_widget is not first_body

            idx_first = children.index(first_body)
            idx_tb = children.index(tb)
            idx_second = children.index(card.current_body_widget)
            assert idx_first < idx_tb < idx_second

    asyncio.run(_run())


def test_late_sync_thinking_after_finish_does_not_mount_below_answer():
    async def _run():
        card = AssistantTurnCard("test-model", has_thinking=True)
        app = _CardTestApp(card)
        async with app.run_test():
            # Short thinking that finishes before a delayed sync_thinking arrives
            card.update_content("Here is the full response.")
            card.finish_thinking()
            assert card._thinking_closed_for_turn is True

            # Stale coalesced sync_thinking arrives after answer already started
            card.sync_thinking("Stale thinking chunk that arrived late.")
            assert card.thinking_block is None
            assert not any(isinstance(c, ThinkingBlock) for c in card.flow_container.children)
            assert not any(isinstance(c, ThinkingBlock) for c in card.thinking_container.children)

    asyncio.run(_run())
