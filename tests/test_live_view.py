"""What the user watches while the agent works: thinking, writing, tool rows and the token count."""

import asyncio
import json
import os
import sys
from types import SimpleNamespace

from PIL import Image
from textual.app import App
from textual.containers import VerticalScroll

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cmdai.core.context_meter import ContextMeter
from cmdai.core.live_code import extract_code_from_tool_args
from cmdai.core.sessions import is_user_prompt_message
from cmdai.tui.app_parts.worker_mixin import WorkerMixin
from cmdai.tui.styles import SWIFT_CSS
from cmdai.tui.widgets import AssistantTurnCard, StepGroup
from cmdai.tui.widgets.streaming_markdown import stable_length
from cmdai.tui.widgets.thinking_block import GrowingMarkdown


class ChatApp(App):
    CSS = SWIFT_CSS

    def compose(self):
        yield VerticalScroll(id="chat-scroll")


def in_chat(check, folded=True):
    async def go():
        app = ChatApp()
        async with app.run_test(size=(100, 50)) as pilot:
            app.steps_folded = folded
            card = AssistantTurnCard("m", has_thinking=True)
            await app.query_one("#chat-scroll").mount(card)
            await pilot.pause()
            await check(app, card, pilot)
    asyncio.run(go())


def line(app):
    return app.query(StepGroup).last().label()


def test_the_same_file_counts_once_and_colours_are_calm():
    async def check(app, card, pilot):
        for _ in range(3):
            card.add_tool("edit", "a.py")
            card.finish_tool({"success": True, "diff_entries": [(1, "add", "x"), (1, "del", "y")]}, "edit", "a.py")
        card.add_tool("write", "b (1).py")
        card.finish_tool({"success": True, "content": "1\n2\n3", "lines": 3}, "write", "b (1).py")
        card.finish(1.0)
        await pilot.pause()
        text = line(app)
        assert "4 steps · 2 files changed" in text.plain, text.plain
        assert "+6 -3" in text.plain, text.plain
        styles = " ".join(str(s.style) for s in text.spans)
        assert "#6a9574" in styles and "#a87272" in styles
        assert "#3fb950" not in styles and "#f85149" not in styles
    in_chat(check)


def test_written_lines_grow_in_the_closed_line_and_the_code_is_there_when_opened():
    async def check(app, card, pilot):
        card.set_generating_tool("write", "main.js", "(writing…)", call_idx=0)
        await pilot.pause()
        for n in (5, 40, 90):
            code = "\n".join(f"let v{i} = {i};" for i in range(n))
            card.set_generating_tool("write", "main.js", code, call_idx=0, lines=n)
        await pilot.pause()
        assert "1 step · Writing main.js  +90" in line(app).plain, line(app).plain
        assert len(card.tool_blocks) == 1
        await pilot.click(StepGroup)
        await pilot.pause()
        shown = str(card.tool_blocks[0].details_widget.render())
        assert "let v89" in shown and "writing…" not in shown
    in_chat(check)


def test_a_cut_preview_keeps_real_line_numbers():
    async def check(app, card, pilot):
        block = card.add_tool("write", "main.js", announced=True)
        block.set_live_code("…\nlast but one\nlast", total_lines=700)
        await pilot.pause()
        shown = str(block.details_widget.render())
        assert "699    last but one" in shown and "700    last" in shown and "…" not in shown
    in_chat(check, folded=False)


def test_code_sent_before_the_path_is_shown():
    raw = json.dumps({"content": "line one\nline two", "path": "a.txt"})
    assert extract_code_from_tool_args(raw[:24], is_args=True) == "line one\nl"
    assert extract_code_from_tool_args(raw[:24]) is None, "a JSON file with a content key is not a call"

    async def check(app, card, pilot):
        card.set_generating_tool("write", "", "line one\nl", call_idx=0, lines=2)
        await pilot.pause()
        assert "Writing a file  +2" in line(app).plain, line(app).plain
        card.set_generating_tool("write", "a.txt", "line one\nline two", call_idx=0, lines=2)
        await pilot.pause()
        assert len(card.tool_blocks) == 1 and "a.txt" in line(app).plain
    in_chat(check)


