"""Regression tests for the subagent window's reasoning blocks.

The bug: the Thinking header showed the subagent's total runtime and kept
counting after the reasoning phase ended, and every later reasoning run was
merged back into the first block.  These tests pin the two rules that fix it:

* each reasoning run is its own item/block with its own duration, and
* a sealed block is never touched again.
"""

from __future__ import annotations

import time

from cmdai.agent.subagents.stream import SubagentStream
from cmdai.tui.modals.subagent_chat import SubagentChatModal


class FakeThinking:
    def __init__(self) -> None:
        self.thinking_text = ""
        self.start_time = 0.0
        self.elapsed = 0.0
        self.is_finished = False
        self.is_expanded = False
        self.removed = False

    def update_header(self, live: bool = False) -> None:
        pass

    def _update_body(self) -> None:
        pass

    def finish(self, elapsed=None) -> None:
        if self.is_finished:
            return
        self.is_finished = True
        if elapsed is not None and elapsed > 0:
            self.elapsed = float(elapsed)
        elif self.elapsed <= 0:
            self.elapsed = max(0.001, time.time() - self.start_time)

    def remove(self) -> None:
        self.removed = True


class FakeTool:
    def __init__(self, tool: str, target: str) -> None:
        self.tool = tool
        self.target = target
        self.finished = False

    def finish(self, res) -> None:
        self.finished = True


class FakeCard:
    def __init__(self) -> None:
        self.blocks = []
        self.texts = []
        self.tools = []
        self.order = []
        self.thinking_block = None
        self.current_body_widget = None
        self.raw_text = ""
        self.current_status = ""

    def start_thinking(self):
        if self.thinking_block is not None and not self.thinking_block.is_finished:
            return self.thinking_block
        block = FakeThinking()
        self.blocks.append(block)
        self.thinking_block = block
        self.order.append(("thinking", block))
        return block

    def append_text_block(self, text: str) -> None:
        self.texts.append(text)
        self.order.append(("text", text))
        # Mirror AssistantTurnCard: a mounted body becomes the current one.
        self.current_body_widget = object()

    def update_content(self, text: str) -> None:
        if self.texts:
            self.texts[-1] = text
        self.order.append(("update", text))

    def add_tool(self, tool: str, target: str):
        block = FakeTool(tool, target)
        self.tools.append(block)
        return block


def _modal() -> SubagentChatModal:
    modal = object.__new__(SubagentChatModal)
    modal._reset_stream_state()
    return modal


def _event(stream: SubagentStream, kind: str, ts: float, **data):
    ev = stream.append(kind, **data)
    ev.timestamp = ts
    return ev


def test_stream_items_split_reasoning_runs():
    stream = SubagentStream("a1")
    _event(stream, "thinking_delta", 100.0, text="Plan")
    _event(stream, "thinking_delta", 101.5, text=" step.")
    _event(stream, "text_delta", 102.0, text="Ok.")
    _event(stream, "tool_start", 103.0, tool_call_id="t1", tool="read", target="a.txt")
    _event(stream, "tool_result", 103.5, tool_call_id="t1", result={"success": True})
    _event(stream, "thinking_delta", 110.0, text="Now read b")
    _event(stream, "thinking_delta", 111.0, text=".")
    _event(stream, "text_delta", 112.0, text="Done")

    items = SubagentChatModal._stream_items(stream)
    kinds = [kind for kind, _ in items]
    assert kinds == ["thinking", "text", "tool", "thinking", "text"]

    first = items[0][1]
    second = items[3][1]
    assert first["text"] == "Plan step."
    assert first["elapsed"] == 1.5
    assert second["text"] == "Now read b."
    assert second["elapsed"] == 1.0


def test_sealed_reasoning_block_keeps_its_clock():
    modal = _modal()
    card = FakeCard()

    modal._think_feed(card, "First", 10.0)
    modal._think_feed(card, " thought", 11.5)
    assert len(card.blocks) == 1
    assert card.blocks[0].thinking_text == "First thought"

    modal._think_seal(card)
    first = card.blocks[0]
    assert first.is_finished
    assert first.elapsed == 1.5
    assert card.thinking_block is None
    assert modal._think_widget is None

    # A later reasoning run must mount a NEW block with its own clock.
    modal._think_feed(card, "Second", 20.0)
    modal._think_feed(card, " thought", 21.0)
    assert len(card.blocks) == 2
    modal._think_seal(card)
    second = card.blocks[1]
    assert second.thinking_text == "Second thought"
    assert second.elapsed == 1.0

    # The finished block's clock never moves again.
    assert first.elapsed == 1.5
    assert first.thinking_text == "First thought"


def test_thinking_end_seals_phase_at_the_boundary():
    modal = _modal()
    card = FakeCard()
    stream = SubagentStream("a1")
    _event(stream, "thinking_delta", 10.0, text="Planning")
    _event(stream, "thinking_delta", 11.0, text=" now")
    _event(stream, "thinking_end", 12.0)

    modal._apply_stream_events(card, stream)

    assert len(card.blocks) == 1
    assert card.blocks[0].is_finished
    # Measured up to the first content token, not up to a tool event that may
    # arrive seconds after the model stopped thinking.
    assert card.blocks[0].elapsed == 2.0
    assert modal._think_widget is None


