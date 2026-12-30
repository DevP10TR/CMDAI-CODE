"""Finished tool rows fold into one `⌬` line; Ctrl+O and a click open them."""

import asyncio
import os
import re
import sys

from textual.app import App
from textual.containers import VerticalScroll

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cmdai.core.keybinds import DEFAULT_KEYBINDS
from cmdai.tui.app_parts.ui_mixin import UIMixin
from cmdai.tui.styles import SWIFT_CSS
from cmdai.tui.widgets import AssistantTurnCard, StepGroup
from cmdai.tui.widgets.thinking_block import ThinkingBlock


class ChatApp(App):
    BINDINGS = [("ctrl+o", "toggle_steps", "Fold")]
    action_toggle_steps = UIMixin.action_toggle_steps
    action_toggle_tools = UIMixin.action_toggle_tools
    _set_steps_folded = UIMixin._set_steps_folded

    def compose(self):
        yield VerticalScroll(id="chat-scroll")


def step(card, name, target, result=None):
    card.add_tool(name, target)
    card.finish_tool(result or {"success": True, "content": "ok"}, tool_name=name, target=target)


async def _turn(app, pilot, finish=True):
    card = AssistantTurnCard("m", has_thinking=True)
    await app.query_one("#chat-scroll").mount(card)
    await pilot.pause()
    step(card, "read", "a.py")
    card.append_thinking("hmm")
    step(card, "command", "pytest")
    step(card, "command", "bad", {"success": False, "error": "boom"})
    card.append_token("A comment.")
    step(card, "edit", "a.py", {"success": True, "diff_entries": [(1, "del", "x"), (1, "add", "y"), (2, "add", "z")]})
    if finish:
        card.append_token("Done.")
        card.finish(1.0)
    await pilot.pause()
    return card


def groups(app):
    return list(app.query(StepGroup))


def shown(card):
    return [b.target.split(" (")[0] for b in card.tool_blocks if b.display]


def run(coro):
    asyncio.run(coro())


def test_rows_fold_when_the_turn_ends_and_open_on_click():
    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 60)) as pilot:
            card = await _turn(app, pilot)
            first, second = groups(app)
            assert "3 steps" in first.label().plain and "changed" not in first.label().plain
            assert "1 failed" in first.label().plain
            assert "1 step · 1 file changed  +2 -1" in second.label().plain
            assert shown(card) == []
            await pilot.click(first)
            assert shown(card) == ["a.py", "pytest", "bad"]
            await pilot.click(first)
            assert shown(card) == []
    run(go)


def test_rows_stay_folded_while_working_and_ctrl_o_toggles_all():
    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 60)) as pilot:
            card = await _turn(app, pilot, finish=False)
            assert shown(card) == [] and all(g.display for g in groups(app))
            card.add_tool("command", "sleep")
            await pilot.pause()
            assert shown(card) == []
            assert "2 steps · Running sleep  +2 -1" in groups(app)[-1].label().plain
            card.append_thinking("next")
            await pilot.pause()
            assert not any(b.is_expanded and b.display for b in app.query(ThinkingBlock)), "thinking stays closed"
            card.finish(1.0)
            await pilot.pause()
            await pilot.press("ctrl+o")
            assert len(shown(card)) == 5
            await _turn(app, pilot)
            assert not any(g.folded for g in groups(app)), "opened stays opened"
    run(go)


def test_subagents_fold_into_the_line_like_any_step():
    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 60)) as pilot:
            card = AssistantTurnCard("m")
            await app.query_one("#chat-scroll").mount(card)
            step(card, "read", "a.py")
            subs = []
            for role in ("Jets", "Airport"):
                sub = card.add_tool("subagent", "starting", allow_concurrent=True)
                sub.subagent_role = role
                subs.append(sub)
            await pilot.pause(0.6)
            (line,) = groups(app)
            assert shown(card) == [] and "3 steps · Waiting for 2 subagents" in line.label().plain
            subs[0].settle_subagent("completed", 12.0)
            assert "Waiting for Airport" in line.label().plain
            subs[1].mark_backgrounded("no-such-id")
            step(card, "read", "b.py")
            assert "1 in background" in line.label().plain and len(groups(app)) == 1
            await pilot.click(line)
            assert all(b.display for b in card.tool_blocks)
            assert "background" not in str(subs[0].header_widget.render())
            subs[1].settle_subagent("completed", 20.0)
            assert "background" not in line.label().plain + str(subs[1].header_widget.render())
            card.finish(1.0)
    run(go)


