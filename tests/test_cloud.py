"""Automations on GitHub, against a local stand-in for its API and Git server."""

import base64
import io
import itertools
import json
import subprocess
import time
import zipfile

import pytest

pytest.importorskip("cmdai_automations", reason="the automations part is not installed")
from cmdai_automations import automations as au
from cmdai_automations import cloud, cloud_runner

public = pytest.importorskip("nacl.public")

WRITE = '<tool:write path="new.txt" content="hello" />'
REPORT = "All good.\n\nWHAT CHANGED:\n- Added a greeting"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout


class Reply:
    def __init__(self, status=200, data=None, content=b"", headers=None):
        self.status_code, self.data, self.content, self.headers = status, data, content, headers or {}

    def json(self):
        return self.data


class FakeGitHub:
    def __init__(self, root):
        self.root, self.repos, self.secrets, self.calls = root, {}, {}, []
        self.scopes, self.login = "repo, workflow", "me"
        self.key = public.PrivateKey.generate()
        self.runs, self.artifacts, self.started = {}, {}, []

    def branch(self, name="main", *path):
        return git(self.root / "me/cmdai-code-cloud", "show", f"{name}:{'/'.join(path)}")

    def names(self, branch):
        return git(self.root / "me/cmdai-code-cloud", "ls-tree", "-r", "--name-only", branch).split()

    def branches(self):
        return git(self.root / "me/cmdai-code-cloud", "for-each-ref", "--format=%(refname:short)").split()

    def request(self, method, url, **kwargs):
        path = url.replace(cloud.API_URL, "")
        self.calls.append((method, path))
        body = kwargs.get("json") or {}
        if path == "/user":
            return Reply(data={"login": self.login}, headers={"X-OAuth-Scopes": self.scopes})
        if path == "/user/repos":
            full = f"{self.login}/{body['name']}"
            self.repos[full] = {"full_name": full, **body}
            folder = self.root / full
            folder.mkdir(parents=True)
            git(folder, "init", "-q", "--bare", "-b", "main")
            tree = subprocess.run(["git", "mktree"], cwd=folder, input=b"", capture_output=True).stdout.decode().strip()
            sha = git(folder, "-c", "user.name=x", "-c", "user.email=x@x", "commit-tree", tree, "-m", "init").strip()
            git(folder, "update-ref", "refs/heads/main", sha)
            return Reply(201, self.repos[full])
        parts = path.split("/")
        full = "/".join(parts[2:4])
        rest = "/".join(parts[4:])
        if not rest:
            return Reply(data=self.repos[full]) if full in self.repos else Reply(404, {"message": "Not Found"})
        if rest == "actions/secrets/public-key":
            return Reply(data={"key_id": "1", "key": base64.b64encode(bytes(self.key.public_key)).decode()})
        if rest.startswith("actions/secrets/"):
            sealed = base64.b64decode(body["encrypted_value"])
            self.secrets[parts[-1]] = public.SealedBox(self.key).decrypt(sealed).decode()
            return Reply(201)
        if rest.startswith("git/refs/heads/"):
            git(self.root / full, "update-ref", "-d", rest[4:])
            return Reply(204)
        if rest.endswith("/dispatches"):
            self.started.append(parts[-2])
            return Reply(204)
        if "/workflows/" in rest:
            name = parts[6].removesuffix(".yml")
            return Reply(data={"workflow_runs": self.runs.get(name, [])[::-1]})
        if rest.endswith("/artifacts"):
            number = int(parts[-2])
            return Reply(data={"artifacts": [{"name": n, "id": number, "expired": False}
                                             for n in self.artifacts.get(number, {})]})
        if rest.endswith("/zip"):
            (data,) = self.artifacts[int(parts[-2])].values()
            return Reply(content=data)
        return Reply(202)


