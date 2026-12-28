import asyncio
import os
import sys
import threading
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from textual.app import App, ComposeResult
from textual.widgets import Static

from cmdai.core.keybinds import KEYBIND_SPECS
from cmdai.tui.app import CMDAICodeTUI
from cmdai.tui.styles import SWIFT_CSS
from cmdai.tui.widgets import AssistantTurnCard, ToolBlock, UserMessageCard
from cmdai.tui.widgets.input_box import AutoExpandingInput
from cmdai.tui.widgets.side_chat import SideChatPane
from cmdai.tui.widgets.user_card import style_user_prompt_text


class _SideHostApp(App):
    CSS = SWIFT_CSS

    def __init__(self, workdir: str = ""):
        super().__init__()
        self.workdir = workdir
        self.current_provider = "openai"
        self.current_model_id = "gpt-test"
        self.thinking_level = "medium"
        self.messages = []
        self._pending_user_images = []

    def compose(self) -> ComposeResult:
        yield AutoExpandingInput(id="prompt-input")
        yield SideChatPane(id="side-chat-pane")


def test_alt_s_binding_and_side_chat_hides_scrollbar():
    keys = [b.key for b in CMDAICodeTUI.BINDINGS]
    assert "ctrl+backslash" in keys
    assert "alt+s" in keys
    spec = next((s for s in KEYBIND_SPECS if s["id"] == "toggle_side_chat"), None)
    assert spec is not None
    assert spec["default"] == "ctrl+backslash"
    assert "scrollbar-size: 0 0;" in SWIFT_CSS


