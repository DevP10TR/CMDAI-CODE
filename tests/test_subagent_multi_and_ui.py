"""Tests for multi-subagent single-tool spawning and distinct subagent UI blocks."""

import pytest

from cmdai.agent.runner import expand_subagent_calls
from cmdai.agent.tool_specs import TOOL_DEFINITIONS


def test_subagent_tool_spec_supports_multi_subagents_array():
    spec = next((t for t in TOOL_DEFINITIONS if t.get("name") == "subagent"), None)
    assert spec is not None
    props = spec["parameters"]["properties"]
    assert "subagents" in props
    assert props["subagents"]["type"] == "array"
    item_props = props["subagents"]["items"]["properties"]
    assert "name" in item_props
    assert "task" in item_props


def test_expand_subagent_calls_single_and_batch():
    single = expand_subagent_calls([{"name": "Core", "task": "Build models"}])
    assert len(single) == 1
    assert single[0]["role"] == "Core"
    assert single[0]["goal"] == "Build models"
    assert single[0]["background"] == "false"

    batch = expand_subagent_calls([
        {
            "background": True,
            "subagents": [
                {"name": "Core", "task": "Build core models"},
                {"name": "Adapters", "task": "Build adapters"},
                {"name": "Visibility", "task": "Build visibility", "background": False},
            ],
        }
    ])
    assert len(batch) == 3
    assert [b["role"] for b in batch] == ["Core", "Adapters", "Visibility"]
    assert [b["goal"] for b in batch] == ["Build core models", "Build adapters", "Build visibility"]
    assert [b["background"] for b in batch] == ["true", "true", "false"]


@pytest.mark.asyncio
async def test_add_tool_does_not_overwrite_running_subagent_block():
    """Creating a second subagent while the first is running/backgrounded must create a new block."""
    from textual.app import App, ComposeResult

    from cmdai.tui.widgets.cards import AssistantTurnCard

    class _TestApp(App):
        def compose(self) -> ComposeResult:
            yield AssistantTurnCard("test-model", id="card")

    app = _TestApp()
    async with app.run_test() as pilot:
        card = app.query_one("#card", AssistantTurnCard)
        core_blk = card.add_tool("subagent", "starting", allow_concurrent=True)
        core_blk.subagent_id = "subagent_1_0_1"
        core_blk.subagent_role = "Core"
        core_blk.is_backgrounded = True

        engine_blk = card.add_tool("subagent", "starting", allow_concurrent=True)
        engine_blk.subagent_id = "subagent_1_1_1"
        engine_blk.subagent_role = "Engine"

        await pilot.pause()

        assert core_blk is not engine_blk
        assert core_blk.subagent_role == "Core"
        assert core_blk.subagent_id == "subagent_1_0_1"
        assert engine_blk.subagent_role == "Engine"
        assert engine_blk.subagent_id == "subagent_1_1_1"
        assert len(card.tool_blocks) == 2


def test_format_subagent_activity_short_labels():
    from cmdai.tui.widgets.cards import _format_subagent_activity

    assert _format_subagent_activity("thinking") == "Thinking"
    assert _format_subagent_activity("Thinking …") == "Thinking"
    assert _format_subagent_activity("starting") == "Thinking"
    assert _format_subagent_activity("read src/app.py") == "Reading"
    assert _format_subagent_activity("write showlimits/models.py") == "Writing"
    assert _format_subagent_activity("edit main.py") == "Editing"
    assert _format_subagent_activity("command pytest -q") == "Running"
    assert _format_subagent_activity("grep pattern") == "Searching"
    assert _format_subagent_activity("ls .") == "Listing"
    assert _format_subagent_activity("web https://example.com") == "Fetching"


