from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

from textual import events
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll

from cmdai.core.resource_limits import (
    COMPACTION_THRESHOLD,
    build_summarization_payload,
    prune_message_for_summarization,
    should_summarize,
)
from cmdai.tui.app_parts.sessions_mixin import SessionsMixin
from cmdai.tui.app_parts.ui_mixin import UIMixin
from cmdai.tui.modals.subagent_chat import SubagentChatModal
from cmdai.tui.styles import SWIFT_CSS
from cmdai.tui.widgets.cards import AssistantTurnCard, ToolBlock
from cmdai.tui.widgets.input_box import AutoExpandingInput
from cmdai.tui.widgets.status_bars import BottomStatusBar


async def _until(pilot, cond, timeout=8.0):
    """Wait for a result instead of a fixed time: CI machines are slow."""
    for _ in range(int(timeout / 0.05)):
        if cond():
            return
        await pilot.pause(0.05)
    assert cond()


def test_app_on_paste_routes_to_hero_or_prompt_input():
    class _PasteApp(UIMixin, App):
        def __init__(self) -> None:
            super().__init__()
            self.in_chat_mode = False
            self.hero = AutoExpandingInput(id="hero-prompt-input")
            self.chat = AutoExpandingInput(id="prompt-input")

        def compose(self) -> ComposeResult:
            yield self.hero
            yield self.chat

    async def _run() -> None:
        app = _PasteApp()
        async with app.run_test(size=(80, 24)) as pilot:
            # Blur focus away (simulating Windows Terminal "Paste anyway" dialog blip)
            app.set_focus(None)
            app.hero._read_os_clipboard = lambda: ([], "line1\nline2\nline3\nline4\nline5")
            app.on_paste(events.Paste("line1\nline2\nline3\nline4\nline5"))
            await _until(pilot, lambda: "[pasted 5 lines]" in app.hero.text)
            assert app.focused is app.hero

            app.in_chat_mode = True
            app.set_focus(None)
            app.chat._read_os_clipboard = lambda: ([], "a\nb\nc\nd")
            app.on_paste(events.Paste("a\nb\nc\nd"))
            await _until(pilot, lambda: "[pasted 4 lines]" in app.chat.text)
            assert app.focused is app.chat

    asyncio.run(_run())


def test_flush_paste_chunks_normalizes_crlf_and_dedups_trailing_chunk():
    inp = AutoExpandingInput()
    inserted: list[str] = []
    inp._handle_pasted_payload = lambda pasted, files=None: inserted.append(pasted) or True
    full_clip = "line one\r\nline two\r\nline three\r\n" + ("x" * 6000)
    inp._read_os_clipboard = lambda: ([], full_clip)

    # Simulate truncated first chunk with LF
    inp._paste_coalesce_buf = ["line one\nline two\nline three\n"]
    inp._flush_paste_chunks()
    assert len(inserted) == 1
    assert inserted[0] == full_clip

    # Simulate trailing duplicate chunk arriving shortly after within 0.5s
    inp._paste_coalesce_buf = ["line two\nline three\n" + ("x" * 500)]
    inp._flush_paste_chunks()
    assert len(inserted) == 1


def test_extract_live_tool_stream_unescapes_html_and_card_dedups_epoch():
    class _Host(SessionsMixin):
        workdir = "E:/CMDAI CODE"

    host = _Host()
    name, tgt, _body, _off = host._extract_live_tool_stream(
        '<tool:command cmd="start.bat 5198 &amp; timeout /t 12 &gt;nul">',
        want_offset=True,
    )
    assert name == "command"
    assert tgt == "start.bat 5198 & timeout /t 12 >nul"

    card = AssistantTurnCard("test-model")
    # Simulate tool starting
    blk = card.add_tool("command", "start.bat 5198 & timeout /t 12 >nul")
    epoch_after_start = card._tool_gen_epoch
    assert epoch_after_start >= 1

    # Late queued ui_bus call with older epoch must be ignored
    card.set_generating_tool(
        "command",
        "start.bat 5198 &amp; timeout /t 12 &gt;nul",
        "",
        gen_epoch=epoch_after_start - 1,
    )
    assert card.generating_tool_name == ""

    # Even without gen_epoch, matching running ToolBlock prevents duplicate
    card.set_generating_tool("command", "start.bat 5198 &amp; timeout /t 12 &gt;nul", "")
    assert card.generating_tool_name == ""

    # Adding same tool again with HTML entities deduplicates onto existing block
    blk2 = card.add_tool("command", "start.bat 5198 &amp; timeout /t 12 &gt;nul")
    assert blk2 is blk
    assert len(card.tool_blocks) == 1


