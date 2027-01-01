"""Tool tags with ">" or a fullwidth bar, the `&bg` count, and long subagent windows."""

import pytest

from cmdai.agent.render import StreamingMarkupFilter, strip_internal_markup
from cmdai.agent.runner import _parse_only
from cmdai.agent.tasks import BackgroundTaskManager


@pytest.mark.parametrize("tag, cmd", [
    ('<tool:command cmd="ls testy 2>&1 | head -20" />', "ls testy 2>&1 | head -20"),
    ('<tool:command cmd="awk \'NR>=110 && NR<=200\' lib/css.kin" />', "awk 'NR>=110 && NR<=200' lib/css.kin"),
    ('<tool:command cmd="echo "hi" > a.txt" />', 'echo "hi" > a.txt'),
    ('<tool:command cmd="grep \'</a>\' x 2>&1" />', "grep '</a>' x 2>&1"),
    ('<tool:command cmd="echo \'<br/>\' > f" />', "echo '<br/>' > f"),
    ('<｜tool:command cmd="ls 2>&1 | head" />', "ls 2>&1 | head"),
])
def test_whole_command_is_run_and_nothing_leaks(tag, cmd):
    assert _parse_only(tag) == [("tool", ("command", {"cmd": cmd}))]
    assert strip_internal_markup(tag) == ""
    for size in (1, 3, 7):
        stream = StreamingMarkupFilter()
        shown = "".join(stream.feed(tag[i:i + size]) for i in range(0, len(tag), size))
        assert shown + stream.flush() == ""


def test_background_count_skips_done_subagents_and_counts_a_team_once():
    mgr = BackgroundTaskManager()
    for sid in ("a", "done", "t1", "t2", "foreground"):
        mgr.register_subagent(sid, "R", "task", background=sid != "foreground", session_id="s")
    mgr.mark_subagent_done("done")
    mgr.subagents["t1"]["team"] = mgr.subagents["t2"]["team"] = "core"
    assert mgr.active_background("s") == ["a", "team:core"]
    assert mgr.active_background("other") == []


@pytest.mark.asyncio
async def test_second_background_command_takes_its_own_row():
    from textual.app import App, ComposeResult

    from cmdai.tui.widgets.cards import AssistantTurnCard

    class _App(App):
        def compose(self) -> ComposeResult:
            yield AssistantTurnCard("m", id="card")

    app = _App()
    async with app.run_test() as pilot:
        card = app.query_one("#card", AssistantTurnCard)
        first = card.add_tool("command", "one", allow_concurrent=True)
        second = card.add_tool("command", "two", allow_concurrent=True)
        card.finish_tool({"background": True, "task_id": "x1"})
        card.finish_tool({"background": True, "task_id": "x2"})
        await pilot.pause()
        assert {first.bg_task_id, second.bg_task_id} == {"x1", "x2"}


@pytest.mark.asyncio
async def test_long_subagent_run_opens_on_its_newest_steps():
    from textual.app import App

    from cmdai.agent.subagents.stream import SubagentStream
    from cmdai.tui.modals.subagent_chat import REPLAY_TAIL_STEPS, SubagentChatModal
    from cmdai.tui.widgets.cards import ToolBlock

    stream = SubagentStream("a")
    total = REPLAY_TAIL_STEPS + 5
    for i in range(total):
        stream.append("tool_start", tool="read", target=f"f{i}", tool_call_id=str(i))
        stream.append("tool_result", tool="read", tool_call_id=str(i), ok=True, result={"content": "x"})

    app = App()
    async with app.run_test() as pilot:
        modal = SubagentChatModal("R", "goal", "", agents=[{"role": "R", "status": "completed", "stream": stream}])
        await app.push_screen(modal)
        await pilot.pause(0.2)
        assert len(modal.query(ToolBlock)) == REPLAY_TAIL_STEPS
        modal.show_earlier_steps()
        await pilot.pause(0.2)
        assert len(modal.query(ToolBlock)) == total
