import asyncio
import os
from pathlib import Path

from textual.app import App, ComposeResult
from textual.widgets import OptionList

from cmdai.core.sessions import SessionManager
from cmdai.tui.modals.sessions import SessionsModal


def test_session_manager_respects_isolated_dir(tmp_path, monkeypatch):
    iso_dir = tmp_path / "iso_sessions"
    monkeypatch.setenv("CMDAI_SESSIONS_DIR", str(iso_dir))

    sm = SessionManager(project_dir=str(tmp_path))
    assert sm._isolated_dir is True
    assert Path(sm.conversations_dir) == iso_dir.resolve()

    sid = "session_isolated_test_1"
    ok = sm.save_session(
        session_id=sid,
        messages=[{"role": "user", "content": "Hello isolated world"}],
        model_id="test-model",
        workdir=str(tmp_path),
    )
    assert ok is True
    assert (iso_dir / f"{sid}.json").is_file()

    mirror = Path(os.path.expanduser("~")) / ".cmdai" / "sessions" / f"{sid}.json"
    assert not mirror.exists()

    listed = sm.list_sessions(current_dir=str(tmp_path))
    assert [s["id"] for s in listed] == [sid]


def test_sessions_modal_keeps_top_day_header_visible(tmp_path, monkeypatch):
    iso_dir = tmp_path / "modal_sessions"
    monkeypatch.setenv("CMDAI_SESSIONS_DIR", str(iso_dir))

    sm = SessionManager(project_dir=str(tmp_path))
    for idx in range(5):
        sm.save_session(
            session_id=f"session_179691600{idx}",
            messages=[{"role": "user", "content": f"Prompt number {idx}"}],
            model_id="test-model",
            workdir=str(tmp_path),
        )

    class _HostApp(App):
        def compose(self) -> ComposeResult:
            return []

    async def _run():
        app = _HostApp()
        async with app.run_test(size=(100, 30)) as pilot:
            modal = SessionsModal(workdir=str(tmp_path))
            app.push_screen(modal)
            await pilot.pause()

            ol = modal.query_one("#modal-list", OptionList)
            assert ol.scroll_y == 0
            assert ol.highlighted == 1

            await pilot.press("down")
            await pilot.pause()
            assert ol.highlighted == 2

            await pilot.press("up")
            await pilot.pause()
            assert ol.highlighted == 1
            assert ol.scroll_y == 0

    asyncio.run(_run())