def test_a_hidden_background_command_notices_its_end(monkeypatch):
    from cmdai.agent.tasks import BackgroundTaskManager

    state = {"task_id": "t1", "cmd": "npm start", "running": True, "returncode": None, "elapsed": 2.0}
    mgr = BackgroundTaskManager()
    monkeypatch.setattr(BackgroundTaskManager, "_instance", mgr)
    monkeypatch.setattr(mgr, "list_tasks", lambda: [dict(state)])

    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 60)) as pilot:
            card = AssistantTurnCard("m")
            await app.query_one("#chat-scroll").mount(card)
            server = card.add_tool("command", "npm start")
            server.mark_backgrounded("t1")
            card.append_token("Done.")
            card.finish(1.0)
            await pilot.pause()
            (line,) = groups(app)
            assert shown(card) == [] and "1 in background" in line.label().plain
            state.update(running=False, returncode=0)
            await pilot.pause(2.6)
            assert not server.tool_running and "background" not in str(line.render())
    run(go)


def test_a_background_command_stays_inside_the_closed_line():
    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 60)) as pilot:
            card = AssistantTurnCard("m", has_thinking=True)
            await app.query_one("#chat-scroll").mount(card)
            step(card, "read", "a.py")
            server = card.add_tool("command", "npm start")
            server.mark_backgrounded("no-such-task")
            await pilot.pause(0.6)
            (line,) = groups(app)
            assert shown(card) == []
            assert line.label().plain.endswith("2 steps · Thinking · 1 in background")
            step(card, "command", "pytest")
            card.append_token("Done.")
            card.finish(1.0)
            await pilot.pause()
            assert shown(card) == [] and line.label().plain == "⌬  3 steps · 1 in background"
            await pilot.click(line)
            assert "npm start" in shown(card)
            await pilot.click(line)
            server.is_backgrounded = False
            server.finish({"success": True, "output": "bye"})
            await pilot.pause(1.4)
            assert "background" not in str(line.render()) and "3 steps" in str(line.render())
            assert line._watch is None and shown(card) == []
    run(go)


def test_ctrl_o_is_the_default_key():
    assert DEFAULT_KEYBINDS["toggle_steps"] == "ctrl+o"


def test_open_setting_shows_plain_rows_and_applies_at_once():
    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 60)) as pilot:
            app.settings = type("S", (), {"config": {"ui": {"fold_steps": True}}})()
            card = await _turn(app, pilot)
            assert shown(card) == []
            app.settings.config["ui"]["fold_steps"] = False
            app._set_steps_folded(None)
            await pilot.pause()
            assert len(shown(card)) == 4
            assert not any(g.display for g in groups(app)), "no summary line above plain rows"
            await pilot.press("ctrl+o")
            assert shown(card) == [] and all(g.display for g in groups(app))
    run(go)


def test_listing_a_folder_is_not_reading_a_file():
    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 60)) as pilot:
            card = AssistantTurnCard("m")
            await app.query_one("#chat-scroll").mount(card)
            card.add_tool("ls", "src")
            await pilot.pause()
            assert "1 step · Listing src" in groups(app)[0].label().plain
            card.finish_tool({"success": True}, tool_name="ls", target="src")
            card.finish(1.0)
            await pilot.pause()
            assert groups(app)[0].label().plain == "⌬  1 step"
    run(go)


