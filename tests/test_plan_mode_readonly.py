import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cmdai.agent.runner import AgentRunner
from cmdai.agent.tool_specs import get_native_tool_schemas
from cmdai.agent.tools import AgentContext


def test_plan_mode_native_schemas_exclude_subagent_and_keep_readonly():
    schemas = get_native_tool_schemas(mode="plan")
    names = {s["function"]["name"] for s in schemas}
    for blocked in ("subagent", "spawn_subagent", "task", "write", "edit", "multi_edit", "command"):
        assert blocked not in names
    for allowed in ("read", "ls", "glob", "search", "todo"):
        assert allowed in names


def test_plan_mode_runner_blocks_subagent_execution_and_permission(tmp_path):
    ctx = AgentContext(workdir=str(tmp_path))
    ctx.mode = "plan"
    runner = AgentRunner(ctx)

    assert runner.check_tool_permission("subagent", {}, "plan") == "deny"
    assert runner.check_tool_permission("spawn_subagent", {}, "plan") == "deny"
    assert runner.check_tool_permission("task", {}, "plan") == "deny"

    res = runner.execute_tool("subagent", {"name": "Worker", "task": "do stuff"}, ask=False, notify=False)
    assert res["success"] is False
    assert "PLAN MODE ACTIVE" in res["error"]