def test_format_tool_call_as_xml_expands_multi_subagents():
    from cmdai.agent.runner import AgentRunner
    from cmdai.agent.tool_specs import format_tool_call_as_xml
    from cmdai.agent.tools import AgentContext

    xml = format_tool_call_as_xml(
        "subagent",
        {
            "background": True,
            "worktree": False,
            "subagents": [
                {"name": "Core", "system": "Build core", "task": "Create models.py"},
                {"name": "Adapters", "task": "Create adapters"},
                {"name": "UI", "task": "Create UI", "background": False},
            ],
        },
    )

    runner = AgentRunner(AgentContext(workdir="."))
    calls = runner.parse_xml_tool_calls(xml)
    assert len(calls) == 3
    assert [c[0] for c in calls] == ["subagent", "subagent", "subagent"]
    assert [c[1]["name"] for c in calls] == ["Core", "Adapters", "UI"]
    assert [c[1]["goal"] for c in calls] == ["Create models.py", "Create adapters", "Create UI"]
    assert [c[1].get("background") for c in calls] == ["true", "true", None]
    assert [c[1].get("worktree") for c in calls] == ["false", "false", "false"]


@pytest.mark.asyncio
async def test_waiting_subagents_footer_shows_live_active_count():
    from textual.app import App, ComposeResult

    from cmdai.tui.widgets.cards import AssistantTurnCard

    class _TestApp(App):
        def compose(self) -> ComposeResult:
            yield AssistantTurnCard("test-model", id="card")

    app = _TestApp()
    async with app.run_test() as pilot:
        card = app.query_one("#card", AssistantTurnCard)
        b1 = card.add_tool("subagent", "starting", allow_concurrent=True)
        b1.subagent_role = "Architect"
        b2 = card.add_tool("subagent", "starting", allow_concurrent=True)
        b2.subagent_role = "Store"

        card.finish(1.0, 100, 10.0)
        await pilot.pause()
        assert str(card.footer_widget.render()) == "⌬  2 subagents · waiting for results"

        b1.tool_running = False
        card.maybe_finish_after_subagent()
        await pilot.pause()
        assert str(card.footer_widget.render()) == "⌬  1 subagent · waiting for results"


def test_team_board_dm_list_and_reactive_wakeup():
    import threading

    from cmdai.agent.subagents.team_board import TeamBoard, TeamBoardRegistry

    reg = TeamBoardRegistry.get_instance()
    reg.clear_session("sess_team_test")
    b_back = reg.get_or_create("sess_team_test", "Backend")
    b_front = reg.get_or_create("sess_team_test", "Frontend")
    assert b_back is not b_front

    b_back.register_member("Architect")
    b_back.register_member("API")
    b_back.send_message("Architect", "all", "Models ready")
    b_back.send_message("API", "Architect", "Can we add reset_at?")

    chats = b_back.list_chats("Architect")
    by_chat = {c["chat"]: c for c in chats}
    assert by_chat["all"]["total"] == 1
    assert by_chat["API"]["unread"] == 1

    dm_msgs = b_back.read_chat("Architect", with_role="API")
    assert len(dm_msgs) == 1
    assert dm_msgs[0]["content"] == "Can we add reset_at?"
    assert len(b_back.list_dm_pairs()) == 1

    # Reactive wakeup: Architect goes idle while API is active; API sends a DM -> Architect wakes up!
    woken_result = []

    def _waiter():
        b_back.mark_idle("Architect")
        woken_result.append(b_back.wait_for_wakeup_or_team_done("Architect", poll_interval=0.05))

    t = threading.Thread(target=_waiter, daemon=True)
    t.start()
    import time
    time.sleep(0.08)
    b_back.send_message("API", "Architect", "Please check endpoint schema")
    t.join(timeout=2.0)
    assert woken_result == [True]
    reg.clear_session("sess_team_test")


@pytest.mark.asyncio
async def test_team_workspace_modal_renders_channels_and_dms():
    from textual.app import App, ComposeResult

    from cmdai.agent.subagents.team_board import TeamBoard
    from cmdai.tui.modals.team_workspace import TeamWorkspaceModal

    board = TeamBoard(team_name="Backend")
    board.register_member("Architect")
    board.register_member("API")
    board.send_message("Architect", "all", "Shared contract ready")
    board.send_message("API", "Architect", "Private DM check")

    class _TestApp(App):
        def compose(self) -> ComposeResult:
            yield from ()

    app = _TestApp()
    async with app.run_test() as pilot:
        modal = TeamWorkspaceModal(team_name="Backend", board=board)
        app.push_screen(modal)
        await pilot.pause()
        keys = [it["key"] for it in modal._nav_items]
        assert "channel:all" in keys
        assert any(k.startswith("dm:") for k in keys)
        assert "agent:architect" in keys
        assert "agent:api" in keys


