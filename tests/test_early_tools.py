"""Look-only tools start while the model is still writing; everything else waits."""
import json

import pytest

from cmdai.agent.runner import AgentRunner
from cmdai.agent.tools import AgentContext
from cmdai.core.providers import _start_early_tools


@pytest.fixture
def runner(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("one")
    made = AgentRunner(AgentContext(str(tmp_path)))
    monkeypatch.setattr(made, "check_tool_permission", lambda *a, **k: "allow")
    return made


def call(name, args):
    return {"id": "x", "name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}


def started(*calls):
    seen = []
    _start_early_tools(lambda name, args: seen.append(name), set(), dict(enumerate(calls)))
    return seen


def test_only_complete_look_only_calls_before_the_first_change_start():
    read, write = call("read", {"path": "a"}), call("write", {"path": "a", "content": "x"})
    assert started(read, call("ls", {}), write, read) == ["read", "ls"]
    assert started(write, read) == [] and started(call("command", {"cmd": "ls"})) == []
    assert started(call("read", '{"path": "a')) == []


def test_each_call_starts_once():
    seen, state, calls = [], set(), {0: call("ls", {})}
    for _ in range(3):
        _start_early_tools(lambda name, args: seen.append(name), state, calls)
    assert seen == ["ls"]


def test_the_early_result_is_used_once_and_events_come_at_the_usual_time(runner, tmp_path):
    events = []
    runner.on_tool_start = lambda *a: events.append("start")
    runner.on_tool_finish = lambda *a: events.append("finish")
    runner.early_tools()("read", {"path": "a.txt"})
    next(iter(runner._early.values())).result()
    assert events == []
    (tmp_path / "a.txt").write_text("two")
    assert "one" in runner.execute_tool("read", {"path": "a.txt"})["content"] and events == ["start", "finish"]
    assert "two" in runner.execute_tool("read", {"path": "a.txt"})["content"]


def test_results_of_an_earlier_request_are_dropped(runner, tmp_path):
    runner.early_tools()("read", {"path": "a.txt"})
    next(iter(runner._early.values())).result()
    (tmp_path / "a.txt").write_text("two")
    runner.early_tools()
    assert "two" in runner.execute_tool("read", {"path": "a.txt"})["content"]


def test_nothing_starts_early_without_permission(runner, monkeypatch):
    runner.early_tools(lambda name, args: False)("read", {"path": "a.txt"})
    assert not runner._early
    monkeypatch.setattr(runner, "check_tool_permission", lambda *a, **k: "ask")
    runner.early_tools()("read", {"path": "a.txt"})
    assert not runner._early


def test_a_failed_early_start_is_run_again(runner, tmp_path):
    runner.early_tools()("read", {"path": "new.txt"})
    next(iter(runner._early.values())).result()
    (tmp_path / "new.txt").write_text("here")
    assert "here" in runner.execute_tool("read", {"path": "new.txt"})["content"]
