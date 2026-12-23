import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cmdai.core.settings import DEFAULT_CONFIG
from cmdai.core.updater import check_remote_commits_behind
from cmdai.tui.modals.update_settings import channel_to_branch, get_update_config


def test_update_channel_defaults_and_mapping():
    assert DEFAULT_CONFIG["updates"]["channel"] == "stable"
    assert channel_to_branch("stable") == "main"
    assert channel_to_branch("demo") == "demo"
    assert channel_to_branch("unknown") == "main"

    fake_settings = MagicMock()
    fake_settings.config = {"updates": {"channel": "demo"}}
    cfg = get_update_config(fake_settings)
    assert cfg["channel"] == "demo"


def test_check_remote_commits_behind_returns_count():
    fetch_ok = MagicMock(returncode=0, stdout="", stderr="")
    rev_ok = MagicMock(returncode=0, stdout="4\n", stderr="")
    with patch("cmdai.core.updater._run", side_effect=[fetch_ok, rev_ok]) as mock_run:
        behind = check_remote_commits_behind(".", branch="demo")
    assert behind == 4
    assert mock_run.call_count == 2


def test_settings_modal_has_consolidated_update_items():
    from cmdai.tui.modals.settings import SettingsModal

    fake_settings = MagicMock()
    fake_settings.config = {"updates": {"channel": "stable", "check_on_start": True}}

    modal = SettingsModal.__new__(SettingsModal)
    modal.settings = fake_settings
    modal._perm_mode = "auto"
    catalog = modal._build_catalog()
    update_items = [it for it in catalog if it.get("group") == "Updates"]
    ids = [it["id"] for it in update_items]
    assert all(it["tab"] == "system" for it in update_items)
    assert ids == [
        "sys_update_channel",
        "sys_update_auto",
        "sys_update_check_now",
        "sys_update_run",
    ]


def test_startup_check_runs_on_every_launch():
    """The check is unconditional - no interval, no "last check", no switch."""
    from cmdai.tui.modals.update_settings import is_check_due

    now = 1_000_000.0
    assert is_check_due({}, now=now) is True
    # legacy keys from an older config.json must not disable it either
    assert is_check_due({"check_on_start": False, "interval_hours": 24,
                         "last_check": now - 1}, now=now) is True


def test_updatesettings_command_is_gone():
    import os

    from cmdai.tui.modals import help as help_mod

    assert "/updatesettings" not in help_mod.COMMANDS_DOC
    assert help_mod.visible_commands_doc().get("/updatesettings") is None

    mixin = os.path.join(os.path.dirname(help_mod.__file__), "..", "app_parts",
                         "commands_mixin.py")
    with open(mixin, encoding="utf-8") as f:
        src = f.read()
    assert "/updatesettings" not in src
    assert "_cmd_update_settings" not in src


def test_auto_update_row_exists_and_toggles():
    from cmdai.tui.modals.settings import SettingsModal

    fake = MagicMock()
    fake.config = {"updates": {"auto_update": False}}
    modal = SettingsModal.__new__(SettingsModal)
    modal.settings = fake
    modal._perm_mode = "auto"
    catalog = modal._build_catalog()
    row = next(it for it in catalog if it["id"] == "sys_update_auto")
    assert row["kind"] == "bool"
    row["act"](1)
    assert fake.config["updates"]["auto_update"] is True


def test_hero_version_markup_shows_channel_and_badge():
    from cmdai.tui.app import CMDAICodeTUI

    app = CMDAICodeTUI.__new__(CMDAICodeTUI)
    app.settings = MagicMock()
    app.settings.config = {"updates": {"channel": "demo"}}
    app._pending_update_badge = "↑ 3 updates"

    markup = app._format_hero_version_markup("v1.0.0")
    assert "v1.0.0" in markup
    assert "demo" in markup
    assert "↑ 3 updates" in markup