def test_malformed_deepseek_dsml_parses_tool_and_attributes():
    from cmdai.agent.runner import AgentRunner
    from cmdai.agent.tools import AgentContext

    runner = AgentRunner(AgentContext(workdir="."))
    raw = '< | DSML | invoke name="read path="src/player.js" />"> </ | DSML | invoke>'
    calls = runner.parse_xml_tool_calls(raw)
    assert len(calls) == 1
    t_name, t_args = calls[0]
    assert t_name == "read"
    assert t_args.get("path") == "src/player.js"


def test_enable_worktree_defaults_to_false():
    from cmdai.core.settings import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["settings"]["enable_worktree"] is False


def test_single_flight_deduplication_and_per_file_write_lock():
    import threading
    import time
    from cmdai.agent.subagents.orchestrator import _FileWriteLockManager, _SingleFlightToolCache

    cache = _SingleFlightToolCache(ttl_seconds=2.0)
    exec_count = [0]
    lock = threading.Lock()

    def _slow_read():
        with lock:
            exec_count[0] += 1
        time.sleep(0.08)
        return {"success": True, "content": "hello"}

    key = cache.make_key("read", {"path": "src/app.py"}, ".")
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(cache.run(key, _slow_read, allow_ttl_cache=True)))
        for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=3.0)

    assert exec_count[0] == 1
    assert len(results) == 4
    assert all(r["content"] == "hello" for r in results)

    # Per-file write lock serializes concurrent writes to the same file
    flm = _FileWriteLockManager()
    active_writers = [0]
    max_concurrent = [0]

    def _write_task():
        lk = flm.acquire(".", "src/player.js")
        try:
            active_writers[0] += 1
            max_concurrent[0] = max(max_concurrent[0], active_writers[0])
            time.sleep(0.03)
            active_writers[0] -= 1
        finally:
            if lk is not None:
                lk.release()

    wt = [threading.Thread(target=_write_task) for _ in range(3)]
    for t in wt:
        t.start()
    for t in wt:
        t.join(timeout=3.0)
    assert max_concurrent[0] == 1


def test_subagent_stream_coalesces_text_and_thinking_deltas():
    from cmdai.agent.subagents.stream import SubagentStream

    stream = SubagentStream("s1")
    stream.append("thinking_delta", text="First ")
    stream.append("thinking_delta", text="thought.")
    stream.append("text_delta", text="Hello ")
    stream.append("text_delta", text="world!")

    assert len(stream._events) == 2
    assert stream._events[0].kind == "thinking_delta"
    assert stream._events[0].data["text"] == "First thought."
    assert stream._events[1].kind == "text_delta"
    assert stream._events[1].data["text"] == "Hello world!"


def test_queued_semaphore_serializes_and_reports_position():
    import threading
    import time
    from cmdai.agent.subagents.orchestrator import _QueuedSemaphore
    from cmdai.tui.widgets.cards import _format_subagent_activity

    assert _format_subagent_activity("queue") == "Queue"

    qsem = _QueuedSemaphore(1)
    queued_positions = []
    active = [0]
    max_active = [0]

    def _worker(hold_first: bool):
        qsem.acquire_with_position(lambda pos: queued_positions.append(pos))
        try:
            active[0] += 1
            max_active[0] = max(max_active[0], active[0])
            time.sleep(0.08 if hold_first else 0.02)
            active[0] -= 1
        finally:
            qsem.release()

    t1 = threading.Thread(target=_worker, args=(True,))
    t1.start()
    time.sleep(0.02)
    t2 = threading.Thread(target=_worker, args=(False,))
    t2.start()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert max_active[0] == 1
    assert queued_positions == [1]


