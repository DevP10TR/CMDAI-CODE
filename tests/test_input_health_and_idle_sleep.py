import asyncio
import os
import subprocess
import sys
import time
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cmdai.core.settings import DEFAULT_CONFIG
from cmdai.tui.input_health import (
    ENABLE_LINE_INPUT,
    ENABLE_QUICK_EDIT_MODE,
    ENABLE_VIRTUAL_TERMINAL_INPUT,
    ENABLE_VIRTUAL_TERMINAL_PROCESSING,
    STD_INPUT_HANDLE,
    STD_OUTPUT_HANDLE,
    ensure_event_monitor_alive,
    ensure_windows_console_input_mode,
)
from cmdai.tui.modals.idle_sleep import IdleSleepModal, format_sleep_duration
from cmdai.tui.ui_bus import UIUpdateBus


def test_ensure_windows_console_input_mode_repairs_drift():
    fake_k32 = MagicMock()
    fake_k32.GetStdHandle.side_effect = lambda h: 100 if h == STD_INPUT_HANDLE else 200

    def _get_mode(handle, out_ptr):
        # ctypes.byref(DWORD) -> _obj
        obj = out_ptr._obj
        if handle == 100:
            # Missing VT input, QuickEdit + LineInput enabled
            obj.value = ENABLE_QUICK_EDIT_MODE | ENABLE_LINE_INPUT
        else:
            obj.value = 0
        return 1

    fake_k32.GetConsoleMode.side_effect = _get_mode
    fake_k32.SetConsoleMode.return_value = 1

    repaired = ensure_windows_console_input_mode(kernel32=fake_k32)
    assert repaired is True
    calls = fake_k32.SetConsoleMode.call_args_list
    assert (100, ENABLE_VIRTUAL_TERMINAL_INPUT) in [c.args for c in calls]
    assert (200, ENABLE_VIRTUAL_TERMINAL_PROCESSING) in [c.args for c in calls]


def test_ensure_event_monitor_alive_restarts_dead_thread():
    async def _run():
        dead_thread = MagicMock()
        dead_thread.is_alive.return_value = False
        exit_ev = MagicMock()
        exit_ev.is_set.return_value = False

        driver = MagicMock()
        driver._event_thread = dead_thread
        driver.exit_event = exit_ev
        driver.process_message = MagicMock()

        app = MagicMock()
        app._driver = driver

        new_thread = MagicMock()
        with patch("textual.drivers.win32.EventMonitor", return_value=new_thread) as mock_em:
            restarted = ensure_event_monitor_alive(app)

        assert restarted is True
        mock_em.assert_called_once()
        new_thread.start.assert_called_once()
        assert driver._event_thread is new_thread

    asyncio.run(_run())


