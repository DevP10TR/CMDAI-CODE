"""Installing, updating and removing the automations as a separate part."""

import asyncio
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from cmdai.core import automations_part as part
from cmdai.core import components as comps
from cmdai.core import updater

BACKGROUND = """
state = {"on": False}
def supported(): return True
def enabled(refresh=False): return state["on"]
def enable(): state["on"] = True
def disable(): state["on"] = False
"""


def git(cwd, *args):
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A checkout without the automations, whose origin has them on their branch."""
    origin, app = tmp_path / "origin", tmp_path / "app"
    origin.mkdir()
    (origin / "cmdai.py").write_text("cli")
    git(origin, "init", "-q", "-b", "main")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "cli")
    git(origin, "checkout", "-q", "--orphan", "automations")
    git(origin, "rm", "-rqf", ".")
    package = origin / "automations" / "cmdai_automations"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "background.py").write_text(BACKGROUND)
    (package / "automations.py").write_text("def list_runs(): return []\ndef root_dir(): return 'data'\nversion = 1\n")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "v1")
    git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(app))
    monkeypatch.setattr(part, "ROOT", app)
    monkeypatch.setattr(part, "PACKAGE", "cmdai_automations")
    import sys
    before = {n: m for n, m in sys.modules.items() if n.startswith("cmdai_automations")}
    monkeypatch.setattr(sys, "path", [p for p in sys.path if not p.rstrip("/\\").endswith("automations")])
    part.forget()
    monkeypatch.setattr(updater, "resolve_app_root", lambda root=None: str(app))
    monkeypatch.setattr(updater, "_ensure_safe_directory", lambda root: None)
    yield SimpleNamespace(origin=origin, app=app, package=package)
    part.forget()
    sys.modules.update(before)


def test_install_update_and_remove(repo):
    assert not part.ready() and comps.default_update_names(str(repo.app)) == ["cli"]
    done, text = part.install()
    assert done and "also when CMDAI CODE is closed" in text
    assert part.ready() and part.load("background").enabled()
    assert comps.default_update_names(str(repo.app)) == ["cli", "automations"]
    assert git(repo.app, "diff", "--cached", "--name-only") == ""

    (repo.package / "automations.py").write_text("def list_runs(): return []\nversion = 2\n")
    git(repo.origin, "commit", "-qam", "v2")
    releases = MagicMock()
    releases.get_display_version.return_value = "v1"
    offer = updater.check_update(str(repo.app), releases_module=releases)
    assert [i.name for i in offer.items] == ["automations"]
    assert updater.run_update(str(repo.app), releases_module=releases, offer=offer).ok
    assert part.load("automations").version == 2
    assert not updater.check_update(str(repo.app), releases_module=releases).items

    background = part.load("background")
    background.enable()
    assert part.remove()[0]
    assert not background.enabled() and not (repo.app / "automations").exists()
    assert (repo.app / "cmdai.py").exists()


def test_unpublished_branch_in_the_repository_is_enough(repo):
    git(repo.app, "branch", "automations", "origin/automations")
    git(repo.app, "remote", "set-url", "origin", str(repo.app / "nowhere"))
    assert part.install()[0] and part.ready()


def test_no_internet_is_explained(repo):
    git(repo.app, "remote", "set-url", "origin", str(repo.app / "nowhere"))
    done, text = part.install()
    assert not done and "internet" in text and not part.ready()


@pytest.mark.parametrize("name", ["automations.py", "mine.py"])
def test_changed_files_are_never_removed(repo, name):
    part.install()
    target = repo.app / "automations/cmdai_automations" / name
    target.write_text("def list_runs(): return []\n# mine")
    done, text = part.remove()
    assert not done and "by hand" in text
    assert target.exists() and part.load("background").enabled()


def test_remove_waits_for_a_working_automation(repo):
    part.install()
    part.load("automations").list_runs = lambda: [SimpleNamespace(status="running", remote="")]
    done, text = part.remove()
    assert not done and "Stop it first" in text and part.ready()


def test_settings_install_and_remove(repo):
    from textual.app import App

    from cmdai.tui.modals.automations_part import AutomationsRemoveModal
    from cmdai.tui.modals.settings import SettingsModal

    async def run():
        app = App()
        async with app.run_test(size=(120, 40)) as pilot:
            async def until(condition):
                for _ in range(100):
                    await pilot.pause(0.05)
                    if condition():
                        return
                raise AssertionError(settings._status_notice)

            settings = SettingsModal("system", "sys_automations_install")
            app.push_screen(settings)
            await pilot.pause(0.2)

            def row():
                return settings._visible_items[settings.selected_idx]
            assert row()["id"] == "sys_automations_install" and row()["get"]() == "Install"
            assert "Windows Task Scheduler" in row()["desc"]  # Enter is the agreement to it.
            await pilot.press("enter", "enter")
            await until(lambda: settings._status_notice[0].startswith("Installed"))
            assert app.screen is settings and part.load("background").enabled() and row()["get"]() == "Update"

            await pilot.press("down")
            for expected in ("off", "on"):
                await pilot.press("enter")
                await pilot.pause()
                assert row()["id"] == "sys_automations_background" and row()["get"]() == expected
            await pilot.press("down")
            assert row()["id"] == "sys_automations_folder" and row()["get"]() == "data"
            await pilot.press("down")
            for keys, gone in ((["escape"], False), (["enter"], False), (["down", "enter"], True)):
                await pilot.press("enter")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AutomationsRemoveModal)
                await pilot.press(*keys)
                if gone:
                    await until(lambda: modal.done)
                    await pilot.press("enter")
                await pilot.pause()
                assert app.screen is settings and part.ready() is not gone
    asyncio.run(run())
