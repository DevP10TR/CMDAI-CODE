"""Chat commands of the web UI that need the server: /summarize and custom commands."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cmdai.core import providers
from cmdai.core.sessions import SessionManager
from cmdai.desktop_bridge import server


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    wd = tmp_path / "proj"
    wd.mkdir()
    c = TestClient(server.create_app(app_root=wd, workdir=wd))
    c.wd = wd
    c.sessions = SessionManager(project_dir=str(wd))
    c.sessions.save_session(
        session_id="s1",
        messages=[{"role": r, "content": f"{r} {i} " + "x" * 400} for i in range(4) for r in ("user", "assistant")],
        model_id="m",
        provider_id="openrouter",
        transcript=[{"kind": "user", "prompt": "hi"}],
        workdir=str(wd),
    )
    return c


def test_summarize_replaces_the_history_and_keeps_the_transcript(client, monkeypatch):
    monkeypatch.setattr(providers, "stream_chat_completion", lambda **k: ("We fixed the login and all tests pass now.", ""))
    r = client.post("/api/sessions/s1/summarize", json={"focus": "login"})
    assert r.status_code == 200, r.text
    saved = client.sessions.load_session("s1")
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
    assert "We fixed the login" in saved["messages"][1]["content"]
    kinds = [t["kind"] for t in saved["transcript"]]
    assert kinds[0] == "user" and kinds[-1] == "tool", "the visible chat stays, with the summary at the end"


def test_a_failed_summary_changes_nothing(client, monkeypatch):
    monkeypatch.setattr(providers, "stream_chat_completion", lambda **k: ("API error: 401", ""))
    assert client.post("/api/sessions/s1/summarize", json={}).status_code == 502
    assert len(client.sessions.load_session("s1")["messages"]) == 8
    assert client.post("/api/sessions/none/summarize", json={}).status_code == 404


def test_custom_command_is_expanded(client):
    d = client.wd / ".cmdaicode" / "commands"
    d.mkdir(parents=True)
    (d / "review.md").write_text("Review $ARGUMENTS carefully", encoding="utf-8")
    ok = client.post("/api/extensions/custom/expand", json={"name": "/review", "arg": "auth.py"}).json()
    assert ok == {"ok": True, "prompt": "Review auth.py carefully"}
    assert client.post("/api/extensions/custom/expand", json={"name": "/nope"}).json()["ok"] is False