def test_stream_items_use_thinking_end_timestamp():
    stream = SubagentStream("a1")
    _event(stream, "thinking_delta", 10.0, text="Planning")
    _event(stream, "thinking_end", 12.0)
    _event(stream, "tool_start", 20.0, tool_call_id="t1", tool="read", target="a.txt")

    items = SubagentChatModal._stream_items(stream)
    assert items[0][0] == "thinking"
    assert items[0][1]["text"] == "Planning"
    assert items[0][1]["elapsed"] == 2.0
    assert items[1][0] == "tool"


def test_stale_stored_thinking_does_not_reopen_a_sealed_block():
    modal = _modal()
    card = FakeCard()

    modal._feed_stored_thinking(card, "Reasoning", live=True)
    assert len(card.blocks) == 1
    modal._think_seal(card)

    # The subagent marker keeps the last thought after a tool; a tick with the
    # same value must not create a second block.
    modal._feed_stored_thinking(card, "Reasoning", live=True)
    assert len(card.blocks) == 1
    # Nor when the value finally arrives as part of the finished report.
    modal._feed_stored_thinking(card, "Reasoning", live=False)
    assert len(card.blocks) == 1

    # A genuinely new reasoning run does open the next block.
    modal._feed_stored_thinking(card, "New reasoning", live=True)
    assert len(card.blocks) == 2


def test_stream_events_keep_two_reasoning_runs_apart():
    modal = _modal()
    card = FakeCard()
    stream = SubagentStream("a1")
    _event(stream, "thinking_delta", 10.0, text="Look")
    _event(stream, "thinking_delta", 11.0, text=" around.")
    _event(stream, "text_delta", 12.0, text="Starting.")
    _event(stream, "tool_start", 13.0, tool_call_id="t1", tool="read", target="a.txt")
    _event(stream, "tool_result", 14.0, tool_call_id="t1", result={"success": True})
    _event(stream, "thinking_delta", 20.0, text="Read done,")
    _event(stream, "thinking_delta", 21.0, text=" next step.")
    _event(stream, "text_delta", 22.0, text="Moving on.")

    modal._apply_stream_events(card, stream)

    assert len(card.blocks) == 2
    assert card.blocks[0].thinking_text == "Look around."
    assert card.blocks[0].elapsed == 1.0
    assert card.blocks[1].thinking_text == "Read done, next step."
    assert card.blocks[1].elapsed == 1.0
    # Both prose runs are separate blocks, and the tool sits between them.
    assert card.texts == ["Starting.", "Moving on."]
    assert len(card.tools) == 1


def test_reasoning_after_prose_lands_between_text_blocks():
    """A later reasoning run must not grow the text block above it.

    This is the "Thinking slides down" bug: the report kept being updated in
    the body widget above the new Thinking block, pushing it down the chat.
    """
    modal = _modal()
    card = FakeCard()
    stream = SubagentStream("a1")
    _event(stream, "text_delta", 10.0, text="Part 1")
    _event(stream, "thinking_delta", 11.0, text="hmm")
    _event(stream, "thinking_end", 12.0)
    _event(stream, "text_delta", 13.0, text=" Part 2")

    modal._apply_stream_events(card, stream)

    kinds = [kind for kind, _ in card.order]
    assert kinds == ["text", "thinking", "text"]
    assert card.texts == ["Part 1", "Part 2"]
    assert card.blocks[0].thinking_text == "hmm"
    assert card.blocks[0].is_finished


def test_stale_stored_thinking_after_prose_is_not_mounted_below_report():
    modal = _modal()
    card = FakeCard()
    modal._set_stream_text(card, "Report started")

    modal._feed_stored_thinking(card, "Whole reasoning that came late", live=True)

    assert card.texts == ["Report started"]
    assert card.blocks == []
    assert modal._stored_thinking == "Whole reasoning that came late"


def test_emit_items_makes_one_block_per_reasoning_item():
    modal = _modal()
    card = FakeCard()
    items = [
        ("thinking", {"text": "first", "elapsed": 1.5}),
        ("text", "answer one"),
        ("thinking", {"text": "second", "elapsed": 2.25}),
    ]
    modal._emit_items(card, items, 0)

    assert len(card.blocks) == 2
    assert card.blocks[0].thinking_text == "first"
    assert card.blocks[0].elapsed == 1.5
    assert card.blocks[1].thinking_text == "second"
    assert card.blocks[1].elapsed == 2.25
    assert card.texts == ["answer one"]


def test_thinking_item_key_ignores_growing_elapsed():
    modal = _modal()
    key_a = modal._item_key(("thinking", {"text": "abc", "elapsed": 1.0}), {})
    key_b = modal._item_key(("thinking", {"text": "abc", "elapsed": 9.0}), {})
    assert key_a == key_b