def test_subprocess_calls_use_devnull_stdin():
    from cmdai.agent.tasks import BackgroundTaskManager
    from cmdai.core import notifier

    mgr = BackgroundTaskManager()
    with patch("cmdai.agent.tasks.subprocess.Popen") as mock_popen, patch("builtins.open", MagicMock()):
        mock_popen.return_value = MagicMock(pid=1234)
        mgr.spawn("echo hi", ".")
        args, kwargs = mock_popen.call_args
        os.unlink(args[0][-1])  # Bash would have deleted its script
        assert kwargs.get("stdin") is subprocess.DEVNULL

    with patch("cmdai.core.notifier.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        notifier._send_windows_toast("Title", "Msg")
        _, kwargs = mock_run.call_args
        assert kwargs.get("stdin") is subprocess.DEVNULL


def test_ui_update_bus_pause_and_bounded_ordered_queue():
    bus = UIUpdateBus()
    ran = []

    bus.set_paused(True)
    assert bus.is_paused() is True
    for i in range(bus.MAX_ORDERED_WHILE_PAUSED + 50):
        bus.post(lambda v=i: ran.append(v))
    bus.post(lambda: ran.append("latest"), coalesce_key="k1")

    # Draining while paused is a no-op
    assert bus.drain() == 0
    assert ran == []

    # Resuming drains bounded ordered + coalesced updates
    bus.set_paused(False)
    executed = bus.drain()
    assert executed == bus.MAX_ORDERED_WHILE_PAUSED + 1
    assert ran[0] == 50
    assert ran[-1] == "latest"


def test_idle_sleep_settings_defaults():
    s = DEFAULT_CONFIG["settings"]
    assert s["idle_sleep_enabled"] is True
    assert s["idle_sleep_minutes"] == 15
    assert s["idle_sleep_wake_on_finish"] is True


def test_idle_sleep_modal_layout_and_blue_finished_indicator():
    assert format_sleep_duration(0) == "00m 00s"
    assert format_sleep_duration(750) == "12m 30s"
    assert format_sleep_duration(3665) == "1h 01m"

    async def _run():
        from textual.app import App

        class _HostApp(App):
            pass

        app = _HostApp()
        async with app.run_test() as pilot:
            modal = IdleSleepModal(started_at=time.monotonic() - 10)
            app.push_screen(modal)
            await pilot.pause()

            title = modal.query_one("#sleep-title")
            elapsed = modal.query_one("#sleep-elapsed")
            fin = modal.query_one("#sleep-finished")
            hint = modal.query_one("#sleep-hint")

            assert "SLEEPING MODE" in str(title.render())
            assert "Sleeping for" in str(elapsed.render())
            assert fin.has_class("hidden")
            assert "Press any key or click to wake" in str(hint.render())

            modal.mark_agent_finished()
            await pilot.pause()
            assert not fin.has_class("hidden")
            assert "Agent finished" in str(fin.render())

            # Any key wakes (dismisses modal)
            await pilot.press("a")
            await pilot.pause()
            assert modal not in app.screen_stack

    asyncio.run(_run())


def test_idle_sleep_auto_wake_vs_blue_indicator():
    from cmdai.tui.app import CMDAICodeTUI

    app = CMDAICodeTUI.__new__(CMDAICodeTUI)
    app.settings = MagicMock()
    app.settings.config = {
        "settings": {
            "idle_sleep_enabled": True,
            "idle_sleep_minutes": 15,
            "idle_sleep_wake_on_finish": False,
        }
    }
    app._active_generation_sessions = set()
    app.current_session_id = "s1"
    app._is_sleeping = True
    app._sleep_had_active_agent = True
    app._sleep_modal = MagicMock()

    # Auto-wake OFF -> marks agent finished on modal instead of dismissing
    app._check_idle_sleep()
    app._sleep_modal.mark_agent_finished.assert_called_once()
    app._sleep_modal.dismiss.assert_not_called()

    # Auto-wake ON -> dismisses modal to return to chat
    app.settings.config["settings"]["idle_sleep_wake_on_finish"] = True
    app._sleep_had_active_agent = True
    app._sleep_modal.reset_mock()
    app._check_idle_sleep()
    app._sleep_modal.dismiss.assert_called_once_with(None)


def test_is_internal_nudge_text_filters_tool_response_blocks():
    from cmdai.tui.widgets.helpers import is_internal_nudge_text

    assert is_internal_nudge_text([{"type": "text", "text": "<tool_response>\nBackground done\n</tool_response>"}]) is True
    assert is_internal_nudge_text("[{'type': 'text', 'text': '<tool_response>ok</tool_response>'}]") is True
    assert is_internal_nudge_text("kontynuuj bez subagentów") is False


def test_clear_waiting_footer_hides_banner_and_stops_timer():
    from cmdai.tui.widgets.cards import AssistantTurnCard

    card = AssistantTurnCard.__new__(AssistantTurnCard)
    timer = MagicMock()
    footer = MagicMock()
    card._waiting_spin_timer = timer
    card._deferred_finish = ("text", {})
    card._waiting_subagents_count = 2
    card.footer_widget = footer

    card.clear_waiting_footer()
    timer.stop.assert_called_once()
    assert card._waiting_spin_timer is None
    assert card._waiting_subagents_count == 0
    footer.update.assert_called_with("")
    assert footer.styles.display == "none"


def test_sync_subagent_bg_hints_only_last_visible():
    from cmdai.tui.app import CMDAICodeTUI
    from cmdai.tui.widgets.cards import ToolBlock

    b1 = MagicMock(spec=ToolBlock)
    b1.tool_running = True
    b1.is_backgrounded = False
    b1.subagent_role = "Backend Reviewer"
    b1.tool_name = "subagent"
    b1.bg_hint_widget = MagicMock()
    b1.bg_hint_widget.styles.display = "block"

    b2 = MagicMock(spec=ToolBlock)
    b2.tool_running = True
    b2.is_backgrounded = False
    b2.subagent_role = "Frontend Reviewer"
    b2.tool_name = "subagent"
    b2.bg_hint_widget = MagicMock()
    b2.bg_hint_widget.styles.display = "block"

    app = CMDAICodeTUI.__new__(CMDAICodeTUI)
    app.query = MagicMock(return_value=[b1, b2])
    app._sync_subagent_bg_hints()

    assert b1.bg_hint_widget.styles.display == "none"
    assert b2.bg_hint_widget.styles.display == "block"


def test_pause_and_resume_local_widget_timers():
    from cmdai.tui.app import CMDAICodeTUI
    from cmdai.tui.widgets.cards import ToolBlock

    t = MagicMock()
    w = MagicMock(spec=ToolBlock)
    w._spinner_timer = t
    w.is_mounted = True
    w.tool_running = True

    app = CMDAICodeTUI.__new__(CMDAICodeTUI)
    app._sleep_paused_timers = []
    app.query = MagicMock(side_effect=lambda cls: [w] if cls is ToolBlock else [])

    app._pause_local_widget_timers()
    t.pause.assert_called_once()
    assert len(app._sleep_paused_timers) == 1

    app._resume_local_widget_timers()
    t.resume.assert_called_once()
    w.update_header.assert_called_once()
    assert app._sleep_paused_timers == []


def test_browser_agent_parses_dsml_tool_calls():
    from cmdai.browser.agent import _extract_json_obj

    spaced_dsml = (
        '< | DSML | calls>\n'
        '< | DSML | invoke name="click">\n'
        '< | DSML | parameter name="index" string="false">21</ | DSML | parameter>\n'
        '</ | DSML | invoke>\n'
        '</ | DSML | calls>'
    )
    assert _extract_json_obj(spaced_dsml) == {"action": "click", "index": 21}

    fullwidth_dsml = (
        '<｜DSML｜function_calls>\n'
        '<｜DSML｜invoke name="type">\n'
        '<｜DSML｜parameter name="index" string="false">3</｜DSML｜parameter>\n'
        '<｜DSML｜parameter name="text" string="true">hello</｜DSML｜parameter>\n'
        '<｜DSML｜parameter name="submit" string="false">true</｜DSML｜parameter>\n'
        '</｜DSML｜invoke>\n'
        '</｜DSML｜function_calls>'
    )
    assert _extract_json_obj(fullwidth_dsml) == {
        "action": "type",
        "index": 3,
        "text": "hello",
        "submit": True,
    }


def test_idle_sleep_modal_has_uniform_black_background_no_box():
    assert "background: #000000;" in IdleSleepModal.DEFAULT_CSS
    assert "rgba(" not in IdleSleepModal.DEFAULT_CSS


def test_bottom_status_bar_bg_indicator_left_of_context():
    from cmdai.tui.widgets.status_bars import BottomStatusBar

    async def _run():
        from textual.app import App, ComposeResult

        bar = BottomStatusBar(workdir="E:/MultiLLMAPI")

        class _HostApp(App):
            def compose(self) -> ComposeResult:
                yield bar

        app = _HostApp()
        async with app.run_test() as pilot:
            await pilot.pause()
            ind = bar.query_one("#bottom-bg-indicator")
            sep = bar.query_one("#bottom-bg-sep")
            tok = bar.query_one("#bottom-token-counter")

            assert ind.has_class("hidden")
            assert sep.has_class("hidden")

            bar.set_bg_count(2)
            await pilot.pause()
            assert not ind.has_class("hidden")
            assert not sep.has_class("hidden")
            assert "&bg 2" in str(ind.render())
            # Positioned to the left of the token counter
            children = list(bar.children)
            assert children.index(ind) < children.index(tok)

            bar.set_bg_count(0)
            await pilot.pause()
            assert ind.has_class("hidden")
            assert sep.has_class("hidden")

    asyncio.run(_run())


def test_sanitize_model_session_title_rejects_thinking_and_echoes():
    from cmdai.tui.app_parts.sessions_mixin import sanitize_model_session_title

    # Empty title falls back to clean prompt title
    assert sanitize_model_session_title("", "Napraw logowanie OAuth") == "Napraw logowanie OAuth"

    # Meta-commentary / prompt echo is rejected
    assert (
        sanitize_model_session_title(
            "We need answer only short title in Polish, 2-5 wor",
            "Popraw wykres w Overview",
        )
        == "Popraw wykres w Overview"
    )

    # <think> blocks are stripped and clean title is kept
    assert (
        sanitize_model_session_title(
            "<think>Let me think...</think>\nNaprawa wykresu Overview",
            "fallback",
        )
        == "Naprawa wykresu Overview"
    )


def test_bg_count_excludes_foreground_subagents():
    from cmdai.tui.app import CMDAICodeTUI

    mgr = MagicMock()
    mgr.has_active_background.return_value = True
    mgr.has_finished_notifications.return_value = False
    mgr.list_tasks.return_value = [{"status": "running", "session_id": "s1"}]
    mgr.list_subagents.return_value = [
        {"status": "running", "background": False, "session_id": "s1"},
        {"status": "running", "background": False, "session_id": "s1"},
        {"status": "running", "background": False, "session_id": "s1"},
    ]

    bar = MagicMock()
    app = CMDAICodeTUI.__new__(CMDAICodeTUI)
    app.current_session_id = "s1"
    app._active_generation_sessions = set()
    app._last_bg_active = False
    app._last_bottom_bg_count = None
    app._meta_spinner_idx = 0
    app._current_assistant_card = None
    app.in_chat_mode = False
    app._get_cached_meta_widget = lambda sel, cls=None: bar if sel == "#bottom-status-bar" else None
    app._update_meta_bars = MagicMock()
    app.query = MagicMock(return_value=[])

    with patch("cmdai.agent.tasks.BackgroundTaskManager.get_instance", return_value=mgr):
        app._tick_meta_spinner()
    bar.set_bg_count.assert_called_with(1)

    mgr.list_subagents.return_value[0]["background"] = True
    with patch("cmdai.agent.tasks.BackgroundTaskManager.get_instance", return_value=mgr):
        app._tick_meta_spinner()
    bar.set_bg_count.assert_called_with(2)

    # A 3-member backgrounded team counts as 1 (plus 1 task = 2 total)
    mgr.list_subagents.return_value = [
        {"status": "running", "background": True, "session_id": "s1", "team": "Audyt Koled"},
        {"status": "running", "background": True, "session_id": "s1", "team": "Audyt Koled"},
        {"status": "running", "background": True, "session_id": "s1", "team": "Audyt Koled"},
    ]
    app._last_bottom_bg_count = None
    with patch("cmdai.agent.tasks.BackgroundTaskManager.get_instance", return_value=mgr):
        app._tick_meta_spinner()
    bar.set_bg_count.assert_called_with(2)


def test_ui_update_bus_preserves_chronological_order():
    bus = UIUpdateBus()
    order = []
    bus.set_paused(True)
    bus.post(lambda: order.append("tool_gen_1"), coalesce_key="tool_gen:s1")
    bus.post(lambda: order.append("tool_gen_2"), coalesce_key="tool_gen:s1")
    bus.post(lambda: order.append("card_finish"))
    bus.set_paused(False)
    bus.drain()
    # Coalesced tool_gen posted BEFORE card_finish must run BEFORE card_finish
    assert order == ["tool_gen_2", "card_finish"]
