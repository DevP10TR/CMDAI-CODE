import asyncio
import sys
import time
from types import SimpleNamespace

from textual.app import App, ComposeResult

from cmdai.agent.runner import AgentRunner
from cmdai.agent.tasks import BackgroundTaskManager
from cmdai.agent.tools import AgentContext, tool_command
from cmdai.tui.modals.ask import AskModal
from cmdai.tui.widgets.cards import AssistantTurnCard


def test_finish_tool_background_keeps_single_running_block():
    class _HostApp(App):
        def compose(self) -> ComposeResult:
            return []

    async def _run():
        app = _HostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            card = AssistantTurnCard(model_name="Test")
            await app.mount(card)
            await pilot.pause()

            blk = card.add_tool("command", "python -c \"import time; time.sleep(5)\"")
            await pilot.pause()
            assert len(card.tool_blocks) == 1
            assert blk.tool_running is True

            card.finish_tool(
                {"success": True, "background": True, "task_id": "task_1", "cmd": "python"},
                tool_name="command",
                target="python",
            )
            await pilot.pause()

            assert len(card.tool_blocks) == 1
            assert blk.is_backgrounded is True
            assert blk.tool_running is True
            assert blk.bg_task_id == "task_1"

    asyncio.run(_run())


def test_tool_command_detach_adopts_and_list_tasks_includes_returncode(tmp_path):
    mgr = BackgroundTaskManager.get_instance()
    ctx = AgentContext(workdir=str(tmp_path))
    ctx.mode = "auto"
    cmd = f'"{sys.executable}" -c "import time; time.sleep(0.6)"'

    res = tool_command(
        ctx,
        cmd,
        timeout=10,
        detach_check=lambda: True,
    )
    assert res["success"] is True
    assert res["background"] is True
    tid = res["task_id"]

    try:
        tasks = mgr.list_tasks()
        entry = next((t for t in tasks if t["task_id"] == tid), None)
        assert entry is not None
        assert "returncode" in entry
        assert entry["running"] is True
    finally:
        mgr.kill_task(tid)


def test_code_mode_asks_for_command_and_all_aliases(tmp_path):
    ctx = AgentContext(workdir=str(tmp_path))
    ctx.mode = "code"
    ctx.permissions = {
        "read": "allow",
        "write": "ask",
        "edit": "ask",
        "command": {"git status*": "allow", "*": "ask"},
    }
    runner = AgentRunner(ctx=ctx)

    for alias in ("command", "shell", "bash", "terminal", "sh", "cmd", "run_command"):
        assert runner.check_tool_permission(alias, {"cmd": "pytest"}, "code") == "ask"
    assert runner.check_tool_permission("command", {"cmd": "git status"}, "code") == "allow"


def test_ask_modal_escapes_square_brackets_and_blocks_until_choice():
    class _HostApp(App):
        def compose(self) -> ComposeResult:
            return []

    async def _run():
        app = _HostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            chosen = []
            modal = AskModal(
                "Allow agent to execute 'command' on 'echo [/foo] [1, 2]' (command: echo [/foo] [1, 2])?",
                options=["Yes, proceed", "No, skip"],
            )
            app.push_screen(modal, lambda v: chosen.append(v))
            await pilot.pause()

            assert modal in app.screen_stack
            assert chosen == []

            await pilot.press("1")
            await pilot.pause()
            assert chosen == ["Yes, proceed"]

    asyncio.run(_run())
