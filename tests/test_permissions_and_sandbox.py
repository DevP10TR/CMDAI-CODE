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


def test_auto_mode_allows_inside_workspace_but_asks_outside(tmp_path):
    ws = str(tmp_path / "project")
    os.makedirs(ws, exist_ok=True)
    runner = _make_runner(ws, permissions={"write": {"*": "ask"}, "command": {"*": "ask"}})

    # Inside workspace in auto mode -> allowed silently
    assert runner.check_tool_permission("write", {"path": "main.py"}, "auto") == "allow"
    assert runner.check_tool_permission("command", {"cmd": "pytest"}, "auto") == "allow"

    # Leaving workspace in auto mode -> asks!
    assert runner.check_tool_permission("write", {"path": "../outside.py"}, "auto") == "ask"
    assert runner.check_tool_permission("command", {"cmd": "cat ../outside.py"}, "auto") == "ask"


def test_auto_mode_respects_explicit_allow_and_deny_outside(tmp_path):
    ws = str(tmp_path / "project")
    os.makedirs(ws, exist_ok=True)
    perms = {
        "write": {"*secret*": "deny", "../shared/*": "allow", "*": "ask"},
        "command": {"rm -rf*": "deny", "*": "ask"},
    }
    runner = _make_runner(ws, permissions=perms)

    assert runner.check_tool_permission("write", {"path": "../shared/ok.txt"}, "auto") == "allow"
    assert runner.check_tool_permission("write", {"path": "../other/x.txt"}, "auto") == "ask"
    assert runner.check_tool_permission("write", {"path": "my_secret.env"}, "auto") == "deny"
    assert runner.check_tool_permission("command", {"cmd": "rm -rf /"}, "auto") == "deny"


def test_sandbox_off_returns_none(tmp_path):
    argv, backend = build_sandboxed_command("echo hi", str(tmp_path), sandbox_mode="off")
    assert argv is None
    assert backend == "off"
