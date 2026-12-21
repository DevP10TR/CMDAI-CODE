import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cmdai.core import components as comps


# ── channel -> branch mapping, per component ────────────────────────────────


def test_cli_channel_branches():
    assert comps.channel_to_branch("stable", "cli") == "main"
    assert comps.channel_to_branch("demo", "cli") == "demo"


def test_web_ui_uses_single_dedicated_branch():
    # The web UI lives on one branch holding only the web code - no channel split.
    assert comps.channel_to_branch("stable", "web_ui") == "web"
    assert comps.channel_to_branch("demo", "web_ui") == "web"
    # ...and that branch is separate from the CLI's branches
    assert comps.channel_to_branch("stable", "cli") != "web"


def test_normalize_channel_accepts_aliases():
    assert comps.normalize_channel("DEMO") == "demo"
    assert comps.normalize_channel("beta") == "stable"
    assert comps.normalize_channel("") == "stable"
    assert comps.normalize_channel(None) == "stable"


def test_component_name_aliases():
    assert comps.resolve_component_name("web") == "web_ui"
    assert comps.resolve_component_name("webui") == "web_ui"
    assert comps.resolve_component_name("cli") == "cli"
    assert comps.resolve_component_name("nope") is None


# ── per-component channels stored independently ─────────────────────────────


def test_channels_are_read_independently():
    fake = MagicMock()
    fake.config = {
        "updates": {"channel": "demo"},
        "components": {"web_ui": {"channel": "stable"}},
    }
    assert comps.component_channel(fake, "cli") == "demo"
    assert comps.component_channel(fake, "web_ui") == "stable"


def test_saving_one_channel_leaves_the_other_alone():
    fake = MagicMock()
    fake.config = {
        "updates": {"channel": "stable"},
        "components": {"web_ui": {"channel": "stable"}},
    }
    comps.save_component_channel(fake, "web_ui", "demo")
    assert fake.config["components"]["web_ui"]["channel"] == "demo"
    assert fake.config["updates"]["channel"] == "stable"


# ── install only when missing ───────────────────────────────────────────────


def test_cli_is_installed_when_marker_exists(tmp_path):
    (tmp_path / "cmdai.py").write_text("# marker", encoding="utf-8")
    assert comps.get_component("cli").is_installed(str(tmp_path)) is True


def test_web_ui_is_not_installed_without_binary(tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "Cargo.toml").write_text("[package]", encoding="utf-8")
    assert comps.get_component("web_ui").is_installed(str(tmp_path)) is False


def test_web_ui_installed_when_binary_present(tmp_path):
    rel = tmp_path / "web" / "target" / "release"
    rel.mkdir(parents=True)
    exe = "cmdai-web.exe" if sys.platform == "win32" else "cmdai-web"
    (rel / exe).write_bytes(b"binary")
    assert comps.get_component("web_ui").is_installed(str(tmp_path)) is True


def test_ensure_installed_does_nothing_when_present(tmp_path):
    rel = tmp_path / "web" / "target" / "release"
    rel.mkdir(parents=True)
    exe = "cmdai-web.exe" if sys.platform == "win32" else "cmdai-web"
    (rel / exe).write_bytes(b"binary")
    with patch.object(comps, "_run_cargo_build") as build:
        ok, detail = comps.ensure_installed("web_ui", str(tmp_path))
    assert ok is True
    assert detail == "already installed"
    build.assert_not_called()


def test_ensure_installed_builds_only_when_missing(tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "Cargo.toml").write_text("[package]", encoding="utf-8")
    with patch.object(comps, "_run_cargo_build", return_value=(True, "")) as build:
        ok, _detail = comps.ensure_installed("web_ui", str(tmp_path))
    assert ok is True
    build.assert_called_once()


# ── plan: install vs update vs skip ─────────────────────────────────────────


def test_plan_marks_missing_component_as_install(tmp_path):
    (tmp_path / "cmdai.py").write_text("# marker", encoding="utf-8")
    plan = comps.plan_actions(str(tmp_path), {"cli": "stable", "web_ui": "demo"})
    by_name = {p["component"]: p for p in plan}
    assert by_name["web_ui"]["action"] == "install"
    assert by_name["web_ui"]["branch"] == "web"


def test_plan_skips_component_with_no_changes(tmp_path):
    (tmp_path / "cmdai.py").write_text("# marker", encoding="utf-8")
    rel = tmp_path / "web" / "target" / "release"
    rel.mkdir(parents=True)
    exe = "cmdai-web.exe" if sys.platform == "win32" else "cmdai-web"
    (rel / exe).write_bytes(b"binary")
    with patch.object(comps, "needs_update", return_value=(False, 0)):
        plan = comps.plan_actions(str(tmp_path), {"cli": "stable", "web_ui": "stable"})
    assert all(p["action"] == "skip" for p in plan)


# ── /settings exposes the Web UI group ──────────────────────────────────────


def test_settings_catalog_has_web_ui_group():
    from cmdai.tui.modals.settings import SettingsModal

    modal = SettingsModal.__new__(SettingsModal)
    modal.settings = MagicMock()
    modal.settings.config = {
        "updates": {"channel": "stable"},
        "components": {"web_ui": {"channel": "demo"}},
    }
    modal._perm_mode = "auto"
    catalog = modal._build_catalog()
    web_ids = [it["id"] for it in catalog if it.get("group") == "Web UI"]
    assert web_ids == [
        "sys_web_ui_channel",
        "sys_web_ui_status",
        "sys_web_ui_install",
    ]
    assert all(it["tab"] == "system" for it in catalog if it.get("group") == "Web UI")


def test_updates_group_has_all_rows():
    from cmdai.tui.modals.settings import SettingsModal

    modal = SettingsModal.__new__(SettingsModal)
    modal.settings = MagicMock()
    modal.settings.config = {"updates": {"channel": "stable"}}
    modal._perm_mode = "auto"
    catalog = modal._build_catalog()
    ids = [it["id"] for it in catalog if it.get("group") == "Updates"]
    assert ids == [
        "sys_update_channel",
        "sys_update_auto",
        "sys_update_check_now",
        "sys_update_run",
    ]