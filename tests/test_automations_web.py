"""The Automations page of the web UI: its server side, with and without the installed part."""
import pytest

from cmdai.core import automations_part as part
from conftest import web_client

pytest.importorskip("cmdai_automations")

from cmdai_automations import automations as au  # noqa: E402
from cmdai_automations import cloud, webpage  # noqa: E402


@pytest.fixture
def web(tmp_path):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "a.py").write_text("one\n")
    client = web_client(app_root=project, workdir=project)

    def ask(action, expect=200, **data):
        reply = client.post(f"/api/automations/do/{action}", json=data)
        assert reply.status_code == expect, reply.text
        return reply.json()

    ask.client, ask.project = client, project
    return ask


def form(web, **changes):
    return {"name": "Fix", "prompt": "Fix a.py", "workdir": str(web.project), "provider": "p", "model": "m", "access": "full",
            "apply": "ask", "notify": True, "where": "local", "when": {"repeat": "weekly", "days": ["fri"], "time": "10:30"}, **changes}


def finished_run(automation_id, **changes):
    run = au.Run(id="r1", automation_id=automation_id, name="Fix", status="done", report="All fixed.", changes=["a.py is right"],
                 changed_files=[{"path": "src/a.py", "status": "M"}], apply_state="pending", started_at=10, finished_at=20, **changes)
    au._write_bytes(au._run_dir("r1") / "base" / "src" / "a.py", b"one\n")
    au._write_bytes(au._run_dir("r1") / "new" / "src" / "a.py", b"two\n")
    au._save_run(run)


def test_page_belongs_to_the_part(web):
    status = web.client.get("/api/automations").json()
    assert status["installed"] and status["version"]
    script = web.client.get("/api/automations/page/automations.js")
    assert "export function start" in script.text and script.headers["content-type"].startswith("application/javascript")
    for name in ("webpage.py", "..%2Fcmdai_automations%2Fcloud.py", "automations.txt"):
        assert web.client.get(f"/api/automations/page/{name}").status_code == 404


def test_nothing_without_the_token(web):
    web.client.headers.pop("X-CMDAI-Token")
    assert web.client.get("/api/automations").status_code == 401
    assert web.client.post("/api/automations/do/list", json={}).status_code == 401


def test_without_the_part_it_can_only_be_installed(web, monkeypatch):
    here = [False]
    monkeypatch.setattr(part, "ready", lambda: here[0])
    monkeypatch.setattr(part, "install", lambda: here.__setitem__(0, True) or (True, "Installed."))
    assert web.client.get("/api/automations").json() == {"installed": False, "version": ""}
    web("list", expect=404)
    assert web.client.post("/api/automations/install").json() == {"detail": "Installed."}
    assert here[0] and web("list")["items"] == []


def test_create_show_and_save(web):
    id = web("create", **form(web))["id"]
    a = au.get_automation(id)
    assert (a.name, a.schedule, a.where, a.enabled) == ("Fix", "fri 10:30", "local", True)
    shown = web("show", id=id)
    assert shown["when"] == "Every Friday at 10:30" and shown["next_run_at"] > shown["now"]
    assert shown["values"]["when"]["days"] == ["fri"] and shown["last"] is None and shown["runs"] == []
    web("save", id=id, **form(web, name="Better", access="read", when={"repeat": "daily", "time": "08:00"}))
    a = au.get_automation(id)
    assert (a.name, a.access, a.schedule) == ("Better", "read", "daily 08:00")
    web("pause", id=id)
    assert web("list")["items"][0]["outlook"] == "Paused" and web("show", id=id)["next_run_at"] == 0
    web("resume", id=id)
    web("delete", id=id)
    assert web("list")["items"] == [] and "no longer exists" in web("show", expect=400, id=id)["detail"]


@pytest.mark.parametrize("change,text", [
    ({"prompt": " "}, "Describe"), ({"workdir": "/no/such"}, "the project"), ({"workdir": ""}, "the project"),
    ({"provider": "orchestrator"}, "single model"), ({"access": "root"}, "Unknown value"),
    ({"when": {"repeat": "once", "date": "2020-01-01", "time": "08:00"}}, "have passed"), ({"when": {"repeat": "never"}}, "when it should run")])