@pytest.fixture
def hub(tmp_path, monkeypatch, fake_keyring):
    fake = FakeGitHub(tmp_path / "github")
    monkeypatch.setattr("requests.request", fake.request)
    monkeypatch.setattr(cloud, "GIT_URL", (tmp_path / "github").as_posix())
    monkeypatch.setattr(cloud, "_model_of", lambda a: ("prov", "mod", "sk-model-key", ""))
    monkeypatch.setattr(cloud, "_moving", {})
    return fake


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\nfour\r\nfive\r\n")
    (folder / "zażółć plik.txt").write_text("x")
    (folder / ".gitignore").write_text("junk/\n")
    (folder / "junk").mkdir()
    (folder / "junk/big.txt").write_text("x")
    for secret in (".env", "id_rsa", "server.pem"):
        (folder / secret).write_text("SECRET")
    return folder


@pytest.fixture
def automation(hub, project):
    cloud.connect("login-token")
    a = au.create_automation("Greet", "say hello", str(project), "mon 08:00")
    cloud.move_to_github(a.id, str(project))
    return au.get_automation(a.id)


class Machine:
    """One GitHub machine after another, doing what the workflow does."""

    def __init__(self, hub, automation, tmp_path, monkeypatch):
        self.hub, self.a, self.tmp, self.patch, self.count = hub, automation, tmp_path, monkeypatch, 100

    def run(self, *replies, resume="", previous="", pause_after=0.0):
        self.count += 1
        number, temp = self.count, self.tmp / f"machine{self.count}"
        temp.mkdir()
        repo = str(self.hub.root / "me/cmdai-code-cloud")
        git(self.tmp, "clone", "-q", "-b", "main", repo, str(temp / "box"))
        git(self.tmp, "-c", "core.autocrlf=false", "clone", "-q", "-b", f"project/{self.a.id}", repo, str(temp / "project"))
        left = list(replies)
        execute = au.execute_run
        with self.patch.context() as m:
            for key, value in {"CMDAI_AUTOMATIONS_DIR": temp / "store", "RUNNER_TEMP": temp, "AUTOMATION": self.a.id,
                               "RESUME": resume, "PREVIOUS": previous, "GITHUB_RUN_ID": number,
                               "GITHUB_REPOSITORY": "me/cmdai-code-cloud", "GITHUB_OUTPUT": temp / "output",
                               "CMDAI_CLOUD_KEY": "sk-model-key"}.items():
                m.setenv(key, str(value))
            m.setattr(cloud_runner, "_download", self._download)
            m.setattr(cloud_runner, "_gh", lambda *a: json.dumps(
                {"workflow_runs": self.hub.runs.get(self.a.id, [])[::-1]}))
            m.setattr(au, "execute_run", lambda run_id, **k: execute(
                run_id, completion_fn=lambda *_: (left.pop(0) if len(left) > 1 else left[0], ""), **k))
            from cmdai.core.settings import get_settings
            m.setattr(get_settings(), "config", {})
            cloud_runner.prepare()
            cloud_runner.run(pause_after)
            import os
            assert "CMDAI_CLOUD_KEY" not in os.environ
        paused = "paused=true" in (temp / "output").read_text()
        self.finish(number, resume or str(number), {"state" if paused else "result": (temp / "out/run.tgz").read_bytes()})
        return number, paused

    def finish(self, number, title, files, conclusion="success"):
        for name, data in files.items():
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as z:
                z.writestr("run.tgz", data)
            self.hub.artifacts[number] = {name: buffer.getvalue()}
        self.hub.runs.setdefault(self.a.id, []).append({
            "id": number, "display_title": title, "status": "completed", "conclusion": conclusion,
            "run_started_at": "2026-01-05T07:00:00Z", "updated_at": "2026-01-05T07:03:00Z"})

    def _download(self, session, artifact, target):
        data = self.hub.artifacts.get(int(session), {}).get(artifact)
        if data is None:
            return False
        target.mkdir(parents=True, exist_ok=True)
        zipfile.ZipFile(io.BytesIO(data)).extractall(target)
        return True