def test_rows_never_vanish_between_the_stream_and_the_call():
    """Each call keeps one row from its first streamed character to its result."""
    async def go():
        for folded in (False, True):
            app = ChatApp()
            async with app.run_test(size=(100, 60)) as pilot:
                app.settings = type("S", (), {"config": {"ui": {"fold_steps": folded}}})()
                card = AssistantTurnCard("m")
                await app.query_one("#chat-scroll").mount(card)
                await pilot.pause()
                seen = []

                async def look():
                    await pilot.pause()
                    seen.append(sum(b.display for b in card.tool_blocks) + card.live_tool_widget.display + sum(g.display for g in groups(app)))

                calls = [("read", "a.py"), ("command", "pytest -q"), ("search", "token")]
                for i, (name, target) in enumerate(calls):
                    card.set_generating_tool(name, target, call_idx=i)
                    await look()
                card.announce_generating_tool()
                await look()
                for name, target in calls:
                    card.add_tool(name, target)
                    await look()
                    card.finish_tool({"success": True, "content": "ok"}, tool_name=name, target=target)
                    await look()
                assert seen == sorted(seen), f"rows vanished: {seen}"
                assert len(card.tool_blocks) == 3
                card.finish(1.0)
    run(go)


def test_line_names_the_last_step_until_the_reply_starts():
    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 60)) as pilot:
            card = AssistantTurnCard("m")
            await app.query_one("#chat-scroll").mount(card)
            await pilot.pause()
            card.add_tool("read", "a.py")
            await pilot.pause(0.6)
            card.finish_tool({"success": True, "content": "ok"}, tool_name="read", target="a.py")
            await pilot.pause(0.6)
            assert "1 step · Reading a.py" in groups(app)[0].label().plain
            card.append_token("Found it.")
            await pilot.pause(0.6)
            assert "Reading" not in groups(app)[0].label().plain
            card.finish(1.0)
    run(go)


def _screen_lines(app):
    rows = ["".join(seg.text for seg in strip).strip() for strip in app.screen._compositor.render_strips()]
    return [r for r in "\n".join(rows).strip().split("\n")]


class StyledApp(ChatApp):
    CSS = SWIFT_CSS


def test_folded_turn_is_one_line_per_part_with_even_spacing():
    async def go():
        app = StyledApp()
        async with app.run_test(size=(100, 60)) as pilot:
            card = AssistantTurnCard("m", has_thinking=True)
            await app.query_one("#chat-scroll").mount(card)
            await pilot.pause()
            card.append_thinking("First the plan.")
            step(card, "todo", "")
            step(card, "read", "a.py")
            card.append_token("Found it.")
            card.append_thinking("Now fix it.")
            card.append_token("Fixing.")
            step(card, "edit", "a.py")
            card.append_token("Done with it.")
            card.finish(1.0)
            await pilot.pause(0.3)
            rows = _screen_lines(app)
            text = "\n".join(rows)
            assert "Thinking" not in text and "Todo" not in text
            assert "⌬  2 steps" in text
            assert "\n\n\n" not in text, "one empty line between parts, never two"
            await pilot.click(groups(app)[0])
            assert any(b.display and not b.has_class("-folded") for b in app.query(ThinkingBlock))
    run(go)


def test_settings_preview_matches_the_chat():
    from cmdai.tui.modals.settings import SettingsModal

    async def go():
        for folded in (False, True):
            app = StyledApp()
            async with app.run_test(size=(100, 60)) as pilot:
                config = {"ui": {"fold_steps": folded, "show_tool_elapsed": False}}
                app.settings = type("S", (), {"config": config})()
                card = AssistantTurnCard("m", has_thinking=True)
                await app.query_one("#chat-scroll").mount(card)
                await pilot.pause()
                card.append_thinking("hmm")
                card.finish_thinking()
                for name, target in (("read", "src/auth.py"), ("read", "src/session.py")):
                    step(card, name, target, {"success": True})
                card.append_token("The token expires too early. I'll refresh it sooner.")
                for name, target in (("edit", "src/auth.py"), ("command", "pytest -q")):
                    step(card, name, target, {"success": True})
                card.append_token("The login fix is ready and all tests pass.")
                card.finish(8.4)
                await pilot.pause(0.3)
                preview = SettingsModal._steps_preview_text(type("M", (), {"settings": app.settings})()).plain

                def plain(lines):
                    # Times and line counts differ from run to run.
                    return [re.sub(r"  (·  )?\d+\.\d+s.*$| \(\d+ lines\)", "", r) for r in lines]
                assert plain(_screen_lines(app)[2:]) == plain(preview.split("\n"))
    run(go)
