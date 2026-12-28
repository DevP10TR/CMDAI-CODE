"""The model can ask the user in every mode where somebody is there to answer."""
import asyncio
import threading
import time

import pytest
from conftest import web_client
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from textual.app import App
from textual.widgets import Input

from cmdai.agent.runner import AgentRunner
from cmdai.agent.tool_specs import format_tool_call_as_xml, get_native_tool_schemas
from cmdai.agent.tools import AgentContext
from cmdai.core import session_runtime
from cmdai.core.tiny_cli import TinySession, _build_inline_app
from cmdai.tui.modals.ask import AskModal
from cmdai.tui.widgets.side_chat import _SIDE_BLOCKED_TOOLS


def _runner(tmp_path, mode, handler):
    ctx = AgentContext(workdir=str(tmp_path))
    ctx.mode = mode
    return AgentRunner(ctx=ctx, ask_handler=handler)


@pytest.mark.parametrize("mode", ["auto", "code", "plan"])
def test_the_answer_reaches_the_model_after_one_question(tmp_path, mode):
    asked = []

    def answer(question, options, *_):
        asked.append((question, options))
        return "PostgreSQL"

    runner = _runner(tmp_path, mode, answer)
    res = runner.execute_tool("ask", {"question": "Which database?", "options": "SQLite, one file|PostgreSQL"}, ask=True)
    assert asked == [("Which database?", ["SQLite, one file", "PostgreSQL"])]
    assert res["success"] and res["answer"] == "PostgreSQL"


def test_closed_question_and_nobody_to_ask(tmp_path):
    res = _runner(tmp_path, "auto", lambda *_: "").execute_tool("ask", {"question": "Name?"})
    assert "closed the question" in res["answer"]
    res = _runner(tmp_path, "auto", None).execute_tool("ask", {"question": "Name?"})
    assert not res["success"] and "Decide yourself" in res["error"]


def test_ask_is_offered_only_where_it_works():
    def names(**kw):
        return {s["function"]["name"] for s in get_native_tool_schemas(**kw)}

    for kw in ({"mode": "auto"}, {"mode": "code"}, {"mode": "plan"}, {"profile": "tiny"}):
        assert "ask" in names(**kw)
    assert "ask" not in names(can_ask=False)
    assert "ask" in _SIDE_BLOCKED_TOOLS


def test_native_call_survives_the_tag_form(tmp_path):
    seen = []
    runner = _runner(tmp_path, "auto", lambda q, o, *_: seen.append((q, o)) or "x")
    tag = format_tool_call_as_xml("ask", {"question": 'Use "A" & B?', "options": "Yes|No"})
    name, args = runner.parse_xml_tool_calls(tag)[0][:2]
    runner.execute_tool(name, args)
    assert seen == [('Use "A" & B?', ["Yes", "No"])]


@pytest.mark.parametrize("options,keys,expected", [
    ([], ["h", "i", "enter"], "hi"),
    ([], ["escape"], ""),
    (["One", "Two"], ["2"], "Two"),
])
def test_question_window(options, keys, expected):
    got = []

    async def run():
        app = App()
        async with app.run_test(size=(100, 30)) as pilot:
            app.push_screen(AskModal("What name?", options=options), got.append)
            await pilot.pause()
            await pilot.pause()
            if not options:
                assert isinstance(app.focused, Input)
            await pilot.press(*keys)
            await pilot.pause()

    asyncio.run(run())
    assert [v or "" for v in got] == [expected]


@pytest.mark.parametrize("typed,expected", [("2", "Two"), ("my own", "my own"), ("\x1b", "")])
def test_tiny_asks_above_the_input(tmp_path, typed, expected):
    session = TinySession(workdir=str(tmp_path))
    answers = []
    session.run_turn = lambda *_, **__: answers.append(session.runner.ask_handler("Which?", ["One", "Two"]))

    async def run(pipe):
        app = _build_inline_app(session, InMemoryHistory(), list, pt_input=pipe, pt_output=DummyOutput())
        task = asyncio.create_task(app.run_async())
        await asyncio.sleep(0.3)
        pipe.send_text("go\r")
        await asyncio.sleep(0.5)
        assert not answers, "it waits for the user"
        pipe.send_text(typed if typed == "\x1b" else typed + "\r")
        for _ in range(60):
            if answers:
                break
            await asyncio.sleep(0.05)
        app.exit()
        await task

    with create_pipe_input() as pipe:
        asyncio.run(run(pipe))
    assert answers == [expected]


@pytest.mark.parametrize("options", [["One", "Two"], []])
def test_web_shows_the_question_and_returns_the_answer(tmp_path, monkeypatch, options):
    got = []

    def turn(self, *_, **__):
        got.append(self.agent_runner.ask_handler("Which?", options))
        return "ok"

    monkeypatch.setattr(session_runtime.SessionRuntime, "run_turn", turn)
    client = web_client(app_root=tmp_path, workdir=tmp_path)
    asked = []
    real_put = asyncio.Queue.put_nowait

    def put(queue, item):
        real_put(queue, item)
        if isinstance(item, tuple) and item and item[0] == "approval_request":
            asked.append(item[1])
            threading.Thread(target=lambda: (time.sleep(0.1), client.post(
                "/api/agent/respond", json={"id": item[1]["id"], "decision": "Two"}))).start()

    monkeypatch.setattr(asyncio.Queue, "put_nowait", put)
    reply = client.post("/api/agent/stream", json={
        "prompt": "hi", "mode": "auto", "provider": "opencode_zen", "model": "m"})
    assert reply.status_code == 200, reply.text
    assert got == ["Two"]
    details = asked[0]["details"]
    assert details["action"] == "ask" and details["question"] == "Which?" and details.get("options", []) == options
