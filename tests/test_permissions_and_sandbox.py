"""Tests for out-of-workspace permission enforcement and OS sandbox helpers."""

from __future__ import annotations

import os
from types import SimpleNamespace

from cmdai.agent.runner import AgentRunner
from cmdai.core.sandbox import (
    build_sandboxed_command,
    is_command_out_of_workspace,
    is_out_of_workspace_tool,
)


def _make_runner(workdir: str, permissions=None):
    ctx = SimpleNamespace(workdir=workdir, mode="auto", permissions=permissions)
    return AgentRunner(ctx=ctx)


def test_out_of_workspace_file_detection(tmp_path):
    ws = str(tmp_path / "project")
    os.makedirs(ws, exist_ok=True)

    inside, _ = is_out_of_workspace_tool("write", {"path": "src/app.py"}, ws)
    assert inside is False

    outside_rel, reason = is_out_of_workspace_tool("write", {"path": "../secret.txt"}, ws)
    assert outside_rel is True
    assert "outside workspace" in reason

    outside_abs, _ = is_out_of_workspace_tool("read", {"path": str(tmp_path / "other.txt")}, ws)
    assert outside_abs is True


def test_out_of_workspace_command_detection(tmp_path):
    ws = str(tmp_path / "project")
    os.makedirs(ws, exist_ok=True)

    assert is_command_out_of_workspace("pytest tests/", ws)[0] is False
    assert is_command_out_of_workspace("cat ../secret.env", ws)[0] is True
    assert is_command_out_of_workspace("ls ~/.ssh", ws)[0] is True


def test_auto_mode_never_asks_inside_or_outside_workspace(tmp_path):
    ws = str(tmp_path / "project")
    os.makedirs(ws, exist_ok=True)
    runner = _make_runner(ws, permissions={"write": {"*": "ask"}, "command": {"*": "ask"}})

    # Inside workspace in auto mode -> allowed silently
    assert runner.check_tool_permission("write", {"path": "main.py"}, "auto") == "allow"
    assert runner.check_tool_permission("command", {"cmd": "pytest"}, "auto") == "allow"

    # Leaving workspace in auto mode -> still never asks
    assert runner.check_tool_permission("write", {"path": "../outside.py"}, "auto") == "allow"
    assert runner.check_tool_permission("command", {"cmd": "cat ../outside.py"}, "auto") == "allow"
    # A tool without any rule does not ask either
    assert runner.check_tool_permission("read", {"path": "../outside.py"}, "auto") == "allow"

    # Other modes keep asking outside the workspace
    assert runner.check_tool_permission("write", {"path": "../outside.py"}, "code") == "ask"
    assert runner.check_tool_permission("read", {"path": "../outside.py"}, "code") == "ask"


def test_ask_tool_does_not_prompt_in_auto_mode(tmp_path):
    from cmdai.agent.tools import AgentContext

    asked = []

    def handler(question, options, details=None):
        asked.append(question)
        return "Yes"

    ctx = AgentContext(workdir=str(tmp_path))
    runner = AgentRunner(ctx=ctx, ask_handler=handler)

    ctx.mode = "auto"
    res = runner.execute_tool("ask", {"question": "A or B?", "options": "A|B"})
    assert res["success"] is True
    assert "AUTO MODE" in res["answer"]
    assert asked == []

    ctx.mode = "code"
    ctx.permissions = {"ask": "allow"}
    assert runner.execute_tool("ask", {"question": "A or B?", "options": "A|B"})["answer"] == "Yes"
    assert asked == ["A or B?"]


def test_auto_mode_respects_explicit_allow_and_deny_outside(tmp_path):
    ws = str(tmp_path / "project")
    os.makedirs(ws, exist_ok=True)
    perms = {
        "write": {"*secret*": "deny", "../shared/*": "allow", "*": "ask"},
        "command": {"rm -rf*": "deny", "*": "ask"},
    }
    runner = _make_runner(ws, permissions=perms)

    assert runner.check_tool_permission("write", {"path": "../shared/ok.txt"}, "auto") == "allow"
    assert runner.check_tool_permission("write", {"path": "../other/x.txt"}, "auto") == "allow"
    assert runner.check_tool_permission("write", {"path": "my_secret.env"}, "auto") == "deny"
    assert runner.check_tool_permission("command", {"cmd": "rm -rf /"}, "auto") == "deny"