def test_side_chat_meta_esc_cancel_tokens_and_at_files(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text("secret-side-note", encoding="utf-8")

    async def _run() -> None:
        app = _SideHostApp(workdir=str(tmp_path))
        async with app.run_test(size=(120, 35)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            pane.styles.display = "block"
            pane.refresh_meta()
            await pilot.pause()

            meta_left = str(pane.query_one("#side-meta-left", Static).render())
            meta_think = str(pane.query_one("#side-meta-thinking", Static).render())
            meta_mic = str(pane.query_one("#side-meta-mic", Static).render())
            bottom_info = str(pane.query_one("#side-bottom-info", Static).render())
            assert "⌬" in meta_left
            assert "gpt" in meta_left.lower()
            assert "medium" in meta_think
            assert "voice" in meta_mic.lower()
            assert "%" in bottom_info
            assert tmp_path.name in bottom_info

            # Mode name must NOT be shown in side chat meta bar
            combined = (meta_left + " " + meta_think + " " + meta_mic).lower()
            assert "plan" not in combined
            assert "ask" not in combined

            started = threading.Event()
            release = threading.Event()
            captured_msgs = []

            def _fake_stream(provider_id, model_id, messages, **kwargs):
                captured_msgs.extend(messages)
                started.set()
                release.wait(timeout=2.0)
                on_token = kwargs.get("on_token")
                if on_token:
                    on_token("Side reply")
                return ("Side reply", "")

            app._pending_user_images = [str(tmp_path / "img.png")]
            with patch("cmdai.core.providers.stream_chat_completion", side_effect=_fake_stream):
                side_inp = pane.query_one("#side-prompt-input", AutoExpandingInput)
                side_inp.post_message(AutoExpandingInput.Submitted(side_inp, "Check @notes.txt"))
                await pilot.pause(0.15)
                assert started.is_set()

                # While generating: esc: cancel is shown under input
                cancel_txt = str(pane.query_one("#side-meta-right", Static).render())
                assert "esc: cancel" in cancel_txt.lower()

                release.set()
                await pilot.pause(0.25)

            # After completion: esc: cancel is cleared
            assert str(pane.query_one("#side-meta-right", Static).render()).strip() == ""
            assert app.messages == []
            assert "secret-side-note" in captured_msgs[0]["content"]
            assert captured_msgs[1].get("images") == [str(tmp_path / "img.png")]

            scroll = pane.query_one("#side-chat-scroll")
            assert len(list(scroll.query(UserMessageCard))) == 1
            assert len(list(scroll.query(AssistantTurnCard))) == 1

    asyncio.run(_run())


def test_side_chat_open_close_with_toggle_and_escape():
    async def _run() -> None:
        app = CMDAICodeTUI()
        async with app.run_test(size=(120, 35)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            assert pane.styles.display == "none"

            app.action_toggle_side_chat()
            await pilot.pause()
            assert pane.styles.display == "block"
            assert app.focused is app.query_one("#side-prompt-input")

            app.action_handle_escape()
            await pilot.pause()
            assert pane.styles.display == "none"
            assert app.focused is app.query_one("#prompt-input")

            app._cmd_side("")
            await pilot.pause()
            assert pane.styles.display == "block"
            app.action_toggle_side_chat()
            await pilot.pause()
            assert pane.styles.display == "none"

    asyncio.run(_run())


def test_side_chat_double_esc_revert_and_voice_target():
    async def _until(pilot, cond) -> None:
        for _ in range(200):
            if cond():
                return
            await pilot.pause(0.05)
        raise AssertionError("condition not reached")

    async def _run() -> None:
        app = CMDAICodeTUI()
        async with app.run_test(size=(120, 35)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            app.open_side_chat()
            await pilot.pause()

            # Voice target routes to Side Chat when clicked or focused
            app._voice_target_input_id = "side-prompt-input"
            assert app._active_voice_input() is app.query_one("#side-prompt-input")

            # Typing '@' triggers #side-cmd-hints via shared UIMixin handler
            side_inp = app.query_one("#side-prompt-input", AutoExpandingInput)
            side_inp.focus()
            await pilot.press("@")
            await _until(pilot, lambda: app.query_one("#side-cmd-hints").styles.display == "block")

            # 2x Esc cancel logic
            pane._is_generating = True
            assert pane.handle_escape() is True
            assert pane._is_generating is True  # first Esc only arms
            assert pane.handle_escape() is True
            assert pane._is_generating is False  # second Esc aborts
            assert pane.handle_escape() is False  # idle returns False to close pane

            # Revert trims side chat history/cards without touching main app.messages
            main_msgs_before = list(app.messages)
            with patch("cmdai.core.providers.stream_chat_completion", return_value=("Reply 1", "")):
                pane.submit_prompt("Prompt 1")
                await _until(pilot, lambda: not pane._is_generating and len(pane._turn_cards) == 1)
            with patch("cmdai.core.providers.stream_chat_completion", return_value=("Reply 2", "")):
                pane.submit_prompt("Prompt 2")
                await _until(pilot, lambda: not pane._is_generating and len(pane._turn_cards) == 2)
            assert len(pane._turn_cards) == 2
            reverted = pane.revert_to_turn(1)
            await pilot.pause()
            assert reverted == "Prompt 2"
            assert len(pane._turn_cards) == 1
            assert side_inp.text == "Prompt 2"
            assert app.messages == main_msgs_before

    asyncio.run(_run())


def test_side_chat_readonly_tool_loop_blocks_writes_and_sees_main_context(tmp_path):
    (tmp_path / "notes.txt").write_text("alpha-beta-gamma", encoding="utf-8")

    async def _run() -> None:
        app = _SideHostApp(workdir=str(tmp_path))
        app.messages = [
            {"role": "user", "content": "Working on main feature XYZ"},
            {"role": "assistant", "content": "Main assistant updated foo.py"},
        ]
        app._last_modified_files = ["foo.py"]
        async with app.run_test(size=(120, 35)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            pane.styles.display = "block"
            await pilot.pause()

            seen_calls = []

            def _fake_stream(provider_id, model_id, messages, **kwargs):
                seen_calls.append(list(messages))
                if len(seen_calls) == 1:
                    # Step 1: interleaved commentary + read-only tool + blocked write tool
                    return (
                        'Checking notes first...\n'
                        '<tool:read path="notes.txt" />\n'
                        'Checking second step...\n'
                        '<tool:write path="hack.txt" content="nope" />',
                        "",
                    )
                return ("Read notes: alpha-beta-gamma", "")

            with patch("cmdai.core.providers.stream_chat_completion", side_effect=_fake_stream):
                pane.submit_prompt("Inspect notes.txt")
                await pilot.pause(0.35)

            assert len(seen_calls) == 2
            sys_msg = seen_calls[0][0]["content"]
            assert "MODE: SIDE CHAT" in sys_msg
            assert "MAIN CHAT CONTEXT" in sys_msg
            assert "Working on main feature XYZ" in sys_msg
            assert "foo.py" in sys_msg

            # Step 2 received both read output and blocked-write error
            tool_resp_msg = seen_calls[1][-1]["content"]
            assert "alpha-beta-gamma" in tool_resp_msg
            assert "disabled in Side Chat" in tool_resp_msg
            assert not (tmp_path / "hack.txt").exists()

            # Read tool rendered as ToolBlock in side chat with interleaved commentary; main app.messages untouched
            scroll = pane.query_one("#side-chat-scroll")
            assert len(list(scroll.query(ToolBlock))) == 1
            asst_card = list(scroll.query(AssistantTurnCard))[0]
            flow_children = list(asst_card.flow_container.children)
            tool_idx = next(i for i, c in enumerate(flow_children) if isinstance(c, ToolBlock))
            assert tool_idx >= 1  # commentary before tool came first
            assert pane._messages[-1]["content"] == "Read notes: alpha-beta-gamma"
            assert len(app.messages) == 2
            # Token counter includes full request context (system prompt + tool output), not just 5
            assert pane._estimate_tokens() > 100

    asyncio.run(_run())


def test_side_chat_at_side_mention_and_thinking_modal_click():
    async def _run() -> None:
        app = CMDAICodeTUI()
        async with app.run_test(size=(120, 35)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            app.open_side_chat()
            await pilot.pause()

            # Main chat '#' suggests #side even when Side Chat is empty
            main_inp = app.query_one("#prompt-input", AutoExpandingInput)
            main_inp.text = "#"
            app._refresh_command_hints(main_inp)
            assert app._hint_matches == ["#side"]

            pane._messages = [
                {"role": "user", "content": "Compare A vs B"},
                {"role": "assistant", "content": "Option A is safer."},
            ]
            ctx = pane.format_transcript_for_main()
            assert "<side_chat_context>" in ctx
            assert "Option A is safer." in ctx

            # Main chat #si suggests #side; @si does NOT suggest @side; side chat #si does not
            main_inp.text = "#si"
            app._refresh_command_hints(main_inp)
            assert app._hint_matches == ["#side"]

            main_inp.text = "@si"
            app._refresh_command_hints(main_inp)
            assert "@side" not in app._hint_matches

            side_inp = app.query_one("#side-prompt-input", AutoExpandingInput)
            side_inp.text = "#si"
            app._refresh_command_hints(side_inp)
            assert "#side" not in app._hint_matches

            # Submitting "Apply #side" in main chat injects <side_chat_context> into model prompt
            with patch.object(app, "start_generation") as mock_gen:
                app._handle_submit("Apply #side", from_hero=False)
                await pilot.pause()

            mock_gen.assert_called_once()
            gen_arg = mock_gen.call_args[0][0]
            assert "<side_chat_context>" in gen_arg
            assert "Option A is safer." in gen_arg
            assert "<side_chat_context>" in app.messages[-1]["content"]
            # Visible UserMessageCard stays clean
            u_cards = list(app.query_one("#chat-scroll").query(UserMessageCard))
            assert u_cards[-1].prompt == "Apply #side"

            # Live in-progress response from main chat is visible to Side Chat
            app.is_generating = True
            app._current_assistant_card = AssistantTurnCard("test-model", initial_text="Drafting fix...")
            live_ctx = pane._build_main_chat_context()
            assert "[ASSISTANT (in progress)]: Drafting fix..." in live_ctx

            # Clicking #side-meta-thinking opens ThinkingModal & changes ONLY Side Chat thinking level
            from types import SimpleNamespace
            from textual.events import Click

            orig_main_level = app.thinking_level
            fake_cap = SimpleNamespace(thinking=True, levels=["low", "medium", "high"], default_level="medium")

            def _fake_push(modal, cb=None):
                if cb:
                    cb("low")

            with patch.object(app, "_capability", return_value=fake_cap):
                with patch.object(app, "push_screen", side_effect=_fake_push) as mock_push:
                    th_widget = pane.query_one("#side-meta-thinking")
                    pane.on_click(Click(th_widget, 0, 0, 0, 0, 1, False, False, False))
                    mock_push.assert_called_once()
            assert pane.thinking_level == "low"
            assert app.thinking_level == orig_main_level

            # Voice indicator (including '■ stop' with #8b949e) highlights ONLY the active target chat
            app._voice_state = "recording"
            app._voice_target_input_id = "side-prompt-input"
            app._set_mic_label("[b #f85149]■[/] [#8b949e]stop[/]")
            side_mic_txt = str(app.query_one("#side-meta-mic", Static).render())
            main_mic_txt = str(app.query_one("#input-meta-mic", Static).render())
            assert "stop" in side_mic_txt.lower()
            assert "voice" in main_mic_txt.lower()
            assert "stop" not in main_mic_txt.lower()

    asyncio.run(_run())


def test_side_chat_synthesizes_final_answer_when_max_steps_end_with_tools(tmp_path):
    (tmp_path / "notes.txt").write_text("final-answer-fact", encoding="utf-8")

    async def _run() -> None:
        app = _SideHostApp(workdir=str(tmp_path))
        async with app.run_test(size=(120, 35)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            pane.styles.display = "block"
            await pilot.pause()

            def _always_tool_stream(provider_id, model_id, messages, **kwargs):
                if kwargs.get("tools") is None:
                    return ("Final synthesized answer", "")
                return ('Checking notes...\n<tool:read path="notes.txt" />', "")

            with patch("cmdai.core.providers.stream_chat_completion", side_effect=_always_tool_stream):
                pane.submit_prompt("What is in notes.txt?")
                for _ in range(30):
                    await pilot.pause(0.1)
                    if not pane._is_generating:
                        break

            assert pane._messages[-1]["content"] == "Final synthesized answer"
            scroll = pane.query_one("#side-chat-scroll")
            asst_card = list(scroll.query(AssistantTurnCard))[-1]
            flow_children = list(asst_card.flow_container.children)
            last_tool_idx = max(i for i, c in enumerate(flow_children) if isinstance(c, ToolBlock))
            assert last_tool_idx < len(flow_children) - 1
            assert getattr(flow_children[-1], "_raw_markdown", "") == "Final synthesized answer"

    asyncio.run(_run())


def test_side_chat_static_glyph_when_main_spins_and_unified_chip_style():
    sample = "Check @app.py #side [image 1] [pasted 10 lines]"
    styled = style_user_prompt_text(sample)
    chip_spans = [sp for sp in styled.spans if "58a6ff" in str(sp.style)]
    assert len(chip_spans) == 4
    for sp in chip_spans:
        assert "bold" in str(sp.style)
        assert sp.style.bgcolor is None

    async def _run() -> None:
        app = CMDAICodeTUI()
        async with app.run_test(size=(120, 35)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            app.open_side_chat()
            app.is_generating = True
            pane._is_generating = False
            pane.refresh_meta()
            await pilot.pause()

            left_txt = str(pane.query_one("#side-meta-left", Static).render())
            assert "⌬  " in left_txt

            card = UserMessageCard(sample, turn_id=0)
            await pane.query_one("#side-chat-scroll").mount(card)
            await pilot.pause()
            body_content = card._body.content
            assert len([sp for sp in body_content.spans if "58a6ff" in str(sp.style)]) == 4

            # Atomic Backspace deletes completed @file, #side, and [pasted ...] chips as one block
            side_inp = pane.query_one("#side-prompt-input", AutoExpandingInput)
            side_inp.focus()
            side_inp.text = "Check @app.py"
            side_inp.cursor_location = (0, len(side_inp.text))
            app._hint_matches = []
            await pilot.press("backspace")
            assert side_inp.text == "Check "

            side_inp.text = "Use #side"
            side_inp.cursor_location = (0, len(side_inp.text))
            await pilot.press("backspace")
            assert side_inp.text == "Use "

            side_inp.text = "See [pasted 10 lines]"
            side_inp.cursor_location = (0, len(side_inp.text))
            await pilot.press("backspace")
            assert side_inp.text == "See "

    asyncio.run(_run())


def test_side_chat_auto_scroll_pause_and_more_below():
    from textual import events
    from cmdai.tui.widgets.side_chat import SideChatScroll

    async def _run() -> None:
        app = _SideHostApp()
        async with app.run_test(size=(80, 24)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            pane.styles.display = "block"
            sc = pane.query_one("#side-chat-scroll", SideChatScroll)
            for i in range(15):
                sc.mount(UserMessageCard(f"Message {i}\nline2\nline3", turn_id=i))
            await pilot.pause()
            pane._scroll_end(force=True)
            await pilot.pause()

            # Simulate user scrolling up with mouse wheel
            sc.on_mouse_scroll_up(events.MouseScrollUp(sc, 5, 5, 0, False, False, False, False, False))
            await pilot.pause()
            assert pane._auto_scroll_enabled is False
            assert pane._follow_hint_visible is True
            jump_txt = str(pane.query_one("#side-jump-to-new", Static).render())
            assert "more below" in jump_txt.lower()

            saved_y = sc.scroll_y
            # Streaming scroll_end(force=False) must NOT yank user back to bottom
            pane._scroll_end(force=False)
            await pilot.pause()
            assert sc.scroll_y == saved_y

            # Clicking "more below" jumps to bottom and hides hint
            pane._scroll_to_end_if_enabled(force=True)
            await pilot.pause()
            assert pane._auto_scroll_enabled is True
            assert pane._follow_hint_visible is False

    asyncio.run(_run())


def test_side_chat_per_session_ram_isolation():
    async def _run() -> None:
        app = _SideHostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            pane = app.query_one("#side-chat-pane", SideChatPane)
            pane.styles.display = "block"
            pane.switch_session("sess_a")

            with patch(
                "cmdai.core.providers.stream_chat_completion",
                return_value=("Reply A", ""),
            ):
                pane.submit_prompt("Hello A")
                await pilot.pause(0.25)

            assert len(pane._messages) == 2
            assert len(pane._turn_cards) == 1

            # Switch to session B: must be completely empty
            pane.switch_session("sess_b")
            await pilot.pause()
            assert pane._messages == []
            assert pane._turn_cards == []
            assert len(list(pane.query_one("#side-chat-scroll").query(UserMessageCard))) == 0

            # Switch back to session A: restored from RAM
            pane.switch_session("sess_a")
            await pilot.pause()
            assert len(pane._messages) == 2
            assert len(pane._turn_cards) == 1
            assert len(list(pane.query_one("#side-chat-scroll").query(UserMessageCard))) == 1

    asyncio.run(_run())


def test_ask_modal_double_dismiss_does_not_raise_screen_stack_error():
    from cmdai.tui.modals.ask import AskModal

    async def _run() -> None:
        app = CMDAICodeTUI()
        results = []
        async with app.run_test(size=(100, 30)) as pilot:
            modal = AskModal(question="Proceed?", options=["Yes, proceed", "No, skip"])
            app.push_screen(modal, callback=lambda r: results.append(r))
            await pilot.pause()

            # Simulate double-dismiss (e.g. OptionSelected + Enter binding in same tick)
            modal._pick_index(0)
            modal._pick_index(0)
            modal.action_select_or_submit()
            await pilot.pause()

            assert results == ["Yes, proceed"]
            assert len(app.screen_stack) == 1
            # Defense-in-depth pop_screen on base screen must not raise
            assert app.pop_screen() is None

    asyncio.run(_run())
