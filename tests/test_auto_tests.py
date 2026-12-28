"""Automatic project tests after a turn that changed files."""
import threading
import time

import pytest

from cmdai.core import headless, shell
from cmdai.core.auto_tests import AutoTests, find_tests

from test_chat_stability import make_app  # noqa: E402,F401

pytestmark = pytest.mark.skipif(not shell.find_bash(), reason="needs Bash")
EDIT = [("edit", {"path": "calc.py"})]


@pytest.fixture
def project(tmp_path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef old():\n    return 1\n")
    (tmp_path / "test_calc.py").write_text(
        "from calc import add, old\n\n\ndef test_add():\n    assert add(1, 2) == 3\n\n\n"
        "def test_old():\n    assert old() == 2\n")
    return tmp_path


def _write(project, add="a + b", old="1"):
    (project / "calc.py").write_text(f"def add(a, b):\n    return {add}\n\n\ndef old():\n    return {old}\n")


def test_find_tests(tmp_path):
    assert find_tests(str(tmp_path)) == ("", "")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    assert find_tests(str(tmp_path)) == ("", "")  # a Python project without tests
    (tmp_path / "package.json").write_text('{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}')
    assert find_tests(str(tmp_path)) == ("", "")
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    assert find_tests(str(tmp_path)) == ("npm", "npm test")


def test_nothing_runs_without_changes_or_tests(tmp_path):
    ran = []
    auto = AutoTests(str(tmp_path), on_start=ran.append)
    assert auto.finish() == "" and auto.summary == ""
    auto.before_tools([("read", {"path": "a"})])
    assert auto._before is None
    auto.before_tools(EDIT)
    (tmp_path / "a.txt").write_text("x")
    assert auto.finish() == "" and auto.summary == "" and not ran


def test_new_failure_goes_back_old_one_does_not(project):
    auto = AutoTests(str(project))
    auto.before_tools(EDIT)
    _write(project, add="a - b")
    message = auto.finish()
    assert "- test_calc.py::test_add" in message and "- test_calc.py::test_old" not in message
    assert "leave them: test_calc.py::test_old" in message
    assert auto.status == "failed" and "same failure" not in message

    _write(project, add="a -  b")
    assert "same failure came back" in auto.finish()

    _write(project)
    (project / "note.txt").write_text("x")
    assert auto.finish() == ""
    assert auto.status == "passed" and "1 failed before" in auto.summary


def test_many_attempts_are_allowed_until_it_passes(project):
    (project / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    auto = AutoTests(str(project))
    auto.before_tools(EDIT)
    for i in range(5):
        _write(project, add=f"a - b - {i}")
        assert auto.finish()
    _write(project)
    assert auto.finish() == "" and auto.summary == "Tests passed."


def test_agent_that_changes_nothing_is_asked_once_more(project):
    auto = AutoTests(str(project))
    auto.before_tools(EDIT)
    _write(project, add="a - b")
    assert auto.finish()
    assert "changed nothing" in auto.finish()
    assert auto.finish() == "" and auto.status == "failed"


def test_user_can_stop_the_tests(project):
    (project / "test_calc.py").write_text("import time\n\n\ndef test_slow():\n    time.sleep(60)\n")
    stop = threading.Event()
    auto = AutoTests(str(project), is_aborted=stop.is_set)
    auto.before_tools(EDIT)
    _write(project, old="3")
    threading.Timer(1.5, stop.set).start()
    began = time.monotonic()
    assert auto.finish() == "" and auto.status == "not_run"
    assert time.monotonic() - began < 15


def test_switched_off_or_forbidden(project):
    for auto in (AutoTests(str(project), {"agent": {"auto_tests": False}}),
                 AutoTests(str(project), may_run=lambda cmd: False)):
        auto.before_tools(EDIT)
        _write(project, add="a - b", old=str(time.time_ns()))
        assert auto.finish() == "" and auto.status in ("", "not_run")


def _run(project, replies, **options):
    seen = []

    def model(*args, **kwargs):
        seen.append([dict(m) for m in args[2]] if len(args) > 2 else [])
        return replies.pop(0), "", {}

    original = headless.call_model_step
    headless.call_model_step = model
    try:
        result = headless.run_headless("fix", workdir=str(project), provider="local_gguf", model="m",
                                       save_session=False, **options)
    finally:
        headless.call_model_step = original
    return result, seen


def test_headless_gives_failures_back(project):
    bad = '<tool:edit path="calc.py"><old>return a + b</old><new>return a - b</new></tool:edit>'
    good = '<tool:edit path="calc.py"><old>return a - b</old><new>return b + a</new></tool:edit>'
    result, seen = _run(project, [bad, "done", good, "really done"])
    assert result["error"] is None and result["response"] == "really done"
    assert result["tests"]["status"] == "passed"
    assert "test_calc.py::test_add" in seen[2][-1]["content"]


def test_headless_without_command_does_not_run_tests(project):
    bad = '<tool:edit path="calc.py"><old>return a + b</old><new>return a - b</new></tool:edit>'
    result, _ = _run(project, [bad, "done"], disallowed_tools=["command"])
    assert result["tests"]["status"] == "not_run"
    result, _ = _run(project, ["just an answer"])
    assert "tests" not in result


BAD = '<tool:edit path="calc.py"><old>return a + b</old><new>return a - b</new></tool:edit>'
GOOD = '<tool:edit path="calc.py"><old>return a - b</old><new>return b + a</new></tool:edit>'


def test_web_runtime_gives_failures_back_and_shows_the_result(project, monkeypatch):
    from cmdai.core import session_runtime

    replies = [BAD, "done", GOOD, "really done"]
    monkeypatch.setattr(session_runtime, "stream_chat_completion", lambda **_: (replies.pop(0), ""))
    runtime = session_runtime.SessionRuntime(workdir=str(project), provider="openai", model="x", mode="auto")
    tokens, tools = [], []
    answer = runtime.run_turn("fix", on_token=tokens.append, on_tool_finish=lambda n, a, r: tools.append((n, r)))
    assert answer.startswith("really done\n\nTests: nothing new fails")
    assert "nothing new fails" in tokens[-1] and not replies
    assert [n for n, _ in tools] == ["edit", "command", "edit", "command"]


@pytest.mark.parametrize("max_turns", [16, 1])
def test_tiny_terminal_gives_failures_back_past_the_step_limit(project, max_turns):
    import io

    from rich.console import Console

    from cmdai.core.tiny_cli import TinySession

    replies = [BAD, GOOD, "really done"] if max_turns == 1 else [BAD, "done", GOOD, "really done"]
    out = io.StringIO()
    session = TinySession(workdir=str(project), provider="openai", model="x", console=Console(file=out, width=200))
    session.mode = session.ctx.mode = "auto"
    session.run_turn("fix", max_turns=max_turns, completion_fn=lambda p, m, msgs: (replies.pop(0), ""))
    assert "nothing new fails" in out.getvalue()
    assert "b + a" in (project / "calc.py").read_text()
    assert len(replies) == (1 if max_turns == 1 else 0)


def test_terminal_app_gives_failures_back_and_shows_the_result(make_app):
    import asyncio
    from unittest.mock import patch

    from test_chat_stability import STREAM, _until

    project = make_app.project
    _write(project)
    (project / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    replies = [BAD, "I changed the function.", GOOD, "Now it is fixed."]

    def fake(*args, on_token=None, **kwargs):
        text = replies.pop(0)
        on_token(text)
        return text, ""

    async def run():
        app = make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            app._handle_submit("fix the function", from_hero=True)
            await _until(pilot, lambda: not replies and not app.is_generating, timeout=60)
            texts = [str(t.get("text") or "") for t in app._transcript]
            assert "Tests passed." in texts, app._transcript
            assert any("tests after your changes" in str(m.get("content")) for m in app.messages)

    with patch(STREAM, fake):
        asyncio.run(run())
    assert "b + a" in (project / "calc.py").read_text()