@pytest.fixture
def machine(hub, automation, tmp_path, monkeypatch):
    return Machine(hub, automation, tmp_path, monkeypatch)


def test_connect_creates_one_private_repository(hub):
    assert cloud.connect("t") == "me/cmdai-code-cloud"
    assert cloud.connect("t") == "me/cmdai-code-cloud"
    assert hub.calls.count(("POST", "/user/repos")) == 1
    assert hub.repos["me/cmdai-code-cloud"]["private"] is True
    assert au.connected_places()[-1] == ("github:me", "GitHub (me)")


def test_connect_leaves_a_foreign_repository_alone(hub):
    hub.repos["me/cmdai-code-cloud"] = {"full_name": "me/cmdai-code-cloud", "private": True, "description": "mine"}
    assert cloud.connect("t") == "me/cmdai-code-cloud-2"


def test_connect_needs_workflow_permission(hub):
    hub.scopes = "repo"
    with pytest.raises(cloud.CloudError, match="workflow"):
        cloud.connect("t")


def test_sync_sends_exact_files_without_secrets(hub, automation, project):
    branch = f"project/{automation.id}"
    listed = git(hub.root / "me/cmdai-code-cloud", "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", branch)
    assert sorted(listed.splitlines()) == ["project/.gitignore", "project/a.txt", "project/zażółć plik.txt"]
    raw = subprocess.run(["git", "show", f"{branch}:project/a.txt"], cwd=hub.root / "me/cmdai-code-cloud", capture_output=True).stdout
    assert raw == (project / "a.txt").read_bytes()
    assert not (project / ".git").exists()
    assert hub.secrets == {"CMDAI_KEY_PROV": "sk-model-key"}
    main = hub.names("main")
    assert f".github/workflows/{automation.id}.yml" in main and "runner/cmdai_automations/cloud_runner.py" in main
    everything = git(hub.root / "me/cmdai-code-cloud", "grep", "-I", "-c", "", "main")
    assert "tui/" not in everything
    assert "sk-model-key" not in json.dumps(cloud.load_state()) + hub.branch("main", "automations", f"{automation.id}.json")


def test_changes_wait_for_a_quiet_moment(hub, automation, project, monkeypatch):
    assert cloud.sync() is False
    (project / "b.txt").write_text("new")
    assert cloud.sync() is False
    monkeypatch.setattr(cloud, "_QUIET_SECONDS", 0.0)
    assert cloud.sync() is True
    assert "project/b.txt" in hub.names(f"project/{automation.id}")

    au.update_automation(automation.id, sync="manual")
    cloud.sync()
    (project / "c.txt").write_text("new")
    cloud.sync(), cloud.sync()
    assert "project/c.txt" not in hub.names(f"project/{automation.id}")
    cloud.sync(automation.id)
    assert "project/c.txt" in hub.names(f"project/{automation.id}")


def test_another_folder_needs_a_new_yes(hub, automation, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "private.txt").write_text("x")
    au.update_automation(automation.id, workdir=str(other))
    with pytest.raises(cloud.CloudError, match="folder changed"):
        cloud.sync(automation.id)
    assert "project/private.txt" not in hub.names(f"project/{automation.id}")


def test_nothing_is_sent_to_a_public_repository(hub, automation, project):
    hub.repos["me/cmdai-code-cloud"]["private"] = False
    (project / "b.txt").write_text("new")
    with pytest.raises(cloud.CloudError, match="private"):
        cloud.sync(automation.id)


def test_leaving_github_cleans_up(hub, automation):
    au.update_automation(automation.id, where="local")
    cloud.sync("all")
    assert hub.branches() == ["main"]
    assert f".github/workflows/{automation.id}.yml" not in hub.names("main")
    cloud.disconnect("me")
    assert au.connected_places() == [("local", "This computer")]