def test_file_backed_subagent_stream_tails_jsonl_incrementally(tmp_path):
    import json
    from cmdai.agent.subagents.worker_proc import FileBackedSubagentStream

    jsonl_p = tmp_path / "s1.jsonl"
    with open(jsonl_p, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"seq": 1, "agent_id": "s1", "kind": "thinking_delta", "timestamp": 1.0, "data": {"text": "Plan"}}) + "\n")
        fh.write(json.dumps({"seq": 2, "agent_id": "s1", "kind": "tool_start", "timestamp": 2.0, "data": {"tool": "read", "target": "a.py"}}) + "\n")

    stream = FileBackedSubagentStream(str(jsonl_p), "s1")
    evs1 = stream.since(0)
    assert len(evs1) == 2
    assert evs1[0].kind == "thinking_delta"
    assert evs1[1].data["tool"] == "read"

    with open(jsonl_p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"seq": 3, "agent_id": "s1", "kind": "text_delta", "timestamp": 3.0, "data": {"text": "Done"}}) + "\n")

    evs2 = stream.since(2)
    assert len(evs2) == 1
    assert evs2[0].seq == 3
    assert evs2[0].data["text"] == "Done"


def test_streaming_markup_filter_strips_chunked_dsml():
    from cmdai.agent.render import StreamingMarkupFilter

    flt = StreamingMarkupFilter(keep_thinking=False)
    sample = (
        "Sprawdzam kod.\n"
        "<｜DSML｜function_calls>"
        '<｜DSML｜invoke name="search">'
        '<｜DSML｜parameter name="path">src/core.js</｜DSML｜parameter>'
        '<｜DSML｜parameter name="query">dy</｜DSML｜parameter>'
        "</｜DSML｜invoke>"
        "</｜DSML｜function_calls>\n"
        "<|DSML|invoke name=\"search\">"
        "<|DSML|parameter name=\"path\">src</|DSML|parameter>"
        "<|DSML|parameter name=\"query\">invert</|DSML|parameter>"
        "</|DSML|invoke>"
        "Gotowe."
    )
    out_parts = [flt.feed(sample[i : i + 5]) for i in range(0, len(sample), 5)]
    out_parts.append(flt.flush())
    result = "".join(out_parts)
    assert "Sprawdzam kod." in result
    assert "Gotowe." in result
    assert "src/core.js" not in result
    assert "invert" not in result
    assert "DSML" not in result


def test_malformed_dsml_closing_tag_without_leading_pipe():
    from cmdai.agent.render import StreamingMarkupFilter, strip_internal_markup

    assert strip_internal_markup("Hello\n</DSML | >\nWorld").strip() == "Hello\n\nWorld"
    flt = StreamingMarkupFilter(keep_thinking=False)
    sample = "A\n</DSML | >\nB"
    out = "".join(flt.feed(sample[i : i + 3]) for i in range(0, len(sample), 3)) + flt.flush()
    assert "DSML" not in out
    assert "A" in out and "B" in out


def test_done_and_cancelled_footer_format():
    from cmdai.tui.widgets.cards import AssistantTurnCard

    card = AssistantTurnCard("Deepseek v4.1 Flash")
    card.elapsed = 12.34
    t_done = card._build_turn_footer_text(
        "Done", "bold #58a6ff", "bold #e6edf3", tok_s=45.2, tokens_in=1200, tokens_out=850
    ).plain
    assert t_done == "⌬  Done  ·  12.3s  ·  in 1200  ·  out 850  ·  45.2 t/s"

    t_cancel = card._build_turn_footer_text(
        "Cancelled", "bold #8b949e", "#8b949e", tok_s=10.0, tokens_in=300, tokens_out=50
    ).plain
    assert t_cancel == "⌬  Cancelled  ·  12.3s  ·  in 300  ·  out 50  ·  10.0 t/s"
    assert "(Esc)" not in t_cancel


def test_large_single_line_paste_chip_has_no_kb():
    from cmdai.tui.widgets.input_box import AutoExpandingInput

    box = AutoExpandingInput()
    inserted = []
    box.insert = lambda s: inserted.append(s)
    box._update_auto_height = lambda: None
    big_line = "x" * 700
    handled = box._handle_pasted_payload(big_line)
    assert handled is True
    assert inserted == ["[pasted 1 line]"]
    assert "KB" not in inserted[0]


