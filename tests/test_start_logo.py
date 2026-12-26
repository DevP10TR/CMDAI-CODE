import asyncio
import json

from fastapi.testclient import TestClient

from rich.text import Text

from cmdai.core.branding import START_LOGOS, get_start_logo
from cmdai.core.settings import SettingsManager
from cmdai.desktop_bridge.server import create_app
from cmdai.tui.app import CMDAICodeTUI
from cmdai.tui.modals.settings import SettingsModal


def test_every_logo_fits_above_the_input():
    for style in START_LOGOS:
        for width, height in ((120, 30), (120, 60), (70, 24), (60, 16)):
            logo, rows = get_start_logo(style, width, height)
            lines = Text.from_markup(logo).plain.split("\n")
            assert rows == (len(lines) if logo else 0)
            assert rows <= height // 2 - 3
            assert len({len(line) for line in lines}) == 1 and len(lines[0]) <= width


def test_old_logo_settings_carry_over(tmp_path):
    cases = ({"hero_logo": "full"}, "classic"), ({"hero_logo": "hidden"}, "hidden"), ({"start_logo": "logo"}, "classic"), ({"start_logo": "hidden"}, "hidden")
    for ui, expected in cases:
        (tmp_path / "config.json").write_text(json.dumps({"ui": ui}), encoding="utf-8")
        assert SettingsManager(str(tmp_path)).config["ui"]["start_logo"] == expected


async def _walk_settings():
    app = CMDAICodeTUI()
    async with app.run_test(size=(100, 24)) as pilot:
        modal = SettingsModal()
        app.push_screen(modal)
        await pilot.pause(0.3)
        scroll = modal.query_one("#settings-scroll")
        steps = len(modal._visible_items) - 1
        for key in ["down"] * steps + ["up"] * steps:
            await pilot.press(key)
            await pilot.pause()
            assert scroll.region.contains_region(modal._row_widgets[modal.selected_idx].region)
        assert (modal.selected_idx, scroll.scroll_y) == (0, 0)


async def _command_list(height):
    app = CMDAICodeTUI()
    async with app.run_test(size=(120, height)) as pilot:
        await pilot.pause(0.3)
        await pilot.press("/")
        await pilot.pause(0.5)
        assert app.query_one("#hero-cmd-hints").region.height > 0
        assert app.query_one("#hero-input-box").region.bottom <= height


def test_command_list_fits_under_the_logo():
    for height in (24, 27, 30):
        asyncio.run(_command_list(height))


def test_settings_list_returns_to_its_first_heading():
    asyncio.run(_walk_settings())


def test_chat_image_serves_only_project_pictures(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "a b.png").write_bytes(b"\x89PNG")
    (project / "secret.txt").write_text("x")
    (tmp_path / "outside.png").write_bytes(b"\x89PNG")
    client = TestClient(create_app(workdir=project))
    status = lambda path: client.get("/api/image", params={"path": str(path)}).status_code
    assert status("a b.png") == status(project / "a b.png") == 200
    assert status("secret.txt") == status("missing.png") == 404
    assert status("../outside.png") == status(tmp_path / "outside.png") == 403
