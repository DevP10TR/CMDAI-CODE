"""Long work runs to its end: no step count stops it, only repeating the same call does."""

import asyncio
import io
import json
from unittest.mock import patch

import pytest
from rich.console import Console

from cmdai.core.providers import _finalize_accumulated_tool_calls
from cmdai.core.tiny_cli import TinySession

from test_chat_stability import STREAM, _until, make_app  # noqa: F401


def _run_in_app(make_app, step_for):  # noqa: F811
    sent = []

    def fake(*args, messages=None, on_token=None, on_usage=None, **kwargs):
        step = len(sent)
        sent.append([dict(m) for m in messages])
        call = step_for(step)
        if isinstance(call, str):
            on_token(call)
            return call, ""
        out, usage = [], {}
        raw = json.dumps(call[1])
        _finalize_accumulated_tool_calls({0: {"id": f"c{step}", "name": call[0], "arguments": raw}}, out, usage, on_token)
        on_usage(usage)
        return "".join(out), ""

    async def go():
        app = make_app()
        with patch(STREAM, fake):
            async with app.run_test(size=(110, 40)) as pilot:
                app._handle_submit("Build a game", from_hero=True)
                await _until(pilot, lambda: len(sent) > 0 and not app.is_generating, timeout=60)
                return list(app.messages)

    return sent, asyncio.run(go())


def test_the_app_finishes_sixty_steps_and_a_late_announcement_is_continued(make_app):  # noqa: F811
    def step_for(n):
        if n < 60:
            return "write", {"path": f"f{n}.txt", "content": f"line {n}"}
        if n == 60:
            return "Now I will write the last file:"
        if n == 61:
            return "write", {"path": "last.txt", "content": "end"}
        return "The game is ready."

    sent, messages = _run_in_app(make_app, step_for)
    assert len(sent) == 63
    assert messages[-1]["content"].endswith("The game is ready.")
    assert "last.txt" in json.dumps(messages)


def test_the_app_still_stops_a_model_that_writes_the_same_file_forever(make_app):  # noqa: F811
    sent, _ = _run_in_app(make_app, lambda n: ("write", {"path": f"f{n % 2}.txt", "content": "same"}))
    assert len(sent) < 15


def test_the_app_stops_when_the_context_error_never_goes_away(make_app):  # noqa: F811
    sent, _ = _run_in_app(make_app, lambda n: "Request failed: maximum context length reached.")
    assert len(sent) < 40


def _tiny(tmp_path, reply):
    session = TinySession(
        workdir=str(tmp_path), provider="openai", model="x", console=Console(file=io.StringIO(), width=200))
    session.mode = session.ctx.mode = "auto"
    asked = []

    def model(provider, name, messages):
        asked.append(1)
        return reply(len(asked) - 1), ""

    return asked, session.run_turn("go", completion_fn=model)


def test_tiny_finishes_sixty_steps(tmp_path):
    asked, answer = _tiny(
        tmp_path, lambda n: f'<tool:write path="f{n}.txt">x</tool:write>' if n < 60 else "All done.")
    assert len(asked) == 61 and answer == "All done."


def test_tiny_stops_a_model_that_only_repeats_itself(tmp_path):
    asked, _ = _tiny(tmp_path, lambda n: '<tool:ls path="." />')
    assert len(asked) == 7