def test_a_wrong_form_is_explained(web, change, text):
    assert text in web("create", expect=400, **form(web, **change))["detail"]
    assert au.list_automations() == []


def test_github_needs_a_look_at_the_files_first(web, monkeypatch):
    id = web("create", **form(web, where="github"))["id"]
    web("save", id=id, **form(web, where="github"))
    assert au.get_automation(id).where == "local"
    moved = []
    monkeypatch.setattr(cloud, "move_to_github", lambda *args: moved.append(args))
    web("send", expect=400, id=id, workdir="/other")
    assert moved == []
    web("send", id=id, workdir=au.get_automation(id).workdir)
    assert moved == [(id, au.get_automation(id).workdir, "")]


def test_changes_are_seen_saved_and_undone(web):
    id, file = web("create", **form(web))["id"], web.project / "src" / "a.py"
    finished_run(id)
    assert web("list")["items"][0]["state"] == "review" and web("show", id=id)["waiting"] == {"id": "r1", "files": 1}
    changes = web("changes", id="r1")
    (shown,) = changes["files"]
    assert changes["waiting"] and (shown["path"], shown["added"], shown["removed"]) == ("src/a.py", 1, 1)
    assert "-one" in shown["diff"] and "+two" in shown["diff"]
    file.write_text("mine\n")
    assert web("apply", id="r1")["conflicts"] == ["src/a.py"] and file.read_text() == "mine\n"
    assert web("changes", id="r1")["conflicts"] == ["src/a.py"]
    assert web("apply", id="r1", conflict="theirs")["conflicts"] == [] and file.read_text() == "two\n"
    assert web("show", id=id)["last"]["can_undo"]
    web("undo", id="r1")
    assert file.read_text() == "mine\n"
    web("reject", expect=400, id="r1")


def test_chat_and_news(web):
    id = web("create", **form(web))["id"]
    finished_run(id, steps=["read src/a.py", "bugs"])
    chat = web("chat", id="r1")
    assert (chat["goal"], chat["automation"]) == ("Fix a.py", id)
    assert [e.get("tool") or e["type"] for e in chat["events"]] == ["read", "bugs", "text"]
    (news,) = web("news")["runs"]
    assert news["changes"] == ["a.py is right"] and "waiting for you" in news["outcome"]
    web("seen", ids=["r1"])
    assert web("news")["runs"] == []


@pytest.mark.parametrize("id", ["", "../items/x", "..\\x", "a/b", "x" * 99, None])
def test_an_id_cannot_leave_the_folder(web, id):
    for action in ("show", "changes", "chat", "apply", "reject", "undo", "delete", "run"):
        web(action, expect=400, id=id)
    web("seen", expect=400, ids=["../x"])


def test_run_stop_and_unknown_action(web, monkeypatch):
    id = web("create", **form(web))["id"]
    monkeypatch.setattr(au, "_spawn", lambda run_id: None)
    web("run", id=id)
    (run,) = au.list_runs(id)
    assert web("show", id=id)["running"]["id"] == run.id
    assert "already running" in web("run", expect=400, id=id)["detail"]
    assert "Stop" in web("delete", expect=400, id=id)["detail"]
    web("stop", id=id)
    assert (au._run_dir(run.id) / "stop").exists()
    assert "Reload" in web("explode", expect=400)["detail"]


def test_github_does_not_get_the_page():
    sent = [name for _folder, names in cloud._runner_files() for name in names]
    assert "cmdai_automations/automations.py" in sent
    assert not {f"cmdai_automations/{n}.py" for n in ("webpage", "choices", "window")} & set(sent)


def test_every_choice_has_its_words():
    offered = webpage.answer("choices", {})
    assert set(offered["notes"]["repeat"]) == set(offered["repeat"])
    assert set(offered["notes"]["access"]) == set(offered["access"]) and set(offered["notes"]["apply"]) == set(offered["apply"])


