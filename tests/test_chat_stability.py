"""The chat stays correct and fast: tool rows, Done, scrolling, sending, history."""

import asyncio
import json
import threading
import time
from unittest.mock import patch

import pytest
from textual import events
from textual.app import App
from textual.containers import VerticalScroll

from cmdai.core import settings as settings_mod
from cmdai.tui.app import CMDAICodeTUI
from cmdai.tui.ui_bus import UIUpdateBus
from cmdai.tui.widgets import AssistantTurnCard, AutoExpandingInput, ToolBlock, UserMessageCard

STREAM = "cmdai.tui.app_parts.worker_mixin.stream_chat_completion"


class _CardApp(App):
    def compose(self):
        yield VerticalScroll(id="cs")


def _with_card(body):
    async def _run():
        app = _CardApp()
        async with app.run_test(size=(100, 30)) as pilot:
            card = AssistantTurnCard("test-model", has_thinking=False)
            await app.query_one("#cs").mount(card)
            await pilot.pause()
            await body(app, card, pilot)

    asyncio.run(_run())


def _rows(card):
    return [b.tool_name for b in card.flow_container.query(ToolBlock)]


@pytest.mark.parametrize("calls", [
    [("grep", "foo"), ("read", "E:/b.py"), ("write", "E:/c.py")],
    [("write", "E:/a.py"), ("read", "E:/b.py"), ("read", "E:/d.py"), ("grep", "foo")],
    [("command", "npm run"), ("command", "npm run build"), ("read", "E:/a.py")],
    [("read", f"E:/f{i}.py") for i in range(12)],
])
def test_parallel_calls_show_one_row_each(calls):
    async def body(app, card, pilot):
        for idx, (name, target) in enumerate(calls):
            card.set_generating_tool(name, target, "", call_idx=idx)
        for name, target in calls:
            card.add_tool(name, target)
            await pilot.pause()
            card.finish_tool({"success": True, "content": "x"}, tool_name=name, target=target)
            await pilot.pause()
        assert _rows(card) == [name for name, _ in calls]
        # Late stream events of finished calls draw nothing.
        for idx, (name, target) in enumerate(calls):
            card.set_generating_tool(name, target, "late", call_idx=idx)
        await pilot.pause()
        assert card.generating_tool_name == ""
        assert len(_rows(card)) == len(calls)

    _with_card(body)


def test_repeated_real_calls_keep_their_own_rows_and_unstarted_ones_leave():
    async def body(app, card, pilot):
        for _ in range(2):
            card.add_tool("read", "E:/a.py")
            card.finish_tool({"success": True, "content": "x"}, tool_name="read", target="E:/a.py")
        await pilot.pause()
        assert _rows(card) == ["read", "read"]
        card.set_generating_tool("grep", "never", "", call_idx=0)
        card.set_generating_tool("read", "E:/z.py", "", call_idx=1)
        await pilot.pause()
        assert _rows(card) == ["read", "read", "grep", "read"]
        card.finish(1.0)
        await pilot.pause()
        assert _rows(card) == ["read", "read"]

    _with_card(body)


def test_late_server_tool_progress_does_not_redraw_it():
    async def body(app, card, pilot):
        for phase in ("running", "done", "progress"):
            card.note_server_tool("command", phase, "npm test")
        await pilot.pause()
        assert len(_rows(card)) == 1
        assert card.generating_tool_name == ""

    _with_card(body)


def test_done_stays_after_the_next_message():
    async def body(app, card, pilot):
        card.update_content("answer")
        card.finish(3.0, 5, 1.0)
        card.clear_waiting_footer()
        await pilot.pause()
        assert "Done" in str(card.footer_widget.render())
        assert card.footer_widget.display

    _with_card(body)


def test_card_waiting_for_subagents_gets_done_on_the_next_message():
    async def body(app, card, pilot):
        block = card.add_tool("subagent", "Reviewer")
        block.subagent_role = "Reviewer"
        card.finish(3.0, 5, 1.0)
        assert "waiting for results" in str(card.footer_widget.render())
        card.clear_waiting_footer()
        await pilot.pause()
        assert "Done" in str(card.footer_widget.render())
        assert block.tool_running

    _with_card(body)


def test_bus_flush_keeps_order_and_slow_drain_continues_next_frame():
    bus, seen = UIUpdateBus(), []
    for i in range(3):
        bus.post(lambda i=i: seen.append(i))
    bus.flush()
    assert seen == [0, 1, 2]

    seen.clear()
    for i in range(4):
        bus.post(lambda i=i: (time.sleep(0.03), seen.append(i)))
    bus.drain()
    assert 0 < len(seen) < 4
    for _ in range(12):
        bus.drain()
    assert seen == [0, 1, 2, 3]


