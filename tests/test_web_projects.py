"""Project list, folder picker and project rules of the web UI."""
import json
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cmdai.desktop_bridge import server


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    apps = tmp_path / "apps"
    for name in ("main", "second"):
        (apps / name).mkdir(parents=True)
        (apps / name / "package.json").write_text("{}")
    return apps, lambda: TestClient(server.create_app(app_root=apps / "main", workdir=apps / "main"))


def test_folder_picker_lists_folders_only(env):
    apps, client = env
    (apps / "note.txt").write_text("x")
    (apps / ".hidden").mkdir()
    r = client().get("/api/fs/dirs", params={"path": str(apps)}).json()
    assert [d["name"] for d in r["dirs"]] == ["main", "second"]
    assert r["parent"]
    assert client().get("/api/fs/dirs", params={"path": str(apps / "nope")}).status_code == 404
    assert client().get("/api/fs/dirs", params={"path": "relative"}).status_code == 404


def test_rules_refuse_unknown_folder(env):
    apps, client = env
    r = client().post("/api/rules", json={"content": "x", "path": str(apps)})
    assert r.status_code == 404
    assert not (apps / "AGENTS.md").exists()


def test_active_project_stays_on_the_list(env):
    apps, client = env
    assert client().post("/api/workspace/remove", json={"path": str(apps / "main")}).status_code in (400, 404)


def test_temp_folders_are_not_remembered(env, tmp_path):
    apps, client = env
    client().post("/api/workspace/switch", json={"workdir": str(apps / "second")})
    assert not (tmp_path / "home" / ".cmdai" / "web" / "projects.json").exists()


def test_added_and_removed_projects_survive_restart(tmp_path, monkeypatch):
    # A folder outside the temp dir, so the app treats it as a real project.
    root = Path(tempfile.mkdtemp(prefix="web_projects_", dir=Path(__file__).parent))
    try:
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
        main, new = root / "a" / "main", root / "b" / "new app"
        main.mkdir(parents=True)

        def start():
            return TestClient(server.create_app(app_root=main, workdir=main))

        def names(c):
            return [p["name"] for p in c.get("/api/projects").json()["projects"]]

        c = start()
        assert c.post("/api/workspace/switch", json={"workdir": str(new), "create_if_missing": True}).status_code == 200
        c = start()
        assert "new app" in names(c)
        assert next(p for p in c.get("/api/projects").json()["projects"] if p["name"] == "new app")["count"] == 0

        assert c.post("/api/rules", json={"content": "Use tabs", "path": str(new)}).status_code == 200
        assert (new / "AGENTS.md").read_text() == "Use tabs"

        assert c.post("/api/workspace/remove", json={"path": str(new)}).status_code == 200
        assert "new app" not in names(c) and "new app" not in names(start())
        assert (new / "AGENTS.md").exists()
        saved = json.loads((tmp_path / "home" / ".cmdai" / "web" / "projects.json").read_text())
        assert len(saved["hidden"]) == 1

        assert c.post("/api/workspace/switch", json={"workdir": str(new)}).status_code == 200
        assert "new app" in names(start())
    finally:
        import shutil

        shutil.rmtree(root)