def test_run_comes_back_and_applies(machine, automation, project):
    number, paused = machine.run(WRITE, REPORT)
    assert not paused
    assert cloud.fetch_results() == [f"gh-{number}"]
    assert cloud.fetch_results() == []
    run = au.list_runs(automation.id)[0]
    assert (run.status, run.apply_state, run.changes) == ("done", "pending", ["Added a greeting"])
    assert run.files_at > 0 and not (project / "new.txt").exists()
    (project / "a.txt").write_text("changed here meanwhile")
    assert au.apply_run(run.id).apply_state == "applied"
    assert (project / "new.txt").read_text() == "hello"


def test_next_run_builds_on_waiting_changes_until_decided(machine, automation, project):
    machine.run(WRITE, REPORT)
    machine.run('<tool:write path="second.txt" content="2" />', REPORT)
    cloud.fetch_results()
    newest, older = au.list_runs(automation.id)[:2] if au.list_runs(automation.id)[0].id == "gh-102" \
        else au.list_runs(automation.id)[1::-1]
    assert sorted(f["path"] for f in newest.changed_files) == ["new.txt", "second.txt"]
    assert older.apply_state == "superseded"

    au.reject_run(newest.id)
    cloud.sync(automation.id)
    machine.run('<tool:write path="third.txt" content="3" />', REPORT)
    cloud.fetch_results()
    assert [f["path"] for f in au.get_run("gh-103").changed_files] == ["third.txt"]


def test_long_run_continues_on_another_machine(machine, automation):
    # The Windows clock moves in 16 ms steps, so a quick fake model needs a slower clock tick.
    ticks = itertools.count()
    machine.patch.setattr(au.time, "monotonic", lambda real=time.monotonic: real() + next(ticks))
    first, paused = machine.run(WRITE, REPORT, pause_after=0.5)
    assert paused
    second, paused = machine.run(WRITE, REPORT, resume=str(first), previous=str(first))
    assert not paused
    assert cloud.fetch_results() == [f"gh-{first}"]
    (run,) = au.list_runs(automation.id)
    assert run.status == "done" and [f["path"] for f in run.changed_files] == ["new.txt"]
    assert run.remote.endswith(f"/{second}")


def test_changes_waiting_on_this_computer_survive_a_github_run(machine, automation):
    au._save_run(au.Run(id="local1", automation_id=automation.id, name="x", status="done", apply_state="pending",
                        started_at=1, changed_files=[{"path": "a.txt", "status": "M"}]))
    machine.run(WRITE, REPORT)
    cloud.fetch_results()
    assert au.get_run("local1").apply_state == "pending"


def test_hostile_result_cannot_leave_its_folder(machine, automation, tmp_path):
    import tarfile
    names = ["../../evil.txt", "/evil.txt", "C:/evil.txt", ".git/hooks/pre-commit", "ok.txt", "a\\..\\..\\evil.txt"]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        listed = json.dumps({"status": "done", "apply_state": "applied", "changed_files": [
            {"path": n, "status": "A"} for n in names]}).encode()
        for name, data in [("run.json", listed)] + [(f"new/{n}", b"x") for n in names]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    machine.finish(200, "200", {"result": buffer.getvalue()})
    cloud.fetch_results()
    run = au.get_run("gh-200")
    assert [f["path"] for f in run.changed_files] == ["ok.txt"] and run.apply_state == "pending"
    assert not list(tmp_path.rglob("evil.txt"))


def test_failed_and_stopped_sessions(machine, automation):
    machine.finish(300, "300", {}, "failure")
    machine.finish(301, "301", {}, "cancelled")
    cloud.fetch_results()
    assert au.get_run("gh-300").status == "failed" and "actions/runs/300" in au.get_run("gh-300").reason
    assert au.get_run("gh-301").status == "stopped"


def test_run_now_sends_first(hub, automation, project):
    (project / "b.txt").write_text("new")
    cloud.start(automation.id)
    assert "project/b.txt" in hub.names(f"project/{automation.id}")
    assert hub.started == [f"{automation.id}.yml"]


