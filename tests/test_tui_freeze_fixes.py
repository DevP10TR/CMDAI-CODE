import asyncio
import json
import os
import sys
import threading
import time
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from textual.app import App

from cmdai.agent.subagents.worker_proc import FileBackedSubagentStream, _atomic_write_json
from cmdai.tui.app import CMDAICodeTUI
from cmdai.tui.ui_bus import TeamStateStore, UIUpdateBus
from cmdai.tui.widgets.cards import ToolBlock
from cmdai.tui.widgets.helpers import SPINNER_INTERVAL
from cmdai.tui.widgets.streaming_markdown import (
    StreamingMarkdownView,
    close_open_fence,
    split_markdown_blocks,
)


def test_spinner_interval_and_solid_blue_meta_color():
    assert SPINNER_INTERVAL == 0.25
    assert CMDAICodeTUI.META_SPIN_COLORS == ["#58a6ff"]


def test_ui_update_bus_coalescing_and_backpressure():
    bus = UIUpdateBus()
    calls = []
    scrolls = []

    for i in range(10):
        bus.post(
            lambda v=i: calls.append(v),
            coalesce_key="text:s1",
            scroll_fn=lambda v=i: scrolls.append(v),
        )
    bus.post(lambda: calls.append("ordered"))

    executed = bus.drain()
    assert executed == 3  # 1 ordered + 1 coalesced + 1 scroll
    assert calls == [9, "ordered"]
    assert scrolls == [9]

    # Backpressure: a slow frame triggers 1-tick backoff
    def _slow():
        time.sleep(0.04)

    bus.post(_slow)
    bus.drain()
    assert bus.is_under_pressure() is True
    bus.post(lambda: calls.append("deferred"))
    assert bus.drain() == 0
    assert calls == [9, "ordered"]
    assert bus.drain() == 1
    assert calls == [9, "ordered", "deferred"]


def test_team_state_store_snapshot():
    store = TeamStateStore()
    rev1 = store.publish_job("/tmp/job1", {"teams": {"alpha": {"members": []}}})
    snap = store.snapshot()
    assert snap.rev == rev1
    assert "/tmp/job1" in snap.jobs


def test_streaming_markdown_block_splitting_and_fence_closing():
    md = "Paragraph one.\n\n```python\nprint('a')\n\nprint('b')\n```\n\nTail paragraph"
    blocks, tail = split_markdown_blocks(md)
    assert blocks == [
        "Paragraph one.",
        "```python\nprint('a')\n\nprint('b')\n```",
    ]
    assert tail == "Tail paragraph"

    open_tail = "```python\nx = 1"
    assert close_open_fence(open_tail) == "```python\nx = 1\n```"

    class _MarkdownApp(App):
        def compose(self):
            yield StreamingMarkdownView()

    async def _run() -> None:
        app = _MarkdownApp()
        async with app.run_test():
            view = app.query_one(StreamingMarkdownView)
            view.update_markdown("First.\n\n```py\nx = 1")
            assert view._frozen_blocks == ["First."]
            assert "```" in view._last_tail

    asyncio.run(_run())