def test_mode_permission_presets(tmp_path):
    import copy
    from cmdai.core.settings import DEFAULT_CONFIG, SettingsManager

    cfg_path = tmp_path / "config.json"
    mgr = SettingsManager()
    mgr.config = copy.deepcopy(DEFAULT_CONFIG)
    mgr.config_path = str(cfg_path)
    mgr.save_config = lambda deleted_api_key="": True

    assert mgr.get_mode_permission_preset("auto") == "partial"
    assert mgr.get_mode_permission_preset("code") == "partial"
    assert mgr.get_mode_permission_preset("plan") == "read only"

    mgr.set_mode_permission_preset("auto", "bypass")
    assert mgr.get_mode_permission_preset("auto") == "bypass"
    assert mgr.config["permissions_by_mode"]["auto"]["write"] == "allow"

    mgr.set_mode_permission_preset("code", "custom")
    assert mgr.get_mode_permission_preset("code") == "custom"


def test_worker_proc_call_with_retry_recovers_from_transient_error(monkeypatch):
    import time as _time
    from cmdai.agent.subagents.worker_proc import _call_with_retry

    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    attempts = [0]

    def _flaky():
        attempts[0] += 1
        if attempts[0] == 1:
            raise TimeoutError("Read timed out")
        if attempts[0] == 2:
            return "", ""  # truncated empty stream
        return "Recovered output", ""

    txt, think = _call_with_retry(_flaky, lambda: False, max_attempts=5)
    assert attempts[0] == 3
    assert txt == "Recovered output"
    assert think == ""


def test_auto_expanding_input_coalesces_split_paste_chunks():
    from cmdai.tui.widgets.input_box import AutoExpandingInput

    box = AutoExpandingInput()
    inserted = []
    box.insert = lambda s: inserted.append(s)
    box._update_auto_height = lambda: None

    # Simulate unmounted widget where set_timer raises -> immediate or manual flush
    timers = []
    box.set_timer = lambda _delay, fn: timers.append(fn) or None

    box.enqueue_paste("line 1\nline 2\n")
    box.enqueue_paste("line 3\nline 4\n")
    box.enqueue_paste("line 5")
    assert len(timers) == 3
    timers[-1]()
    assert inserted == ["[pasted 5 lines]"]


def test_team_header_uses_middle_dots_and_gray_background_no_done_ratio():
    from cmdai.agent.render import render_tool_header

    t_done = render_tool_header(
        "subagent",
        "",
        is_expanded=False,
        is_running=False,
        display_name="Team: Kontrola",
        elapsed_str="152.1s",
        is_background=True,
    )
    assert "Team: Kontrola  ·   background   ·  152.1s" in t_done.plain
    assert "1/1 done" not in t_done.plain
    assert any("on #8b949e" in str(sp.style) for sp in t_done.spans)

    t_run = render_tool_header(
        "subagent",
        "2 active",
        is_expanded=False,
        is_running=True,
        display_name="Team: Kontrola",
        elapsed_str="42.0s",
        is_background=True,
    )
    assert "Team: Kontrola  ·   background   ·  42.0s  ·  2 active" in t_run.plain
    assert any("on #f59e0b" in str(sp.style) for sp in t_run.spans)


def test_truncated_paste_recovers_full_clipboard():
    from cmdai.tui.widgets.input_box import AutoExpandingInput

    box = AutoExpandingInput()
    inserted = []
    box.insert = lambda s: inserted.append(s)
    box._update_auto_height = lambda: None

    full_clip = ("line\n" * 200).strip()
    box._read_os_clipboard = lambda: ([], full_clip)
    box._paste_coalesce_buf = [full_clip[:60]]
    box._flush_paste_chunks()
    assert inserted == ["[pasted 200 lines]"]


@pytest.mark.asyncio
async def test_team_workspace_sidebar_uses_general_and_statusbar():
    from textual.app import App, ComposeResult
    from textual.widgets import Static
    from cmdai.agent.subagents.team_board import TeamBoard
    from cmdai.tui.modals.team_workspace import TeamWorkspaceModal

    board = TeamBoard("Scena", ["Integrator"])

    class _TestApp(App):
        def compose(self) -> ComposeResult:
            yield from ()

    app = _TestApp()
    async with app.run_test() as pilot:
        modal = TeamWorkspaceModal(team_name="Scena", board=board)
        app.push_screen(modal)
        await pilot.pause()
        labels = [it["label"] for it in modal._nav_items]
        assert any("General" in lbl for lbl in labels)
        assert not any("# general" in lbl for lbl in labels)
        bar = str(modal.query_one("#team-ws-statusbar", Static).render())
        assert "Ctrl+S" in bar and "Ctrl+T" in bar