def test_github_automation_never_starts_here(automation):
    au.update_automation(automation.id, schedule="every 15m")
    assert au.tick(now=au.get_automation(automation.id).next_run_at + 1, spawn=False) == []


@pytest.mark.parametrize("schedule,cron", [
    ("mon 08:00", "0 8 * * 1"), ("every 2h", "0 */2 * * *"), ("every 15m", "*/15 * * * *"), ("manual", "")])
def test_cron(schedule, cron):
    assert cloud.cron_for(schedule) == cron


@pytest.mark.parametrize("schedule", ["every 7m", "every 90m", "* * * * *", "58,0 * * * *"])
def test_schedules_github_cannot_keep(schedule):
    with pytest.raises(cloud.CloudError):
        cloud.cron_for(schedule)


def test_workflow_is_valid_and_name_is_not_evaluated():
    yaml = pytest.importorskip("yaml")
    a = au.Automation(id="abc", name='A "b": ${{ secrets.X }}', prompt="x", workdir=".", schedule="daily 08:00")
    flow = yaml.safe_load(cloud.workflow_text(a, "open-router"))
    assert "${{" not in flow["name"]
    assert flow[True]["schedule"][0]["cron"] == "0 8 * * *" and flow[True]["schedule"][0]["timezone"]
    steps = flow["jobs"]["run"]["steps"]
    assert "GH_TOKEN" not in steps[1]["env"] and "CMDAI_CLOUD_KEY" not in steps[0]["env"]
    a.enabled = False
    assert "schedule" not in yaml.safe_load(cloud.workflow_text(a, "open-router"))[True]
    a.enabled, a.schedule = True, "once 2030-05-06 07:30"
    text = cloud.workflow_text(a, "open-router")
    assert yaml.safe_load(text)[True]["schedule"][0]["cron"] == "30 7 6 5 *"
    assert "runs only once" in yaml.safe_load(text)["jobs"]["run"]["steps"][0]["run"]
    a.schedule = "once 2020-05-06 07:30"
    assert "schedule" not in yaml.safe_load(cloud.workflow_text(a, "open-router"))[True]


def test_readme_of_the_repository_lists_the_automations(hub, project):
    cloud.connect("t")
    a = au.create_automation("Greet | [x]", "say hello", str(project), "mon 08:00")
    cloud.move_to_github(a.id, str(project))
    assert cloud.accounts()["me"]["repo"] == "me/cmdai-code-cloud" and list(hub.repos) == ["me/cmdai-code-cloud"]
    assert f"project/{a.id}" in hub.branches()
    before = cloud.load_state()
    assert cloud.connect("t") == "me/cmdai-code-cloud"
    assert cloud.load_state() == before
    readme = hub.branch("main", "README.md")
    assert "Greet \\| \\[x\\]" in readme and "Every Monday at 08:00" in readme
    assert f"[📁 project](../../tree/project/{a.id}/project)" in readme and "assets/logo-dark.svg" in hub.names("main")
    assert f"actions/workflows/{a.id}.yml" in readme and "sk-model-key" not in readme
    au.delete_automation(a.id)
    cloud.sync()
    assert "No automations here yet" in hub.branch("main", "README.md")


def test_only_the_account_the_user_gave_is_used(hub, automation, fake_keyring, monkeypatch):
    from cmdai_automations import sealed
    assert list(fake_keyring.data.values()) == ["login-token"]
    assert "login-token" not in cloud._state_path().read_text()
    fake_keyring.data.clear()  # nothing else, such as the login of Git, may step in
    with pytest.raises(cloud.CloudError, match="Connect GitHub again"):
        cloud._client("me")
    secret = public.PrivateKey.generate()
    for text in (b"", b"k", b"sk-" + b"x" * 29, b"y" * 32, b"z" * 33, bytes(range(256)) * 3):
        assert public.SealedBox(secret).decrypt(sealed.seal(bytes(secret.public_key), text)) == text