# ── Whole application ──────────────────────────────────────────────────────


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    base, project = tmp_path / "base", tmp_path / "project"
    base.mkdir()
    project.mkdir()
    monkeypatch.chdir(project)
    # Nothing here may touch the user's settings or prompt history.
    monkeypatch.setattr(settings_mod.SettingsManager, "_write_shared_providers", lambda *a, **k: None)
    monkeypatch.setattr(AutoExpandingInput, "_HISTORY_FILE", str(tmp_path / "history.json"))
    monkeypatch.setattr(AutoExpandingInput, "_SHARED_HISTORY", [])
    cfg = settings_mod.SettingsManager(str(base))
    monkeypatch.setattr(settings_mod, "_instance", cfg)
    cfg.config.setdefault("ui", {}).update(desktop_notifications=False, auto_name_sessions=False)
    cfg.config.update(default_provider="openai", default_model="m", fallback_model="")

    def _make():
        app = CMDAICodeTUI()
        app.workdir = str(project)
        app.agent_ctx.workdir = app.agent_ctx.current_cwd = str(project)
        app.current_provider, app.current_model_id = "openai", "m"
        app.agent_mode = "auto"
        return app

    _make.project = project
    return _make


async def _until(pilot, cond, timeout=8.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "condition not reached"
        await pilot.pause(0.02)


def _reply(text="The answer is complete."):
    def fake(*args, on_token=None, **kwargs):
        on_token(text)
        return text, ""
    return fake


def _wheel(widget, kind, times):
    for _ in range(times):
        getattr(widget, "on_mouse_scroll_down" if kind is events.MouseScrollDown else "on_mouse_scroll_up")(
            kind(widget, 5, 5, 0, 0, 0, False, False, False, 5, 5)
        )


def _add_turns(app, count):
    chat = app.query_one("#chat-scroll")
    cards = []
    for i in range(count):
        card = AssistantTurnCard("m", has_thinking=False, turn_id=1000 + i)
        chat.mount(card)
        card.update_content("## Title\n\n" + "long words " * 40 + "\n\n- one\n- two\n\n```py\nprint(1)\n```\n")
        for j in range(3):
            card.add_tool("read", f"E:/f{j}.py")
            card.finish_tool({"success": True, "content": "x"}, tool_name="read", target=f"E:/f{j}.py")
        card.finish(1.0, 5, 1.0)
        cards.append(card)
    return chat, cards


def test_scrolling_back_down_reaches_the_real_end(make_app):
    async def run():
        app = make_app()
        async with app.run_test(size=(100, 30)) as pilot:
            app._switch_to_chat()
            chat, cards = _add_turns(app, 5)
            last = cards[-1]
            await pilot.pause(0.2)
            app.action_scroll_chat_bottom()
            await pilot.pause(0.1)
            _wheel(chat, events.MouseScrollUp, 4)
            await pilot.pause(0.1)
            assert not app.auto_scroll_enabled
            dock = app.query_one("#bottom-dock")
            assert chat.region.bottom <= dock.region.y, "the jump bar must not cover the chat"
            # The answer grows and the wheel returns before it is measured.
            last.is_generating = True
            last.update_content("\n\n".join(f"line {i}" for i in range(40)))
            last.finish(1.0, 5, 1.0)
            _wheel(chat, events.MouseScrollDown, 8)
            await pilot.pause(0.3)
            await _until(pilot, lambda: chat.scroll_y == chat.max_scroll_y)
            assert app.auto_scroll_enabled
            assert last.footer_widget.region.bottom <= chat.region.bottom
            # Reading above is never interrupted.
            _wheel(chat, events.MouseScrollUp, 5)
            y = chat.scroll_y
            app._scroll_chat_to_end_if_enabled()
            await pilot.pause(0.2)
            assert chat.scroll_y == y

    asyncio.run(run())


def test_old_turns_freeze_and_thaw_without_moving_the_chat(make_app):
    async def run():
        app = make_app()
        async with app.run_test(size=(120, 30)) as pilot:
            app._switch_to_chat()
            chat, cards = _add_turns(app, 20)
            await pilot.pause(0.3)
            app.action_scroll_chat_bottom()
            await pilot.pause(0.2)
            height = chat.virtual_size.height
            for _ in range(3):
                chat.history.update()
                await pilot.pause(0.1)
            assert cards[0].is_frozen and not cards[-1].is_frozen
            assert chat.virtual_size.height == height
            app.action_scroll_chat_top()
            await pilot.pause(0.3)
            assert not cards[0].is_frozen
            assert cards[0].header_widget.region.height == 1
            assert chat.virtual_size.height == height
            # A narrower window wraps differently: nothing keeps an old height.
            await pilot.resize_terminal(80, 30)
            await pilot.pause(0.3)
            assert not any(c.is_frozen for c in cards)
            narrow = chat.virtual_size.height
            assert narrow != height
            for _ in range(3):
                chat.history.update()
                await pilot.pause(0.1)
            assert cards[-1].is_frozen
            assert chat.virtual_size.height == narrow

    asyncio.run(run())


def test_enter_twice_sends_once_and_message_right_after_done_starts(make_app):
    async def run():
        app = make_app()
        with patch(STREAM, side_effect=_reply()) as stream:
            async with app.run_test(size=(120, 40)) as pilot:
                app._switch_to_chat()
                inp = app.query_one("#prompt-input", AutoExpandingInput)
                inp.text = "first"
                inp.action_submit()
                inp.action_submit()
                await _until(pilot, lambda: not app.is_generating)
                first = app._current_assistant_card
                assert "Done" in str(first.footer_widget.render())
                assert app._get_prompt_queue() == []
                inp.text = "second"
                inp.action_submit()
                assert app._get_prompt_queue() == []
                await _until(pilot, lambda: not app.is_generating and app._current_assistant_card is not first)
                await _until(pilot, lambda: not app._active_generation_data)
                assert stream.call_count == 2
                assert [m["content"] for m in app.messages if m["role"] == "user"] == ["first", "second"]
                assert "Done" in str(first.footer_widget.render())

    asyncio.run(run())


def test_message_after_cancel_starts_and_history_stays_in_order(make_app):
    release = threading.Event()

    def slow(*args, on_token=None, messages=None, **kwargs):
        if "second" in str(messages[-1]["content"]):
            on_token("Second answer.")
            return "Second answer.", ""
        on_token("Partial answer")
        release.wait(5)
        return "Partial answer", ""

    async def run():
        app = make_app()
        with patch(STREAM, side_effect=slow):
            async with app.run_test(size=(120, 40)) as pilot:
                app._handle_submit("first", from_hero=True)
                await _until(pilot, lambda: "Partial" in app._current_assistant_card.raw_text)
                first = app._current_assistant_card
                app._perform_full_cancel()
                await pilot.pause()
                assert "Cancelled" in str(first.footer_widget.render())
                app._handle_submit("second")
                release.set()
                await _until(pilot, lambda: not app._active_generation_data)
                assert "Cancelled" in str(first.footer_widget.render())
                assert "Done" in str(app._current_assistant_card.footer_widget.render())
                assert [m["content"] for m in app.messages] == [
                    "first", "Partial answer", "second", "Second answer.",
                ]

    try:
        asyncio.run(run())
    finally:
        release.set()


@pytest.mark.parametrize("blocked", [False, True])
def test_prompt_hooks_do_not_block_the_interface(make_app, blocked):
    hooks = make_app.project / ".cmdaicode"
    hooks.mkdir()
    (hooks / "hooks.json").write_text(json.dumps({"UserPromptSubmit": [{"command": "x"}]}), encoding="utf-8")
    gate = threading.Event()

    def hook(workdir, prompt, *args, **kwargs):
        gate.wait(5)
        return {"blocked": blocked, "reason": "no", "context": "" if blocked else "extra"}

    async def run():
        app = make_app()
        with patch(STREAM, side_effect=_reply()), patch(
            "cmdai.core.custom_extensions.run_user_prompt_hooks", side_effect=hook
        ):
            async with app.run_test(size=(120, 40)) as pilot:
                app._handle_submit("hello", from_hero=True)
                await pilot.pause()
                assert len(app.query(UserMessageCard)) == 1 and not app.is_generating
                gate.set()
                await _until(pilot, lambda: app._submit_pending is None)
                if blocked:
                    await pilot.pause(0.1)
                    assert app.query_one("#prompt-input", AutoExpandingInput).text == "hello"
                    assert len(app.query(UserMessageCard)) == 0 and app.messages == []
                else:
                    await _until(pilot, lambda: not app.is_generating)
                    assert "extra" in app.messages[0]["content"]
                    assert len(app.query(UserMessageCard)) == 1

    try:
        asyncio.run(run())
    finally:
        gate.set()


def test_context_limit_lookup_never_runs_on_the_ui_thread(make_app):
    threads = []

    def lookup(*args, **kwargs):
        threads.append(threading.get_ident())
        time.sleep(0.2)
        return 64000, True, "provider_api"

    async def run():
        app = make_app()
        with patch("cmdai.core.resource_limits.resolve_context_limit", side_effect=lookup):
            async with app.run_test(size=(120, 40)) as pilot:
                for _ in range(20):
                    app._update_meta_bars()
                await _until(pilot, lambda: app._dynamic_limit() == 64000)
        assert threading.get_ident() not in threads
        assert len(threads) == 1

    asyncio.run(run())