def test_settings_show_and_change_the_part(web, monkeypatch):
    from cmdai_automations import background
    on = []
    monkeypatch.setattr(background, "supported", lambda: True)
    monkeypatch.setattr(background, "enabled", lambda refresh=False: bool(on))
    monkeypatch.setattr(background, "enable", lambda: on.append(1))
    shown = web("part")
    assert shown["background"] == {"supported": True, "on": False} and shown["accounts"] == []
    assert shown["folder"] == str(au.root_dir())
    assert shown["new_token"].startswith("https://github.com/settings/tokens/new?")
    assert "access token" in web("connect", expect=400)["detail"]
    assert web("background", on=True) == {"on": True} and web("part")["background"]["on"]
    cloud._save_state({"accounts": {n: {"repo": f"{n}/cmdai-code-cloud", "sent": {}, "keys": {}} for n in ("one", "two")}})
    assert [a["login"] for a in web("part")["accounts"]] == ["one", "two"]
    assert list(web("choices")["where"]) == ["local", "github:one", "github:two", "github", "server"]
    web("disconnect", login="one")
    assert [a["login"] for a in web("part")["accounts"]] == ["two"]
    web("disconnect", login="two")
    assert web("part")["accounts"] == [] and not cloud._state_path().exists()


def test_bridge_works_the_way_the_app_starts_it(monkeypatch, tmp_path):
    """It runs as a script, where relative imports fail."""
    import runpy
    from fastapi.testclient import TestClient
    from cmdai.core import folder_window
    from cmdai.desktop_bridge import server
    monkeypatch.setattr(folder_window, "ask_folder", lambda start: str(tmp_path))
    app = runpy.run_path(server.__file__)["create_app"](app_root=server._APP_ROOT, workdir=tmp_path, auth_token="t")
    reply = TestClient(app, base_url="http://127.0.0.1").post("/api/fs/ask", json={"start": ""}, headers={"X-CMDAI-Token": "t"})
    assert reply.status_code == 200 and reply.json()["folder"]


def test_update_installs_only_the_version_agreed_to(web, monkeypatch):
    from cmdai.core import updater
    offer, done = updater.UpdateOffer(), []
    monkeypatch.setattr(updater, "check_update", lambda root, components: offer)
    monkeypatch.setattr(updater, "update_component", lambda name, root, channel, rev: (done.append((name, rev)) or True, ""))
    post = lambda **data: web.client.post("/api/automations/update", json=data)
    assert post().json() == {"rev": ""} and done == []
    assert post(rev="--output=x").status_code == 400 and done == []
    assert post(rev="abc123").status_code == 200 and done == [("automations", "abc123")]


def test_removing_keeps_the_automations_unless_told_otherwise(web, monkeypatch):
    asked = []
    monkeypatch.setattr(part, "remove", lambda everything: (asked.append(everything) or True, "Automations were removed."))
    web.client.post("/api/automations/remove", json={"everything": "yes"})
    web.client.post("/api/automations/remove", json={"everything": True})
    assert asked == [False, True]


def test_folder_window_and_new_folder(web, monkeypatch):
    from cmdai.core import folder_window
    answers = iter([str(web.project), "", None])
    monkeypatch.setattr(folder_window, "ask_folder", lambda start: next(answers))
    ask = lambda: web.client.post("/api/fs/ask", json={"start": ""})
    assert ask().json()["folder"].endswith("/project") and ask().json() == {"folder": ""} and ask().status_code == 400
    create = lambda path: web.client.post("/api/fs/create", json={"path": path})
    assert create(str(web.project / "new")).status_code == 200 and (web.project / "new").is_dir()
    assert create("new").status_code == 400 and create(str(web.project / "no" / "new")).status_code == 400


def test_project_can_be_a_repository(web, monkeypatch):
    project = "https://github.com/me/shop/tree/main"
    id = web("create", **form(web, workdir=project, where="github:me"))["id"]
    assert "Choose GitHub" in web("show", id=id)["note"]
    monkeypatch.setattr(cloud, "branches", lambda repo, login: [repo, login])
    assert web("branches", project=project, account="me") == {"branches": ["me/shop", "me"]}
    web("branches", expect=400, project="C:/x")
    assert web("repos") == {"accounts": 0, "repos": []}
    finished_run(id, project=project, commit="a" * 40)
    assert web("changes", id="r1")["repo"] is True
    monkeypatch.setattr(cloud, "open_pull_request",
                        lambda run_id: au._update_run(run_id, apply_state="applied", pull="https://github.com/me/shop/pull/1"))
    assert web("apply", id="r1") == {"conflicts": [], "pull": "https://github.com/me/shop/pull/1"}
    last = web("show", id=id)["last"]
    assert last["pull"].endswith("/pull/1") and not last["can_undo"]