def test_key_is_sent_also_without_pynacl(hub, project, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "nacl.public", None)
    cloud.connect("t")
    a = au.create_automation("Greet", "say hello", str(project), "mon 08:00")
    cloud.move_to_github(a.id, str(project))
    assert hub.secrets and not cloud.last_error("me")


def test_moving_between_github_and_this_computer_never_runs_twice(hub, automation, project, monkeypatch):
    started = []
    monkeypatch.setattr(au, "detached", lambda code, *a: started.append(code))
    assert not cloud.moving()
    au.update_automation(automation.id, where="local")
    assert cloud.moving()
    # GitHub has not heard about it yet, so it is still the one that starts it.
    due = au.get_automation(automation.id).next_run_at
    assert au.tick(due + 1, spawn=False) == []
    cloud.sync_on_exit()
    assert len(started) == 1 and "sync_everything" in started[0]
    cloud.sync_everything()
    assert not cloud.moving() and f"automations/{automation.id}.json" not in hub.names("main")
    due = au.get_automation(automation.id).next_run_at
    assert len(au.tick(due + 1, spawn=False)) == 1
    # Back again while the run here still works: that run stays, no new one starts here.
    cloud.move_to_github(automation.id, str(project))
    assert not cloud.moving() and f"automations/{automation.id}.json" in hub.names("main")
    assert au.tick(due + 8 * 86400, spawn=False) == []
    assert [r.status for r in au.list_runs(automation.id)] == ["running"]


def test_moving_back_does_not_start_a_missed_time(hub, automation):
    item = au.get_automation(automation.id)
    item.next_run_at = 1000.0
    au._save_automation(item)
    assert au.update_automation(automation.id, where="local").next_run_at > time.time()


def test_closed_app_finishes_a_move(hub, automation, monkeypatch):
    from cmdai_automations import background
    started = []
    monkeypatch.setattr(au, "detached", lambda code, *a: started.append(code))
    background.check()
    assert started == []
    au.update_automation(automation.id, where="local")
    background.check()
    assert len(started) == 1