def test_sandbox_off_returns_none(tmp_path):
    argv, backend = build_sandboxed_command("echo hi", str(tmp_path), sandbox_mode="off")
    assert argv is None
    assert backend == "off"


def test_bypass_on_allows_all_tools_and_mcp_without_asking(tmp_path):
    from unittest.mock import patch
    from cmdai.core.settings import SettingsManager

    ws = str(tmp_path / "project")
    os.makedirs(ws, exist_ok=True)
    mgr = SettingsManager(ws)
    mgr.set_mode_permission_preset("code", "bypass")
    assert mgr.is_mode_bypass("code") is True
    assert mgr.is_mode_bypass("auto") is False

    runner = _make_runner(ws)
    with patch("cmdai.core.settings.SettingsManager", return_value=mgr), \
         patch("cmdai.core.settings.get_settings", return_value=mgr):
        # Bypass ON in code mode: never asks, even for commands or outside workspace
        assert runner.check_tool_permission("command", {"cmd": "echo hi"}, "code") == "allow"
        assert runner.check_tool_permission("write", {"path": "../outside.py"}, "code") == "allow"
        assert runner.check_tool_permission("shots", {"url": "https://example.com"}, "code") == "allow"

        # MCP write/destructive gate also allows without prompting when bypass is ON
        runner.ctx.mode = "code"
        assert runner._mcp_gate("srv", "del", "destructive") == (True, "")
        assert runner._mcp_gate("srv", "put", "write") == (True, "")

        # Bypass OFF in code mode: keeps default prompt on shell commands
        mgr.set_mode_permission_preset("code", "bypass off")
        assert mgr.is_mode_bypass("code") is False
        assert runner.check_tool_permission("command", {"cmd": "echo hi"}, "code") == "ask"

        # Plan mode: read only (default), ask all, and bypass (never custom)
        assert mgr.get_mode_permission_preset("plan") == "read only"
        assert runner.check_tool_permission("read", {"path": "main.py"}, "plan") == "allow"
        assert runner.check_tool_permission("write", {"path": "main.py"}, "plan") == "deny"

        mgr.set_mode_permission_preset("plan", "ask all")
        assert mgr.get_mode_permission_preset("plan") == "ask all"
        assert runner.check_tool_permission("read", {"path": "main.py"}, "plan") == "ask"
        assert runner.check_tool_permission("write", {"path": "main.py"}, "plan") == "deny"

        mgr.set_mode_permission_preset("plan", "bypass")
        assert mgr.get_mode_permission_preset("plan") == "bypass"
        assert runner.check_tool_permission("read", {"path": "../outside.py"}, "plan") == "allow"
        assert runner.check_tool_permission("write", {"path": "main.py"}, "plan") == "deny"

        mgr.set_mode_permission_preset("plan", "custom")
        assert mgr.get_mode_permission_preset("plan") == "read only"


def test_auto_bypass_works_when_workdir_has_no_config(tmp_path):
    from unittest.mock import patch
    from cmdai.core.settings import SettingsManager

    app_dir = str(tmp_path / "app_home")
    project_dir = str(tmp_path / "other_project")
    os.makedirs(app_dir, exist_ok=True)
    os.makedirs(project_dir, exist_ok=True)

    app_mgr = SettingsManager(app_dir)
    app_mgr.set_mode_permission_preset("auto", "bypass")

    # Runner points at project_dir (which has NO config.json) and ctx.permissions is None
    runner = _make_runner(project_dir, permissions=None)
    with patch("cmdai.core.settings.get_settings", return_value=app_mgr):
        assert runner.check_tool_permission("command", {"cmd": "dir C:\\outside"}, "auto") == "allow"
        assert runner.check_tool_permission("write", {"path": "../outside.py"}, "auto") == "allow"
