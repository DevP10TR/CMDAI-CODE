import os
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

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
    marker = tmp_path / comps.get_component("automations").marker
    marker.parent.mkdir(parents=True)
    marker.write_text("")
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


def _git(cwd, *args):
    out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                         check=True, capture_output=True, text=True)
    return out.stdout.strip()


@pytest.fixture
def web_repo(tmp_path, monkeypatch):
    """A CLI checkout with the web UI installed from the `web` branch of its origin."""
    from cmdai.core import updater

    origin, app = tmp_path / "origin", tmp_path / "app"
    origin.mkdir()
    (origin / "cmdai.py").write_text("cli")
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "cli")
    _git(origin, "checkout", "-q", "--orphan", "web")
    _git(origin, "rm", "-rqf", ".")
    (origin / "web" / "ui").mkdir(parents=True)
    (origin / "web" / "ui" / "app.js").write_text("v1")
    (origin / "web" / "Cargo.toml").write_text("x")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "v1")
    _git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(app))
    comp = comps.get_component("web_ui")
    builds = []

    def build(*_a, **_k):
        builds.append((app / "web" / "ui" / "app.js").read_text())
        binary = app / comp.binary
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("exe")
        return True, ""

    monkeypatch.setattr(updater, "resolve_app_root", lambda root=None: str(app))
    monkeypatch.setattr(updater, "_ensure_safe_directory", lambda root: None)
    monkeypatch.setattr(comps, "_run_cargo_build", build)
    releases = MagicMock()
    releases.get_display_version.return_value = "v1"

    def update(**kw):
        offer = updater.check_update(str(app), releases_module=releases, **kw)
        return updater.run_update(str(app), releases_module=releases, offer=offer, **kw)

    def publish(text):
        (origin / "web" / "ui" / "app.js").write_text(text)
        _git(origin, "commit", "-qam", text)

    return SimpleNamespace(app=app, page=app / "web" / "ui" / "app.js", builds=builds, publish=publish,
                           update=update)


def test_update_skips_a_web_ui_that_is_not_installed(web_repo):
    result = web_repo.update()
    assert result.ok and result.web == "" and not (web_repo.app / "web").exists()
    assert comps.default_update_names(str(web_repo.app)) == ["cli"]


def test_update_refreshes_an_installed_web_ui(web_repo):
    assert comps.ensure_installed("web_ui", str(web_repo.app))[0]  # downloads the web code first
    assert comps.default_update_names(str(web_repo.app)) == ["cli", "web_ui"]
    assert web_repo.update().web == "" and web_repo.builds == ["v1"]  # nothing new, no rebuild
    web_repo.publish("v2")
    result = web_repo.update()
    assert result.ok and "Web UI updated" in result.summary
    assert web_repo.page.read_text() == "v2" and web_repo.builds == ["v1", "v2"]
    assert _git(web_repo.app, "diff", "--cached", "--name-only") == ""


def test_failed_web_build_is_retried_and_keeps_the_cli_update(web_repo, monkeypatch):
    comps.ensure_installed("web_ui", str(web_repo.app))
    build = comps._run_cargo_build
    web_repo.publish("v2")
    monkeypatch.setattr(comps, "_run_cargo_build", lambda *a, **k: (False, "no cargo"))
    result = web_repo.update()
    assert result.ok and result.web == "failed"
    assert not web_repo.update(components=["web_ui"]).ok
    monkeypatch.setattr(comps, "_run_cargo_build", build)
    assert web_repo.update().web == "updated" and web_repo.builds == ["v1", "v2"]


def test_web_update_never_replaces_local_edits(web_repo):
    comps.ensure_installed("web_ui", str(web_repo.app))
    (web_repo.app / "notes.txt").write_text("mine")
    web_repo.page.write_text("my edit")
    web_repo.publish("v2")
    assert web_repo.update().ok
    assert web_repo.page.read_text() == "my edit" and web_repo.builds[-1] == "my edit"
    assert (web_repo.app / "notes.txt").read_text() == "mine" and _git(web_repo.app, "stash", "list") == ""


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows locks a running program")
def test_running_web_host_can_be_replaced(tmp_path):
    host = tmp_path / "cmdai-web.exe"
    shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "PING.EXE"), host)
    run = subprocess.Popen([str(host), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        moved = comps._set_running_host_aside(str(tmp_path))
        assert [old for old, _ in moved] == [str(host)] and not host.exists()
    finally:
        run.kill()
        run.wait()
    comps._set_running_host_aside(str(tmp_path))
    assert list(tmp_path.iterdir()) == []
