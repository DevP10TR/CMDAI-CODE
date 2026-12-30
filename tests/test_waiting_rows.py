"""Calls of one answer run in turn: a row whose turn has not come must not look as if it ran."""

import asyncio
import time

from textual.app import App

from cmdai.tui.widgets.cards import AssistantTurnCard


def test_a_command_behind_the_browser_waits():
    async def run():
        app = App()
        async with app.run_test(size=(120, 30)) as pilot:
            card = AssistantTurnCard(model_name="m")
            await app.mount(card)
            card.set_generating_tool("browser", "https://example.com", "", call_idx=0)
            card.set_generating_tool("command", 'cd "C:/x" && kin learn', "", call_idx=1)
            await pilot.pause()
            browser, command = card.tool_blocks
            card.add_tool("browser", "https://example.com", started_at=time.time())
            assert command.waiting and not browser.waiting
            command._held_at -= 36
            command.start_time -= 36
            browser.start_time -= 36
            await pilot.pause(0.5)
            head = command.header_widget.render().plain
            assert "waiting" in head and "6.0s" not in head
            assert command.bg_hint_widget.styles.display == "none"
            assert "example.com" in browser.header_widget.render().plain

            card.finish_tool({"success": True}, tool_name="browser", target="https://example.com")
            assert card.add_tool("command", 'cd "C:/x" && kin learn', started_at=time.time()) is command
            assert not command.waiting and len(card.tool_blocks) == 2
            await pilot.pause(0.3)
            assert "waiting" not in command.header_widget.render().plain
            card.finish_tool({"success": True}, tool_name="command", target='cd "C:/x" && kin learn')
            assert float(command.elapsed_text[:-1]) < 5

    asyncio.run(run())


def test_the_folded_line_names_the_tool_that_runs():
    from types import SimpleNamespace

    from cmdai.tui.widgets.step_group import StepGroup

    browser = SimpleNamespace(tool_name="browser", target="https://example.com", tool_running=True)
    command = SimpleNamespace(tool_name="command", target="kin learn", tool_running=True, waiting=True)
    assert "example.com" in StepGroup.doing(SimpleNamespace(tools=[browser, command], rows=[]))
