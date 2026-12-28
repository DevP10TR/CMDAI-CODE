"""One whole turn in the real app with a fake model: what is on the screen and what is sent."""

import asyncio
import copy
import json
import os
import time
from unittest.mock import patch

from PIL import Image

from cmdai.core.providers import _finalize_accumulated_tool_calls
from cmdai.tui.widgets import ToolBlock
from cmdai.tui.widgets.status_bars import BottomStatusBar

from test_chat_stability import STREAM, _until, make_app  # noqa: F401

THOUGHTS = "".join(f"Paragraph **{i}** about the `terrain` and the plane.\n\n- first\n- second\n\n" for i in range(400))
CODE = "\n".join(f"const value{i} = {i};" for i in range(1500))


def _pieces(text, count):
    size = max(1, len(text) // count)
    return [text[i:i + size] for i in range(0, len(text), size)]


def _model(sent, pause):
    calls = [
        (THOUGHTS, "I will build it.", "write", {"path": "main.js", "content": CODE}, 9000, 20000),
        ("Now a look.", "", "browser", {"task": "Test the game and describe it", "url": "http://127.0.0.1:1/"}, 30000, 100),
        ("Good.", "The game is ready.", None, None, 31000, 50),
    ]

    def fake(*args, messages=None, on_token=None, on_thinking=None, on_native_tool=None, on_usage=None, **kwargs):
        thoughts, text, tool, tool_args, tokens_in, tokens_out = calls[len(sent)]
        sent.append(copy.deepcopy(messages))
        out = []
        for piece in _pieces(thoughts, 150 if len(thoughts) > 1000 else 1):
            on_thinking(piece)
            time.sleep(pause)
        if text:
            out.append(text)
            on_token(text)
            time.sleep(0.1)
        if tool:
            raw = json.dumps(tool_args)
            for end in range(1, 101):
                on_native_tool(tool, raw[:len(raw) * end // 100], 0)
                time.sleep(pause)
            usage = {}
            _finalize_accumulated_tool_calls({0: {"id": "c1", "name": tool, "arguments": raw}}, out, usage, on_token)
            on_usage(usage)
        on_usage({"prompt_tokens": tokens_in, "completion_tokens": tokens_out, "estimated": False})
        return "".join(out), thoughts
    return fake


def test_a_whole_turn(make_app, tmp_path, monkeypatch):  # noqa: F811
    shot = tmp_path / "shot.png"
    Image.new("RGB", (16, 16)).save(shot)
    sent, seen = [], {"tokens": [], "gaps": [], "browser_rows": 0, "lines": [], "phase": []}
    out = os.environ.get("LIVE_VIEW_OUT", "")

    def browse(ctx, **kwargs):
        time.sleep(0.6)
        ctx.pending_images.append({"path": str(shot), "question": "What is there?"})
        return {"success": True, "content": "ok", "steps_count": 3}

    monkeypatch.setattr("cmdai.agent.tools.tool_browser", browse)

    async def go():
        app = make_app()
        with patch(STREAM, _model(sent, 0.012)):
            async with app.run_test(size=(110, 40)) as pilot:
                app._handle_submit("Build a flight game", from_hero=True)
                await _until(pilot, lambda: app.is_generating)
                bar = app.query_one(BottomStatusBar)
                last, frame = time.monotonic(), 0
                end = last + 60
                while app.is_generating and time.monotonic() < end:
                    await asyncio.sleep(0.01)
                    now = time.monotonic()
                    seen["gaps"].append(now - last - 0.01)
                    last = now
                    seen["tokens"].append(bar.current_tokens)
                    rows = [b for b in app.query(ToolBlock) if b.tool_name == "browser"]
                    seen["browser_rows"] = max(seen["browser_rows"], len(rows))
                    block = getattr(app._current_assistant_card, "thinking_block", None)
                    if block is not None and not block.is_expanded and len(sent) == 1:
                        block.set_expanded(True)
                    for group in app.query("StepGroup"):
                        text = group.label().plain
                        if text not in seen["lines"]:
                            seen["lines"].append(text)
                    seen["phase"].append((now, len(sent), bool(rows), any(b.tool_name == "write" for b in app.query(ToolBlock))))
                    if os.path.isdir(out) and len(seen["gaps"]) % 40 == 0:
                        app.save_screenshot(f"{frame:03}.svg", path=out)
                        frame += 1
                        last = time.monotonic()
                await pilot.pause(0.3)
                app._update_bottom_token_bar(force=True)
                seen["end"] = bar.current_tokens
                if os.path.isdir(out):
                    app.save_screenshot("end.svg", path=out)

    asyncio.run(go())
    if out:
        gaps = sorted(seen["gaps"])
        parts = {}
        for gap, (_, step, browser, write) in zip(seen["gaps"], seen["phase"]):
            parts.setdefault(f"step {step}{' write' if write else ''}{' browser' if browser else ''}", []).append(round(gap * 1000))
        print({k: (len(v), sorted(v)[len(v) // 2], sorted(v)[-4:]) for k, v in parts.items()})
        print(json.dumps({
            "browser_rows": seen["browser_rows"], "tokens": seen["tokens"][::60], "end": seen["end"],
            "worst_gap_ms": round(gaps[-1] * 1000), "p99_gap_ms": round(gaps[len(gaps) * 99 // 100] * 1000),
            "lines": seen["lines"][-8:], "roles": [[m["role"] for m in s] for s in sent],
            "first_user_same": [str(s[1]["content"])[:60] for s in sent],
        }, ensure_ascii=False, indent=1))

    assert len(sent) == 3
    assert seen["browser_rows"] == 1, "one call, one row"
    assert not any("Test the game" in line for line in seen["lines"])
    # Every request starts with exactly what the one before it sent.
    for before, after in zip(sent, sent[1:]):
        assert [(m["role"], m["content"]) for m in after[1:len(before)]] == [(m["role"], m["content"]) for m in before[1:]]
    assert sent[2][-1]["role"] == "user" and sent[2][-1]["content"][1]["type"] == "image_url"
    # The counter shows the instructions at once and ends on the server's number.
    assert next(t for t in seen["tokens"] if t != seen["tokens"][0]) > 2000
    assert 31000 <= seen["end"] <= 31200, seen["end"]
