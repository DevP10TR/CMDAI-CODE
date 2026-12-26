import asyncio
import time

from textual.app import App, ComposeResult

from cmdai.core.providers import _emit_native_tool_progress
from cmdai.tui.widgets.cards import AssistantTurnCard


def test_emit_native_tool_progress_flushes_new_idx_and_closing_json():
    events = []
    state = {}

    def cb3(name, args, idx):
        events.append((idx, name, args))

    # 1. New idx emits immediately
    _emit_native_tool_progress(cb3, state, 0, "read", '{"path": "E:\\Petra\\computer')
    # 2. Immediate follow-up without closing '}' is throttled
    _emit_native_tool_progress(cb3, state, 0, "read", '{"path": "E:\\Petra\\computer_use')
    # 3. Closing '}' flushes immediately even <80ms later
    _emit_native_tool_progress(cb3, state, 0, "read", '{"path": "E:\\Petra\\computer_use.py"}')
    # 4. New idx=1 emits immediately
    _emit_native_tool_progress(cb3, state, 1, "read", '{"path": "E:\\Petra\\safety.py"}')

    assert len(events) == 3
    assert events[0][0] == 0
    assert events[1] == (0, "read", '{"path": "E:\\Petra\\computer_use.py"}')
    assert events[2] == (1, "read", '{"path": "E:\\Petra\\safety.py"}')

    # Legacy 2-arg callback compatibility
    events2 = []
    _emit_native_tool_progress(lambda n, a: events2.append((n, a)), {}, 0, "read", "{}")
    assert events2 == [("read", "{}")]


def test_growing_path_on_same_call_idx_does_not_create_phantom_block():
    class _HostApp(App):
        def compose(self) -> ComposeResult:
            return []

    async def _run():
        app = _HostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            card = AssistantTurnCard(model_name="Test")
            await app.mount(card)
            await pilot.pause()

            card.set_generating_tool("read", r"E:\Petra\petra\tools\computer", "", call_idx=0)
            card.set_generating_tool("read", r"E:\Petra\petra\tools\computer_use.py", "", call_idx=0)
            await pilot.pause()

            # The row is there from the start and follows the growing path.
            assert [b.target for b in card.tool_blocks] == [r"E:\Petra\petra\tools\computer_use.py"]

            card.add_tool("read", r"E:\Petra\petra\tools\computer_use.py")
            await pilot.pause()
            assert len(card.tool_blocks) == 1
            assert card.tool_blocks[0].target == r"E:\Petra\petra\tools\computer_use.py"

    asyncio.run(_run())


def test_rapid_multi_tool_calls_do_not_duplicate_pre_tool_text():
    class _HostApp(App):
        def compose(self) -> ComposeResult:
            return []

    async def _run():
        app = _HostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            card = AssistantTurnCard(model_name="Test")
            await app.mount(card)
            await pilot.pause()

            intro = "Sprawdzę najważniejsze narzędzie (computer_use) oraz warstwę bezpieczeństwa."
            card.append_token(intro)
            await pilot.pause()
            assert len(card.body_widgets) == 1

            card.set_generating_tool("read", r"E:\Petra\petra\tools\computer_use.py", "", call_idx=0)
            card.set_generating_tool("read", r"E:\Petra\petra\safety.py", "", call_idx=1)
            card.set_generating_tool("read", r"E:\Petra\petra\runner.py", "", call_idx=2)
            await pilot.pause()

            # Every announced call has its row at once
            assert len(card.tool_blocks) == 3

            # Calling update_last_body after tools were materialized must update
            # the pre-tool body in place instead of appending a duplicate below tools.
            card.update_last_body(intro)
            await pilot.pause()
            assert len(card.body_widgets) == 1

            # Materialize idx 2 on execution start
            card.add_tool("read", r"E:\Petra\petra\runner.py", allow_concurrent=True)
            await pilot.pause()
            assert len(card.tool_blocks) == 3

    asyncio.run(_run())


def test_parallel_finish_tool_matches_exact_target_in_reverse_order():
    class _HostApp(App):
        def compose(self) -> ComposeResult:
            return []

    async def _run():
        app = _HostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            card = AssistantTurnCard(model_name="Test")
            await app.mount(card)
            await pilot.pause()

            b1 = card.add_tool("read", r"E:\Petra\petra\safety.py", allow_concurrent=True)
            b2 = card.add_tool("read", r"E:\Petra\petra\tools\computer_use.py", allow_concurrent=True)
            await pilot.pause()

            # Finish in reverse / out-of-order: safety.py first!
            card.finish_tool({"success": True, "total_lines": 208}, tool_name="read", target=r"E:\Petra\petra\safety.py")
            await pilot.pause()
            assert b1.tool_running is False
            assert b1.result_data.get("total_lines") == 208
            assert b2.tool_running is True

            card.finish_tool({"success": True, "total_lines": 120}, tool_name="read", target=r"E:\Petra\petra\tools\computer_use.py")
            await pilot.pause()
            assert b2.tool_running is False
            assert b2.result_data.get("total_lines") == 120

    asyncio.run(_run())


def test_update_content_and_append_text_block_update_pre_tool_in_place():
    class _HostApp(App):
        def compose(self) -> ComposeResult:
            return []

    async def _run():
        app = _HostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            card = AssistantTurnCard(model_name="Test")
            await app.mount(card)
            await pilot.pause()

            partial = "Plik istnieje; blokuje mnie nieużywany import. Naprawię oba miejsca skryptem"
            full = partial + "."

            card.append_token(partial)
            await pilot.pause()
            assert len(card.body_widgets) == 1

            card.add_tool("write", r"E:\Petra\scripts\_fix_stt.py")
            await pilot.pause()

            # Trailing period arriving via update_content, append_text_block, or update_last_body
            # must update the pre-tool Static in place rather than cloning below Write.
            card.update_content(full)
            card.append_text_block(full)
            card.update_last_body(full)
            await pilot.pause()

            assert len(card.body_widgets) == 1
            assert card._last_finalized_text == full

    asyncio.run(_run())