def test_one_call_is_one_row_even_when_its_names_differ():
    async def check(app, card, pilot):
        card.set_generating_tool("browser", "http://127.0.0.1:1/", "(writing…)", call_idx=0)
        card.set_generating_tool("browser", "http://127.0.0.1:2/", "(writing…)", call_idx=1)
        await pilot.pause()
        first = card.add_tool("browser", "Test the game")
        await pilot.pause()
        assert len(card.tool_blocks) == 2, "two calls, two rows"
        assert first is card.tool_blocks[0] and first.target == "Test the game"
        card.finish_tool({"success": True}, "browser", "Test the game (3 steps)")
        assert card.add_tool("browser", "http://127.0.0.1:2/") is card.tool_blocks[1]
        assert len(card.tool_blocks) == 2
    in_chat(check, folded=False)


def test_thinking_only_grows_and_finished_parts_are_left_alone():
    async def check(app, card, pilot):
        text = "".join(f"Paragraph **{i}** about `code`.\n\n```js\nlet a = {i};\n\nlet b;\n```\n\n- one\n- two\n\n" for i in range(150))
        card.start_thinking()
        card.thinking_block.set_expanded(True)
        body = card.thinking_block.body_widget
        height, parts = 0, []
        for end in range(500, len(text) + 1, 500):
            body.show_text(text[:end])
            await pilot.pause()
            now = list(body.children)
            assert now[: len(parts) - 1] == parts[:-1], "a finished part was replaced"
            assert body.size.height >= height - 2, "the text jumped up"
            height, parts = body.size.height, now
        body.show_text(text)
        await pilot.pause()
        plain = "\n".join(str(w.render()) for w in body.children)
        assert "```" not in plain and "**" not in plain
        assert "Paragraph 0 " in plain and "Paragraph 149 " in plain
        assert len(body.children) < 12
    in_chat(check, folded=False)


def test_a_part_never_ends_inside_code_or_a_list():
    assert stable_length("short\n\n", 100) == 0
    code = "a\n\n```\n" + "x\n\n" * 50 + "```\n\nend"
    assert code[stable_length(code, 20):] == "end"
    listed = "- one\n\n  more of one\n\nnext"
    assert listed[stable_length(listed, 3):] == "next"
    assert GrowingMarkdown.PART_CHARS > 500


def test_token_count_starts_with_the_instructions_grows_and_takes_the_servers_number():
    meter = ContextMeter()
    messages = [{"role": "user", "content": "x" * 400}]
    meter.start_step(5000)
    start = meter.total(messages)
    assert 5100 <= start <= 5110
    seen = [start]
    for chars in (400, 4000, 40000):
        meter.set_live("thinking", chars)
        seen.append(meter.total(messages))
    assert seen == sorted(seen) and seen[-1] == start + 10000
    meter.finish_step(5200, 9000, len(messages) + 1)
    assert meter.total(messages) == 14200
    messages.append({"role": "assistant", "content": "y" * 36000})
    assert meter.total(messages) == 14200, "the answer is already in the server's number"
    messages.append({"role": "tool", "content": "z" * 400})
    assert 14300 <= meter.total(messages) <= 14310
    meter.forget()
    assert meter.total(messages[:1]) == start


def test_leaving_out_old_results_lowers_the_count_once():
    meter = ContextMeter()
    old = {"role": "tool", "content": "r" * 40_000}
    rest = [{"role": "user", "content": "x" * 400}, {"role": "assistant", "content": "y" * 20_000}]
    meter.start_step(3000)
    meter.finish_step(23_000, 1000, 3)
    before = meter.total([old, *rest])
    meter.shrink([old, *rest], [{**old, "content": "[cleared]"}, *rest])
    after = meter.total([old, *rest])
    assert before == 24_000
    assert 9_500 <= after <= 10_500, "a third of the conversation and the instructions stay"
    meter.start_step(3000)
    assert meter.total([old, *rest]) == after


def test_an_image_is_not_counted_by_its_file_size():
    meter = ContextMeter()
    meter.start_step(100)
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 300_000}}
    assert meter.total([{"role": "user", "content": [image]}]) < 2000


def test_screenshots_become_a_new_message(tmp_path):
    path = tmp_path / "shot.png"
    Image.new("RGB", (8, 8)).save(path)
    app = SimpleNamespace(
        agent_ctx=SimpleNamespace(pending_images=[{"path": str(path), "question": ""}]),
        _capability=lambda: SimpleNamespace(vision=True),
        _image_to_data_uri=WorkerMixin._image_to_data_uri,
    )
    message = WorkerMixin._take_pending_images(app)
    assert [p["type"] for p in message["content"]] == ["text", "image_url"]
    assert not is_user_prompt_message(message), "it is not something the user wrote"
    assert app.agent_ctx.pending_images == []
    assert WorkerMixin._take_pending_images(app) is None
