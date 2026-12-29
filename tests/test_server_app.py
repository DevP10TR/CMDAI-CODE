"""Tests for the standalone CMDAI CODE Server (`cmdai.server_app`)."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

SERVER_SRC = str(Path(__file__).resolve().parents[1] / "src")
if SERVER_SRC not in sys.path:
    sys.path.insert(0, SERVER_SRC)

from cmdai.server_app.api import create_app  # noqa: E402
from cmdai.server_app.auth import (  # noqa: E402
    clear_state,
    load_state,
    save_state,
    verify_bearer_token,
)
from cmdai.server_app.client import combine_prompt_and_stdin, format_event_line  # noqa: E402


def _fake_runner(**kwargs: Any) -> Dict[str, Any]:
    on_event = kwargs.get("on_event")
    prompt = kwargs.get("prompt", "")
    if on_event:
        on_event({"type": "tool_start", "tool": "read_file", "args": "app.py"})
        on_event({"type": "tool_end", "tool": "read_file", "ok": True})
    return {
        "ok": True,
        "response": f"Done: {prompt}",
        "cost_usd": 0.002,
        "tool_calls": [{"tool": "read_file"}],
        "error": None,
    }


def _make_client(runner_fn=_fake_runner, token: str = "test_secret_token") -> TestClient:
    app = create_app(token=token, runner_fn=runner_fn)
    return TestClient(app)


def test_health_no_auth_required() -> None:
    client = _make_client()
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["sessions"] == 0


def test_auth_rejects_missing_and_invalid_tokens() -> None:
    client = _make_client(token="right_token")

    assert client.get("/api/v1/sessions").status_code == 401
    assert client.get("/api/v1/sessions", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/api/v1/run", json={"prompt": "hi"}).status_code == 401
    assert verify_bearer_token("Bearer right_token", "right_token") is True
    assert verify_bearer_token("Basic right_token", "right_token") is False


def test_run_non_streaming_and_streaming() -> None:
    client = _make_client()
    headers = {"Authorization": "Bearer test_secret_token"}

    resp = client.post("/api/v1/run", headers=headers, json={"prompt": "fix bug"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["response"] == "Done: fix bug"
    assert body["cost_usd"] == 0.002
    assert body["session_id"].startswith("s_")

    with client.stream(
        "POST",
        "/api/v1/run",
        headers=headers,
        json={"prompt": "stream task", "stream": True},
    ) as stream_resp:
        assert stream_resp.status_code == 200
        events: List[Dict[str, Any]] = []
        for line in stream_resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

    types = [ev["type"] for ev in events]
    assert types == ["tool_start", "tool_end", "result"]
    assert events[-1]["response"] == "Done: stream task"


def test_session_lifecycle_and_stop() -> None:
    started = threading.Event()

    def _slow_runner(**kwargs: Any) -> Dict[str, Any]:
        is_aborted = kwargs["is_aborted"]
        on_event = kwargs.get("on_event")
        started.set()
        if on_event:
            on_event({"type": "tool_start", "tool": "shell", "args": "sleep"})
        for _ in range(100):
            if is_aborted():
                return {"ok": False, "response": "", "error": "Aborted"}
            time.sleep(0.01)
        return {"ok": True, "response": "finished"}

    client = _make_client(runner_fn=_slow_runner)
    headers = {"Authorization": "Bearer test_secret_token"}

    create_resp = client.post("/api/v1/sessions", headers=headers, json={"workdir": "."})
    assert create_resp.status_code == 200
    sid = create_resp.json()["session"]["id"]

    msg_resp = client.post(
        f"/api/v1/sessions/{sid}/messages",
        headers=headers,
        json={"prompt": "long job"},
    )
    assert msg_resp.status_code == 200
    assert msg_resp.json()["status"] == "running"

    assert started.wait(timeout=2.0)
    stop_resp = client.post(f"/api/v1/sessions/{sid}/stop", headers=headers)
    assert stop_resp.status_code == 200
    assert stop_resp.json()["ok"] is True

    with client.stream("GET", f"/api/v1/sessions/{sid}/events", headers=headers) as ev_resp:
        assert ev_resp.status_code == 200
        events = [json.loads(line[6:]) for line in ev_resp.iter_lines() if line.startswith("data: ")]
    assert any(ev["type"] == "tool_start" for ev in events)
    assert any(ev["type"] == "result" for ev in events)


def test_client_helpers_and_state_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CMDAI_SERVER_HOME", str(tmp_path))
    save_state(pid=12345, host="127.0.0.1", port=8790, token="tok_abc")
    loaded = load_state()
    assert loaded is not None
    assert loaded["port"] == 8790
    assert loaded["token"] == "tok_abc"
    clear_state()
    assert load_state() is None

    assert combine_prompt_and_stdin("review", "diff --git") == "review\n\n<stdin>\ndiff --git\n</stdin>"
    assert combine_prompt_and_stdin("", "only stdin") == "only stdin"
    assert format_event_line({"type": "tool_start", "tool": "edit", "args": "a.py"}) == "● edit a.py"
    assert format_event_line({"type": "tool_end", "tool": "edit", "ok": True}) == "✓ edit"
    assert format_event_line({"type": "tool_end", "tool": "edit", "ok": False, "error": "boom"}) == "✗ edit: boom"


def test_updater_check_and_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from cmdai.server_app.updater import apply_update, check_for_updates

    calls: List[List[str]] = []

    def _fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if "rev-list" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="2\n", stderr="")
        if "log" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="abc1234 feat: one\ndef5678 fix: two\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="Already up to date.\n", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    check = check_for_updates(tmp_path, branch="cmdai-code-server")
    assert check["ok"] is True
    assert check["up_to_date"] is False
    assert check["behind"] == 2
    assert len(check["commits"]) == 2

    applied = apply_update(tmp_path, branch="cmdai-code-server", reinstall_deps=True)
    assert applied["ok"] is True
    assert applied["pulled"] is True
    assert applied["deps_updated"] is True
    assert any("pull" in c for c in calls)
    assert any("pip" in c for c in calls)