def test_reset_context_meter_after_compaction_ignores_old_cards():
    class _CompactMeterApp(UIMixin, App):
        CSS = SWIFT_CSS

        def __init__(self) -> None:
            super().__init__()
            self.workdir = "E:/CMDAI CODE"
            self.system_prompt = "sys"
            self.pinned_files = {}
            self.messages = [{"role": "user", "content": "hi"}]
            self.stats = {"tokens_in": 0, "tokens_out": 0}
            self.is_generating = True
            self.settings = SimpleNamespace(config={"ui": {}, "session": {}})
            self.old_card = AssistantTurnCard("test-model")
            self._current_assistant_card = self.old_card
            self.bar = BottomStatusBar(workdir=self.workdir, id="bottom-status-bar")

        def _dynamic_limit(self, prefer=None) -> int:
            return 128000

        def compose(self) -> ComposeResult:
            with VerticalScroll(id="chat-scroll"):
                yield self.old_card
            yield self.bar

    async def _run() -> None:
        app = _CompactMeterApp()
        async with app.run_test(size=(80, 24)) as pilot:
            app.old_card.preload_tool_code("write", "big.txt", "a" * 40000)
            blk = app.old_card.add_tool("write", "big.txt")
            app.old_card.finish_tool({"success": True, "path": "big.txt"})
            assert getattr(blk, "_token_chars", 0) >= 40000
            app._update_bottom_token_bar(force=True)
            await pilot.pause()
            before_reset = app.bar.current_tokens
            assert before_reset >= 10000

            # Now compact messages & reset context meter
            app.messages = [
                {"role": "user", "content": "summary goal"},
                {"role": "assistant", "content": "short handoff"},
            ]
            app._reset_context_meter_after_compaction()
            await pilot.pause()
            assert app.bar.current_tokens < 100

    asyncio.run(_run())


def test_summarization_payload_and_threshold():
    assert COMPACTION_THRESHOLD == 0.85
    assert should_summarize(85000, 100000) is True
    assert should_summarize(84999, 100000) is False

    mm_msg = {
        "role": "user",
        "content": [
            {"type": "text", "text": "Inspect this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
        ],
    }
    pruned_mm = prune_message_for_summarization(mm_msg)
    assert pruned_mm["role"] == "user"
    assert "Inspect this" in pruned_mm["content"]
    assert "[image]" in pruned_mm["content"]

    tool_msg = {"role": "tool", "content": "file contents", "tool_calls": [{"id": "1"}]}
    pruned_tool = prune_message_for_summarization(tool_msg)
    assert pruned_tool["role"] == "user"
    assert "[Tool result]" in pruned_tool["content"]
    assert "tool_calls" not in pruned_tool

    payload = build_summarization_payload([mm_msg, tool_msg], max_budget_tokens=4000)
    assert payload[0]["role"] == "system"
    assert all(m.get("role") != "tool" for m in payload)


def test_subagent_chat_needs_loading_overlay_for_regular_and_team(tmp_path):
    jsonl = tmp_path / "stream.jsonl"
    jsonl.write_text('{"kind": "text_delta"}\n', encoding="utf-8")

    # Team agent (file-backed jsonl)
    m_team = SubagentChatModal(
        role="Worker",
        goal="Inspect",
        system_prompt="You are Worker",
        agents=[{"role": "Worker", "stream_jsonl_path": str(jsonl), "status": "completed"}],
    )
    assert m_team._needs_loading_overlay() is True

    # Regular (non-team) running agent with no events yet
    m_reg_run = SubagentChatModal(
        role="Researcher",
        goal="Research",
        system_prompt="You are Researcher",
        agents=[{"role": "Researcher", "status": "running", "events": [], "history": []}],
    )
    assert m_reg_run._needs_loading_overlay() is True

    # Regular (non-team) finished agent with in-memory SubagentStream
    m_reg_stream = SubagentChatModal(
        role="Researcher",
        goal="Research",
        system_prompt="You are Researcher",
        agents=[{
            "role": "Researcher",
            "status": "completed",
            "stream": SimpleNamespace(events=[SimpleNamespace(kind="text_delta")]),
        }],
    )
    assert m_reg_stream._needs_loading_overlay() is True
