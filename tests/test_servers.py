"""Automations on the user's own server. The server is a folder here, reached without SSH."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("cmdai_automations")
from cmdai_automations import automations as au  # noqa: E402
from cmdai_automations import cloud, servers  # noqa: E402

ME = "me@example.com"
SOURCES = [str(Path(au.__file__).parents[1]), str(Path(__file__).parents[1] / "src")]


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("CMDAI_AUTOMATIONS_DIR", str(tmp_path / "home"))
    monkeypatch.setattr(cloud, "_model_of", lambda a: ("prov", "mod", "sk-model-key", ""))
    monkeypatch.setattr("cmdai_automations.background.show_message", lambda *a: None)
    monkeypatch.setattr(cloud, "_moving", {})
    monkeypatch.setattr(servers, "_looked", {})
    folder = tmp_path / "server"

    class Server:
        off, calls = "", []

        def store(self, *parts):
            return folder.joinpath("store", *parts)

        def finish(self, automation_id, run_id="20260105-080000-abcd", text="new"):
            """What an agent there would leave behind."""
            run = self.store("runs", run_id)
            for name, content in (("base/a.txt", "old"), ("new/a.txt", text)):
                (run / name).parent.mkdir(parents=True, exist_ok=True)
                (run / name).write_text(content)
            (run / "run.json").write_text(json.dumps({
                "id": run_id, "automation_id": automation_id, "status": "done", "started_at": time.time() - 60,
                "finished_at": time.time(), "report": "Done.", "changed_files": [{"path": "a.txt", "status": "M"}, {"path": "../x", "status": "A"}],
                "apply_state": "pending"}))
            return run_id

    here = Server()
    here.calls = []

    def ssh(address, command, data=b"", port=0, timeout=0):
        here.calls.append(command)
        if here.off:
            raise cloud.CloudError(here.off)
        if "run.sh\" " not in command or command.startswith("\nset -e"):
            return b""
        env = {**os.environ, "CMDAI_AUTOMATIONS_DIR": str(folder / "store"), "PYTHONPATH": os.pathsep.join(SOURCES)}
        done = subprocess.run([sys.executable, "-m", "cmdai_automations.server_runner", *command.split("run.sh\" ")[1].split()],
                              input=data, capture_output=True, env=env, cwd=tmp_path)
        if done.returncode:
            raise cloud.CloudError(done.stderr.decode())
        return done.stdout

    monkeypatch.setattr(servers, "_ssh", ssh)
    servers.connect(ME)
    here.folder = folder
    return here


@pytest.fixture
def automation(server, tmp_path):
    project = tmp_path / "My app"
    (project / "sub").mkdir(parents=True)
    (project / "a.txt").write_text("old")
    (project / "sub/b.txt").write_text("b")
    (project / ".env").write_text("SECRET")
    a = au.create_automation("Greet", "say hello", str(project), "daily 08:00")
    servers.move_to_server(a.id, a.workdir, ME)
    return au.get_automation(a.id)


def test_address_is_checked():
    for wrong in ("", "example.com", "-oProxyCommand=x@y", "me@-x", "me@x y", "me@x;ls", "me@x:0", "me@x:abc"):
        with pytest.raises(cloud.CloudError):
            servers.connect(wrong)


def test_the_project_arrives_in_its_folder_without_secrets(server, automation):
    there = server.folder / "projects" / automation.id
    assert [p.name for p in there.iterdir()] == ["My app"]
    assert (there / "My app/sub/b.txt").read_text() == "b" and not (there / "My app/.env").exists()
    item = json.loads(server.store("items", f"{automation.id}.json").read_text())
    assert item["where"] == "local" and item["next_run_at"] > time.time() and item["apply"] == "ask"
    assert "sk-model-key" not in json.dumps(item) + json.dumps(servers.load_state())
    assert au.place_of(automation) == f"server:{ME}" and "turn off" in servers.readiness(automation)
    assert servers.sync() is False


def test_this_computer_does_not_start_it_too(server, automation):
    assert au.tick(now=automation.next_run_at + 1, spawn=False) == []


def test_results_come_back_once_and_can_be_saved(server, automation):
    run_id = server.finish(automation.id)
    assert servers.fetch_results() == [run_id] and servers.fetch_results() == []
    run = au.get_run(run_id)
    assert run.changed_files == [{"path": "a.txt", "status": "M"}] and run.apply_state == "pending"
    au.apply_run(run_id)
    assert (Path(automation.workdir) / "a.txt").read_text() == "new"
    servers.sync(automation.id)
    assert json.loads(server.store("runs", run_id, "run.json").read_text())["apply_state"] == "superseded"


def test_moving_back_and_disconnecting(server, automation):
    au.update_automation(automation.id, where="local")
    assert servers.moving() and au.tick(now=time.time() + 2 * 86400, spawn=False) == []
    servers.sync()
    assert not servers.moving() and not server.store("items", f"{automation.id}.json").exists()
    assert not (server.folder / "projects" / automation.id).exists()
    servers.disconnect(ME)
    assert servers.servers() == {} and "crontab" in server.calls[-1]


def test_a_server_that_is_off(server, automation):
    server.off = "No connection to the server"
    au.update_automation(automation.id, name="Other")
    servers.sync()
    calls = len(server.calls)
    servers.sync()
    assert servers.last_error(ME) == "No connection to the server" and len(server.calls) == calls
    with pytest.raises(cloud.CloudError):
        servers.disconnect(ME, move=True)
    servers.disconnect(ME, move=True, force=True)
    assert servers.servers() == {} and au.get_automation(automation.id).where == "local"


def test_another_folder_needs_a_new_yes(server, automation, tmp_path):
    (tmp_path / "other").mkdir()
    au.update_automation(automation.id, workdir=str(tmp_path / "other"))
    with pytest.raises(cloud.CloudError, match="folder changed"):
        servers.sync(automation.id)


def test_web_offers_and_uses_the_server(server, automation):
    from cmdai_automations import webpage
    assert webpage.answer("choices", {})["where"][f"server:{ME}"] == f"Your server ({ME})"
    shown = webpage.answer("show", {"id": automation.id})
    assert shown["values"]["where"] == f"server:{ME}" and "turn off" in shown["note"]
    assert webpage.answer("part", {})["servers"][0]["automations"] == ["Greet"]
    plan = webpage.answer("preview", {"id": automation.id, "place": f"server:{ME}"})
    assert plan["folder"] == "My app" and plan["count"] == 2
    webpage.answer("server-disconnect", {"address": ME, "move": True})
    assert webpage.answer("part", {})["servers"] == []


def test_the_key_line_holds_only_the_public_key(tmp_path, monkeypatch):
    monkeypatch.setenv("CMDAI_AUTOMATIONS_DIR", str(tmp_path))
    line = servers.key_line()
    assert "ssh-ed25519 " in line and "PRIVATE" not in line and servers.key_line() == line
