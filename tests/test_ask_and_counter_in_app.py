"""A question and the clearing of old results, each in the real app with a fake model."""

import asyncio
import copy
import json
import time
from unittest.mock import patch

from cmdai.core.providers import _finalize_accumulated_tool_calls
from cmdai.tui.modals.ask import AskModal
from cmdai.tui.widgets.status_bars import BottomStatusBar

from test_chat_stability import STREAM, _until, make_app  # noqa: F401


def _server_size(messages):
    """A server that counts more tokens than the app's own estimate, as real ones do."""
    return 3000 + len(json.dumps(messages, ensure_ascii=False)) // 3


def _model(sent, calls):
    def fake(*args, messages=None, on_token=None, on_usage=None, **kwargs):
        step = len(sent)
        sent.append(copy.deepcopy(messages))
        time.sleep(0.4)
        if step >= len(calls):
            on_token("Done.")
            on_usage({"prompt_tokens": _server_size(messages), "completion_tokens": 5, "estimated": False})
            return "Done.", ""
        name, arguments = calls[step]
        raw, out, usage = json.dumps(arguments), [], {}
        _finalize_accumulated_tool_calls({0: {"id": f"c{step}", "name": name, "arguments": raw}}, out, usage, on_token)
        on_usage(usage)
        on_usage({"prompt_tokens": _server_size(messages), "completion_tokens": len(raw) // 3, "estimated": False})
        return "".join(out), ""
    return fake


def test_auto_mode_asks_and_the_model_gets_the_answer(make_app):  # noqa: F811
    sent = []

    async def go():
        app = make_app()
        with patch(STREAM, _model(sent, [("ask", {"question": "Which engine?", "options": "Canvas|Three.js"})])):
            async with app.run_test(size=(110, 40)) as pilot:
                app._handle_submit("Build a game", from_hero=True)
                await _until(pilot, lambda: isinstance(app.screen, AskModal))
                assert len(sent) == 1
                await pilot.press("2")
                await _until(pilot, lambda: len(sent) == 2 and not app.is_generating)

    asyncio.run(go())
    assert "Three.js" in str(sent[1][-1]["content"])


def test_the_counter_drops_once_when_old_files_are_cleared(make_app):  # noqa: F811
    sent, seen = [], []
    text = "\n".join(f"const value{i} = {i};" for i in range(1500))
    calls = [("write", {"path": f"f{n}.js", "content": text}) for n in range(8)]

    async def go():
        app = make_app()
        with patch(STREAM, _model(sent, calls)):
            async with app.run_test(size=(110, 40)) as pilot:
                app._handle_submit("Build a game", from_hero=True)
                await _until(pilot, lambda: app.is_generating)
                bar = app.query_one(BottomStatusBar)
                end = time.monotonic() + 50
                while app.is_generating and time.monotonic() < end:
                    await asyncio.sleep(0.02)
                    app._update_bottom_token_bar(force=True)
                    if not seen or seen[-1][1] != bar.current_tokens:
                        seen.append((len(sent), bar.current_tokens))

    asyncio.run(go())
    sizes = [_server_size(m) for m in sent]
    cleared = [i for i in range(1, len(sizes)) if sizes[i] < sizes[i - 1]]
    assert cleared, "the scenario must reach the clearing"
    for i in cleared:
        during = [tokens for step, tokens in seen if step == i + 1][:1]
        assert during and abs(during[0] - sizes[i]) < 0.2 * sizes[i], (during, sizes, seen)
