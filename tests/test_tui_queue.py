"""Queue bar parity and delivery guards."""

import asyncio
from typing import List

from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.widgets import Static

from cmdai.tui.app import CMDAICodeTUI
from cmdai.tui.app_parts.ui_mixin import UIMixin
from cmdai.tui.styles import SWIFT_CSS
from cmdai.tui.widgets.input_box import ApprovalBar, QueueBar
from cmdai.tui.widgets.todo_bar import TodoPreviewBar


class _DockApp(App):
    CSS = SWIFT_CSS + """
    #cmd-hints { display: none; }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="input-card"):
            yield TodoPreviewBar(id="todo-preview-bar")
            yield ApprovalBar(id="approval-bar")
            yield QueueBar(id="queue-bar")
        yield Static("", id="cmd-hints")


def test_queue_bar_matches_approval_bar_geometry():
    async def _run() -> None:
        app = _DockApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            approval = app.query_one("#approval-bar", ApprovalBar)
            queue = app.query_one("#queue-bar", QueueBar)
            approval.show_request({
                "action": "edit",
                "path": "habits.bat",
                "file_count": 1,
                "files": ["habits.bat"],
                "lines_added": 11,
                "lines_deleted": 0,
            })
            queue.update_queue(["nie dziala ten bat"])
            await pilot.pause()

            assert approval.region.height == queue.region.height == 2
            for selector in ("#queue-btn-send", "#queue-btn-edit", "#queue-btn-remove"):
                button = app.query_one(selector)
                assert button.region.height == 1
                assert button.region.width >= 9
            label = queue.label_widget.render().plain
            assert "waiting for turn" in label
            assert "click to edit" in label

    asyncio.run(_run())


def test_queue_stays_visible_with_approval_bar():
    class _VisibilityApp(_DockApp):
        _sync_dock_bar_visibility = UIMixin._sync_dock_bar_visibility

        def _get_prompt_queue(self):
            return ["queued prompt"]

    async def _run() -> None:
        app = _VisibilityApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            approval = app.query_one("#approval-bar", ApprovalBar)
            queue = app.query_one("#queue-bar", QueueBar)
            approval.show_request({"action": "edit", "path": "x.py"})
            queue.update_queue(["queued prompt"])
            app._sync_dock_bar_visibility()
            await pilot.pause()
            assert approval.styles.display == "block"
            assert queue.styles.display == "block"

    asyncio.run(_run())


class _FakeQueueApp:
    _drain_prompt_queue = CMDAICodeTUI._drain_prompt_queue
    _get_prompt_queue = CMDAICodeTUI._get_prompt_queue
    _is_command_prompt = staticmethod(CMDAICodeTUI._is_command_prompt)

    def __init__(self, prompt: str, starts: bool = True) -> None:
        self.current_session_id = "s1"
        self.is_generating = False
        self._post_turn_approval_active = True
        self._pending_approval_evt = None
        self._compacting = False
        self.starts = starts
        self.submitted: List[str] = []
        self.feedback: List[str] = []
        self._prompt_queues = {"s1": [prompt]}

    def _handle_submit(self, prompt: str, from_hero: bool = False) -> None:
        self.submitted.append(prompt)
        if self.starts:
            self.is_generating = True

    def _refresh_queue_bar(self) -> None:
        pass

    def _feedback(self, text: str, title: str = "", severity: str = "") -> None:
        self.feedback.append(text)


def test_drain_sends_with_post_turn_approval_open():
    fake = _FakeQueueApp("hello queue")
    assert fake._drain_prompt_queue("s1") is True
    assert fake.submitted == ["hello queue"]
    assert fake._get_prompt_queue("s1") == []
    # The approval bar/state is intentionally untouched.
    assert fake._post_turn_approval_active is True


def test_drain_keeps_prompt_when_submit_does_not_start():
    fake = _FakeQueueApp("blocked", starts=False)
    assert fake._drain_prompt_queue("s1") is False
    assert fake.submitted == ["blocked"]
    assert fake._get_prompt_queue("s1") == ["blocked"]
    assert fake.feedback


def test_command_prefix_detection():
    assert CMDAICodeTUI._is_command_prompt("/help")
    assert CMDAICodeTUI._is_command_prompt("!pytest -q")
    assert not CMDAICodeTUI._is_command_prompt("normal prompt")
