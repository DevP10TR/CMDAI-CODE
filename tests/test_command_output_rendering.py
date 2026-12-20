import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cmdai.agent.render import render_command_output
from cmdai.agent.tasks import BackgroundTask, BackgroundTaskManager


def test_render_command_output_ansi_and_carriage_return():
    raw = "\x1b[32mStarting...\x1b[0m\n10%\r50%\r100% Ready\n"
    txt = render_command_output(raw, "", cmd="npm run dev")
    plain = txt.plain
    assert "\x1b[" not in plain
    assert "10%" not in plain
    assert "50%" not in plain
    assert "100% Ready" in plain


def test_render_command_output_head_and_tail_truncation():
    lines = [f"line-{i}" for i in range(1, 81)]
    txt = render_command_output("\n".join(lines), "", cmd="pytest", returncode=1)
    plain = txt.plain
    assert "line-1\n" in plain
    assert "line-15\n" in plain
    assert "line-16\n" not in plain
    assert "... [30 lines omitted] ..." in plain
    assert "line-46\n" in plain
    assert "line-80\n" in plain
    assert "exit code 1" in plain


def test_render_command_output_empty_states():
    assert "(no output · exit 0)" in render_command_output("", "", returncode=0).plain
    assert "exited with code 2 (no output)" in render_command_output("", "", returncode=2).plain
    assert "Command timed out after 120s" in render_command_output("", "", error="Command timed out after 120s").plain
    assert "Command moved to background as task_1." in render_command_output("", "", message="Command moved to background as task_1.").plain
    assert "Running in background (task_3 · waiting for output…)" in render_command_output("", "", running=True, task_id="task_3").plain
    assert "Running… (waiting for output)" in render_command_output("", "", running=True).plain


def test_background_task_read_logs_and_redirected_fallback(tmp_path):
    bg_log = tmp_path / "cmdai_bg_task_1.log"
    bg_log.write_text("", encoding="utf-8")
    redir_log = tmp_path / "dev2.log"
    redir_log.write_text("VITE v5.0 ready in 300ms\nLocal: http://localhost:5173/\n", encoding="utf-8")

    proc = MagicMock()
    proc.poll.return_value = None
    cmd = f"cd /d {tmp_path} && node scripts\\dev.mjs > dev2.log 2>&1"
    task = BackgroundTask("task_1", cmd, proc, str(bg_log), cwd=str(tmp_path))

    out = task.read_logs(max_lines=50)
    assert "[tail: dev2.log]" in out
    assert "VITE v5.0 ready in 300ms" in out
    assert "http://localhost:5173/" in out


def test_background_task_manager_live_output_foreground_and_bg(tmp_path):
    mgr = BackgroundTaskManager()
    fg_log = tmp_path / "fg.log"
    fg_log.write_text("Listening on :8790\n", encoding="utf-8")
    mgr.register_foreground("node server.js", str(fg_log), cwd=str(tmp_path))
    out, src = mgr.read_live_output(cmd="node server.js")
    assert src == "foreground"
    assert "Listening on :8790" in out
    mgr.unregister_foreground(str(fg_log))


def test_tool_block_refresh_live_command_output_populates_details(tmp_path):
    from cmdai.tui.widgets.cards import ToolBlock

    mgr = BackgroundTaskManager.get_instance()
    bg_log = tmp_path / "bg_live.log"
    bg_log.write_text("Server started on port 5173\n", encoding="utf-8")
    proc = MagicMock()
    proc.poll.return_value = None
    mgr.tasks["task_test_live"] = BackgroundTask("task_test_live", "npm run dev", proc, str(bg_log), cwd=str(tmp_path))

    try:
        blk = ToolBlock.__new__(ToolBlock)
        blk.tool_name = "command"
        blk.target = "npm run dev"
        blk.is_expanded = True
        blk.tool_running = True
        blk.is_backgrounded = True
        blk.bg_task_id = "task_test_live"
        captured = []
        blk._safe_update_details = lambda txt: captured.append(txt.plain)

        blk._refresh_live_command_output()
        assert captured
        assert "Server started on port 5173" in captured[-1]
    finally:
        mgr.tasks.pop("task_test_live", None)
