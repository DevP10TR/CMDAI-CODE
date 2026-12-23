import asyncio
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from textual.app import App, ComposeResult
from textual.widgets._toast import ToastRack

from cmdai.tui.app_parts.ui_mixin import UIMixin
from cmdai.tui.modals.settings import SettingsModal
from cmdai.tui.styles import SWIFT_CSS


class _ToastTestApp(UIMixin, App):
    CSS = SWIFT_CSS

    def compose(self) -> ComposeResult:
        return []


def test_toast_rack_sizes_to_short_and_long_messages():
    async def _measure(msg: str, title: str = "Notice") -> tuple[str, int, int, int]:
        app = _ToastTestApp()
        async with app.run_test(size=(120, 35), notifications=True) as pilot:
            app.push_screen(SettingsModal())
            await pilot.pause()

            app.notify(msg, title=title)
            await pilot.pause(0.1)

            rack = app.screen.get_child_by_type(ToastRack)
            toast = rack.query_one("Toast")
            return (
                str(rack.styles.dock),
                toast.region.x,
                toast.region.y,
                toast.region.width,
            )

    async def _run() -> None:
        short_dock, short_x, short_y, short_w = await _measure("OK")
        assert short_dock == "right"
        assert 24 <= short_w <= 30
        assert short_x >= 88
        assert short_y == 0

        long_dock, long_x, long_y, long_w = await _measure(
            "Saved Orchestrator: Orchestrator 1 with a longer status message"
        )
        assert long_dock == "right"
        assert long_w > short_w
        assert long_w <= 56
        assert long_x >= 60
        assert long_y == 0

    asyncio.run(_run())