def test_runner_on_github_has_everything_it_imports(hub, automation, tmp_path):
    import os
    import sys
    git(tmp_path, "clone", "-q", "-b", "main", str(hub.root / "me/cmdai-code-cloud"), str(tmp_path / "box"))
    code = ("import cmdai_automations.cloud_runner, cmdai.core.headless, cmdai.agent.verifier, cmdai;"
            "print(cmdai.__file__, cmdai_automations.__file__)")
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "box/runner")}
    out = subprocess.run([sys.executable, "-c", code], cwd=str(tmp_path), env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.count(os.path.join("box", "runner")) == 2


def test_delete_everything_clears_github_too(hub, automation):
    cloud.delete_everything()
    assert f"automations/{automation.id}.json" not in hub.names("main")
    assert not au.root_dir().exists() and not cloud.accounts()


def _other(hub):
    hub.login = "other"
    cloud.connect("other-token")


def _on(hub, login):
    return git(hub.root / f"{login}/cmdai-code-cloud", "ls-tree", "-r", "--name-only", "main").split()


def test_two_accounts_keep_apart(hub, automation, project, fake_keyring):
    _other(hub)
    assert list(cloud.accounts()) == ["me", "other"] and set(fake_keyring.data.values()) == {"login-token", "other-token"}
    file = f"automations/{automation.id}.json"
    assert file in _on(hub, "me") and file not in _on(hub, "other")
    b = au.create_automation("Second", "say hello", str(project), "mon 08:00")
    cloud.move_to_github(b.id, str(project), "other")
    assert cloud.sent_ids() == {automation.id: "me", b.id: "other"} and not cloud.moving()
    # From one account to the other: it leaves the first one and is never on both.
    cloud.move_to_github(automation.id, str(project), "other")
    assert cloud.sent_ids() == {automation.id: "other", b.id: "other"}
    assert file not in _on(hub, "me") and file in _on(hub, "other")
    cloud.disconnect("me")
    assert list(cloud.accounts()) == ["other"] and list(fake_keyring.data.values()) == ["other-token"]


def test_an_account_that_cannot_be_left_blocks_the_other(hub, automation, project, monkeypatch):
    _other(hub)
    client = cloud._client
    def broken(login):
        if login == "me":
            raise cloud.CloudError("expired")
        return client(login)
    monkeypatch.setattr(cloud, "_client", broken)
    with pytest.raises(cloud.CloudError):
        cloud.move_to_github(automation.id, str(project), "other")
    assert cloud.sent_ids() == {automation.id: "me"}


def test_signing_out_brings_automations_back(hub, automation, monkeypatch):
    with pytest.raises(cloud.CloudError, match="Move or delete"):
        cloud.disconnect("me")
    client = cloud._client
    monkeypatch.setattr(cloud, "_client", lambda login: (_ for _ in ()).throw(cloud.CloudError("expired")))
    with pytest.raises(cloud.CloudError, match="expired"):
        cloud.disconnect("me", move=True)
    assert list(cloud.accounts()) == ["me"] and au.get_automation(automation.id).where == "local"
    monkeypatch.setattr(cloud, "_client", client)
    cloud.disconnect("me", move=True)
    assert not cloud.accounts() and f"automations/{automation.id}.json" not in _on(hub, "me")


def test_signing_out_works_when_github_refuses(hub, automation, fake_keyring, monkeypatch):
    monkeypatch.setattr(cloud, "_client", lambda login: (_ for _ in ()).throw(cloud.CloudError("expired")))
    cloud.disconnect("me", move=True, force=True)
    assert not cloud.accounts() and not fake_keyring.data and au.get_automation(automation.id).where == "local"


def test_the_only_account_of_older_versions_is_kept(hub, automation, fake_keyring):
    account = cloud.accounts()["me"]
    cloud._save_state({**account, "approved": {automation.id: automation.workdir}})
    fake_keyring.data = {cloud._KEYRING: "login-token"}
    assert cloud.accounts()["me"]["repo"] == "me/cmdai-code-cloud"
    assert cloud.sync("all") is False and not cloud.last_error("me")
    assert cloud._client("me")[0].token == "login-token"


def test_ready_only_when_github_has_everything(hub, automation, project, monkeypatch):
    look = lambda: (cloud._looked.clear(), cloud.readiness(au.get_automation(automation.id)))[1]
    assert look().startswith("Ready")
    (project / "later.txt").write_text("x")
    assert "newer files" in look()
    cloud.sync("all")
    assert look().startswith("Ready")
    au.update_automation(automation.id, prompt="say goodbye")
    assert "last change" in look()


def test_whole_chat_comes_back(machine, automation):
    machine.run(WRITE, REPORT)
    (run_id,) = cloud.fetch_results()
    events = au.chat(run_id)["events"]
    assert any(e.get("tool") == "write" and "result" in e for e in events)
    assert (au._run_dir(run_id) / "chat.json").exists()


@pytest.mark.parametrize("data", [b"", b"[]", b"{", b'{"messages": 5}', b'{"messages": [1]}', b'{"messages": [{"role": "x"}]}',
                                  b'{"messages": [{"role": "assistant", "tool_calls": [{"function": null}]}]}'])
def test_broken_chat_is_left_out(tmp_path, data):
    cloud._keep_chat(data, tmp_path)
    assert not (tmp_path / "chat.json").exists()


def test_a_copy_without_its_folder_is_sent_again(hub, automation):
    state = cloud.load_state()
    state["accounts"]["me"]["sent"][automation.id].pop("folder")
    cloud._save_state(state)
    assert cloud.sync() is True and cloud.sync() is False


def test_the_folder_on_github_is_named_like_the_project():
    assert cloud.folder_name("C:/My things/Żółw app") == "Żółw app"
    assert [cloud.folder_name(p) for p in ("/", "", "x/.git")] == ["project"] * 3