def test_file_backed_stream_events_bisect_and_atomic_write_retry(tmp_path):
    jsonl = tmp_path / "agent1.jsonl"
    jsonl.write_text(
        "\n".join(
            [
                json.dumps({"seq": 1, "agent_id": "a1", "kind": "text_delta", "data": {"text": "hi"}}),
                json.dumps({"seq": 2, "agent_id": "a1", "kind": "text_delta", "data": {"text": "!"}}),
                json.dumps({"seq": 3, "agent_id": "a1", "kind": "thinking_end", "data": {}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    st = FileBackedSubagentStream(str(jsonl), agent_id="a1")
    assert st.poll_file() == 3
    assert len(st.events) == 3
    after_1 = st.since(1, poll=False)
    assert [e.seq for e in after_1] == [2, 3]

    target = str(tmp_path / "status.json")
    attempts = {"n": 0}
    orig_replace = os.replace

    def _flaky_replace(src, dst):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise PermissionError("locked")
        return orig_replace(src, dst)

    with patch("os.replace", side_effect=_flaky_replace):
        _atomic_write_json(target, {"ok": True})
    assert attempts["n"] == 3
    assert json.loads((tmp_path / "status.json").read_text(encoding="utf-8")) == {"ok": True}


def test_subagent_chat_coalesces_text_deltas():
    from cmdai.agent.subagents.stream import SubagentStream
    from cmdai.tui.modals.subagent_chat import SubagentChatModal

    modal = SubagentChatModal.__new__(SubagentChatModal)
    modal._stream_seq = 0
    modal._stream_has_reasoning = False
    modal._stream_text_buf = ""
    modal._stream_prose = ""
    modal._think_open = False
    modal._think_last_ts = 0.0
    modal._stream_tools = {}
    modal._stream_poll_inflight = False

    rendered = []
    modal._think_seal = lambda card: None
    modal._set_stream_text = lambda card, prose: rendered.append(prose)

    stream = SubagentStream("a1")
    stream.append("text_delta", text="Hello ")
    stream.append("text_delta", text="world")
    stream.append("text_delta", text="!")

    modal._apply_stream_events(MagicMock(), stream)
    assert rendered == ["Hello world!"]


def test_tool_block_finish_defers_syntax_when_collapsed(tmp_path):
    f = tmp_path / "big.py"
    f.write_text("x = 1\ny = 2\n", encoding="utf-8")

    blk = ToolBlock("write", str(f))
    blk.auto_expanded = False
    blk._user_toggled = False
    blk.details_widget = MagicMock()
    blk.header_widget = MagicMock()
    blk.update_header = MagicMock()
    blk.set_expanded = MagicMock()
    blk.refresh = MagicMock()

    with patch("rich.syntax.Syntax") as mock_syntax:
        blk.finish({"success": True, "path": str(f), "content": "x = 1\ny = 2\n"})
        mock_syntax.assert_not_called()
    assert blk._lazy_code_payload == (str(f), "x = 1\ny = 2\n")


def test_on_todo_updated_marshals_off_thread():
    from cmdai.tui.app_parts.ui_mixin import UIMixin

    class DummyApp(UIMixin):
        def __init__(self):
            self._ui_thread_id = threading.get_ident()
            self.called_from_thread = []

        def call_from_thread(self, fn, *args):
            self.called_from_thread.append((fn, args))

    app = DummyApp()
    err = []

    def _worker():
        try:
            app._on_todo_updated(["step 1"])
        except Exception as exc:
            err.append(exc)

    t = threading.Thread(target=_worker)
    t.start()
    t.join()
    assert not err
    assert len(app.called_from_thread) == 1
    assert app.called_from_thread[0][1] == (["step 1"],)


def test_team_board_general_broadcast_wakes_idle_and_marks_unread():
    from cmdai.agent.subagents.team_board import TeamBoard

    board = TeamBoard(session_id="s_test", team_name="alpha")
    board.register_member("Alice")
    board.register_member("Bob")
    board.mark_idle("Bob")

    woken_res = {}

    def _wait_bob():
        woken_res["woken"] = board.wait_for_wakeup_or_team_done("Bob", poll_interval=0.05)

    t = threading.Thread(target=_wait_bob, daemon=True)
    t.start()
    time.sleep(0.08)

    board.send_message("Alice", "all", "Heads up team!")
    t.join(timeout=2.0)
    assert woken_res.get("woken") is True
    assert any("#general" in s for s in board.unread_summary("Bob"))


def test_format_subagent_activity_has_no_ellipsis():
    from cmdai.tui.widgets.cards import _format_subagent_activity

    for raw in ("", "thinking...", "thinking…", "read_file", "edit", "write", "bash"):
        label = _format_subagent_activity(raw)
        assert "…" not in label
        assert "..." not in label
    assert _format_subagent_activity("thinking...") == "Thinking"
    assert _format_subagent_activity("read_file") == "Reading"


def test_double_esc_arms_yellow_then_cancels_and_unlocks():
    from cmdai.tui.app_parts.ui_mixin import UIMixin

    class DummyCancelApp(UIMixin):
        def __init__(self):
            self.screen_stack = [object()]
            self.current_session_id = "s1"
            self._active_generation_sessions = {"s1"}
            self._active_generation_data = {"s1": {"abort_requested": False}}
            self._current_assistant_card = None
            self.abort_requested = False
            self._esc_cancel_armed_until = 0.0
            self.meta_updates = 0
            self.notifications = []

        @property
        def is_generating(self):
            return "s1" in self._active_generation_sessions

        @is_generating.setter
        def is_generating(self, val):
            if val:
                self._active_generation_sessions.add("s1")
            else:
                self._active_generation_sessions.discard("s1")

        def _update_meta_bars(self):
            self.meta_updates += 1

        def _hide_hints(self):
            pass

        def set_timer(self, delay, fn):
            pass

        def notify(self, msg, **kwargs):
            self.notifications.append(msg)

    app = DummyCancelApp()
    # 1st Esc: arms cancel, does NOT cancel yet
    app.action_handle_escape()
    assert app.is_generating is True
    assert app._esc_cancel_armed_until > time.monotonic()

    # 2nd Esc: executes full cancel and unlocks is_generating
    app.action_handle_escape()
    assert app.is_generating is False
    assert app.abort_requested is True
    assert app._esc_cancel_armed_until == 0.0


def test_set_subagent_progress_preserves_history_on_lightweight_tick():
    from cmdai.agent.subagents.models import SubagentProgress

    blk = ToolBlock("subagent", "starting")
    blk.subagent_role = "Researcher"
    blk.header_widget = MagicMock()
    blk.subagent_history = [{"role": "user", "content": "[tool:read] a.py"}]
    blk.subagent_tool_count = 1

    prog = SubagentProgress(
        role="Researcher",
        status="running",
        current_tool="Thinking",
        tool_arg="",
        history=None,
        events=None,
    )
    blk.set_subagent_progress(prog)
    assert len(blk.subagent_history) == 1
    assert blk.subagent_tool_count == 1
    assert blk.subagent_live_tool == "Thinking"


def test_worker_mixin_uses_subprocess_from_two_subagents():
    wm_path = os.path.join(
        os.path.dirname(__file__), "..", "src", "cmdai", "tui", "app_parts", "worker_mixin.py"
    )
    src = open(wm_path, "r", encoding="utf-8").read()
    assert "len(batch) >= 2" in src


def test_bottom_token_bar_counts_from_last_summary_and_ignores_reopened_dom_history():
    from cmdai.tui.app_parts.ui_mixin import UIMixin

    # 1. _slice_messages_from_last_summary keeps only from last summary onward
    msgs = [
        {"role": "user", "content": "old message " * 500},
        {"role": "assistant", "content": "old reply " * 500},
        {"role": "user", "content": "[Context Summary]\nActive state", "is_summary": True},
        {"role": "user", "content": "new question"},
    ]
    sliced = UIMixin._slice_messages_from_last_summary(msgs)
    assert len(sliced) == 2
    assert sliced[0]["is_summary"] is True

    # 2. _update_bottom_token_bar when idle does not sum pre-summarizing DOM cards
    class DummyBar:
        def __init__(self):
            self.styles = MagicMock(display="block")
            self.tokens = None

        def set_workdir(self, wd):
            pass

        def set_tokens(self, tokens, **kwargs):
            self.tokens = tokens

    class DummyTokenApp(UIMixin):
        def __init__(self):
            self.settings = None
            self.system_prompt = ""
            self.pinned_files = {}
            self.is_generating = False
            self._current_assistant_card = MagicMock()
            self._current_assistant_card.tool_blocks = [MagicMock(_token_chars=40_000_000)]
            self.messages = [{"role": "user", "content": "hello world" * 100}]
            self.workdir = "E:/CMDAI CODE"
            self.current_provider = "deepseek"
            self.current_model_id = "deepseek-chat"
            self._bar = DummyBar()

        def query_one(self, sel, cls=None):
            return self._bar

    app = DummyTokenApp()
    app._update_bottom_token_bar(force=True)
    # Must reflect ~1,100 chars (~275 tokens), NOT 10M tokens from historical DOM card
    assert app._bar.tokens is not None
    assert app._bar.tokens < 1000


def test_bottom_token_bar_never_subtracts_at_turn_end_and_resets_after_compaction():
    from cmdai.tui.app_parts.ui_mixin import UIMixin

    class DummyBar:
        def __init__(self):
            self.styles = MagicMock(display="block")
            self.tokens = 0

        def set_workdir(self, wd):
            pass

        def set_tokens(self, tokens, **kwargs):
            self.tokens = tokens

    class DummyTokenApp(UIMixin):
        def __init__(self):
            self.settings = None
            self.system_prompt = ""
            self.pinned_files = {}
            self.current_session_id = "s_mono"
            self.is_generating = True
            self._context_compaction_epoch = 0
            self._current_assistant_card = MagicMock()
            self._current_assistant_card._compaction_epoch = 0
            self._current_assistant_card.raw_text = "x" * 4000
            self._current_assistant_card.live_tool_widget = None
            self._current_assistant_card.generating_tool_name = ""
            self._current_assistant_card.tool_blocks = [
                MagicMock(_token_chars=8000, _compaction_epoch=0)
            ]
            self._current_assistant_card.thinking_block = MagicMock(
                thinking_text="t" * 20000, _compaction_epoch=0
            )
            self._current_assistant_card._worker_messages = [
                {"role": "user", "content": "hi" * 200}
            ]
            self.messages = [{"role": "user", "content": "hi" * 200}]
            self.workdir = "E:/CMDAI CODE"
            self.current_provider = "deepseek"
            self.current_model_id = "deepseek-chat"
            self._bar = DummyBar()

        def query_one(self, sel, cls=None):
            return self._bar

    app = DummyTokenApp()
    app._update_bottom_token_bar(force=True)
    mid_turn_tokens = app._bar.tokens
    # Thinking (20k chars) must NOT inflate mid-turn tokens
    assert mid_turn_tokens < 4000

    # End of turn: is_generating flips False before self.messages catches up
    app.is_generating = False
    app._update_bottom_token_bar(force=True)
    assert app._bar.tokens >= mid_turn_tokens

    # After summarizing compaction, meter resets cleanly to smaller compacted size
    app.messages = [{"role": "user", "content": "[Context Summary]\nsmall", "is_summary": True}]
    app._reset_context_meter_after_compaction()
    assert app._bar.tokens < 50


def test_team_workspace_shows_general_and_dm_messages_from_team_store(tmp_path):
    from cmdai.agent.subagents.team_board import TeamBoard
    from cmdai.tui.modals.team_workspace import TeamWorkspaceModal, serialize_team_state

    board = TeamBoard(session_id="s_msg", team_name="Gameplay")
    board.register_member("Alice")
    board.register_member("Bob")
    board.send_message("Alice", "all", "Batch 1 ready in #general")
    board.send_message("Alice", "Bob", "Check physics step order")

    payload = serialize_team_state("Gameplay", board, [])
    store = TeamStateStore()
    store.publish_job(str(tmp_path), {"teams": {"Gameplay": payload}})

    blk = MagicMock()
    blk.job_dir = str(tmp_path)
    blk.subagent_role = "Alice"
    blk.tool_running = True
    blk.subagent_live_tool = "Thinking"

    modal = TeamWorkspaceModal(
        team_name="Gameplay",
        session_id="s_msg",
        member_blocks=[blk],
    )
    modal._board = None
    modal._teams_blocks = {"Gameplay": [blk]}
    # Attach app with _team_state_store via property/attribute mock
    dummy_app = MagicMock()
    dummy_app._team_state_store = store
    with patch.object(TeamWorkspaceModal, "app", new=dummy_app):
        state = modal._load_state()

    assert any(m["content"] == "Batch 1 ready in #general" for m in state["general_messages"])
    dm_key = "alice|bob"
    assert dm_key in state["dm_threads"]
    assert state["dm_threads"][dm_key][0]["content"] == "Check physics step order"


def test_subagent_chat_hides_loading_overlay_immediately_after_render():
    from cmdai.tui.modals.subagent_chat import SubagentChatModal

    modal = SubagentChatModal.__new__(SubagentChatModal)
    hidden = []
    modal._render_agent = lambda: None
    modal._hide_loading_overlay = lambda: hidden.append(True)

    modal._render_agent_and_hide_loading()
    assert hidden == [True]


def test_subagent_chat_current_hydrates_and_caches_file_backed_stream(tmp_path):
    from cmdai.agent.subagents.worker_proc import FileBackedSubagentStream
    from cmdai.tui.modals.subagent_chat import SubagentChatModal

    jsonl = tmp_path / "s_live.jsonl"
    jsonl.write_text(
        json.dumps({"seq": 1, "agent_id": "s_live", "kind": "text_delta", "data": {"text": "Working on vehicle"}}) + "\n",
        encoding="utf-8",
    )

    live_blk = MagicMock()
    live_blk.subagent_id = "s_live"
    live_blk.subagent_role = "Vehicle Developer"
    live_blk.subagent_goal = "Write vehicle system"
    live_blk.subagent_system = ""
    live_blk.subagent_history = []
    live_blk.subagent_findings = []
    live_blk.subagent_notes = []
    live_blk.subagent_events = []
    live_blk.thinking = ""
    live_blk.subagent_elapsed = 10.0
    live_blk.subagent_thinking_elapsed = 0.0
    live_blk.subagent_stream = None
    live_blk.stream_jsonl_path = str(jsonl)
    live_blk.subagent_tokens = 0
    live_blk.has_error = False
    live_blk.subagent_status = "running"
    live_blk.result_data = {}
    live_blk.subagent_started = None

    modal = SubagentChatModal.__new__(SubagentChatModal)
    modal.live_agent = live_blk
    modal.agent_index = 1
    modal._live_index = 0
    modal.agents = [{}]

    cur = modal._current()
    assert isinstance(cur["stream"], FileBackedSubagentStream)
    assert live_blk.subagent_stream is cur["stream"]
    assert len(cur["stream"].since(0)) == 1


def test_tool_search_skips_dist_minified_and_caps_long_lines(tmp_path):
    from cmdai.agent.tools import AgentContext, tool_search

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "bundle.js").write_text("applyImpulse(1)\n", encoding="utf-8")
    (tmp_path / "vendor.min.js").write_text("applyImpulse(2)\n", encoding="utf-8")
    (tmp_path / "physics.ts").write_text(
        ("x" * 1000) + "applyImpulse(3)" + ("y" * 1000) + "\n",
        encoding="utf-8",
    )

    ctx = AgentContext(workdir=str(tmp_path))
    res = tool_search(ctx, r"applyImpulse\(")
    assert res["success"] is True
    assert len(res["results"]) == 1
    hit = res["results"][0]
    assert hit["file"].endswith("physics.ts")
    assert "applyImpulse(3)" in hit["content"]
    assert len(hit["content"]) <= 310
