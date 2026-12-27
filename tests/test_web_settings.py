"""The settings page of the web app: same settings as the terminal, and no step limit."""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cmdai.core import session_runtime
from cmdai.core.settings import SettingsManager
from cmdai.desktop_bridge.server import create_app

ROOT = Path(__file__).resolve().parents[1]


def test_settings_are_saved_one_by_one(tmp_path):
    client = TestClient(create_app(app_root=tmp_path, workdir=tmp_path, auth_token="t"), base_url="http://127.0.0.1", headers={"X-CMDAI-Token": "t"})
    before = client.get("/api/settings/general").json()["general_settings"]
    new = {"enable_teams": False, "enable_worktree": True, "auto_compact_threshold": 80, "trim_history": False}
    for field, value in new.items():
        assert before[field] != value
        saved = client.post("/api/settings/general", json={field: value}).json()["general_settings"]
        assert {k for k in saved if saved[k] != before[k]} == {field}
        before = saved
    config = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    # The places where the terminal keeps them.
    assert config["settings"]["enable_teams"] is False and config["settings"]["enable_worktree"] is True
    assert config["session"]["auto_compact_threshold"] == 80 and config["session"]["trim_history"] is False


@pytest.mark.skipif(not (ROOT / "web/ui/index.html").is_file(), reason="the web part is not installed")
def test_every_setting_of_the_page_exists_once():
    html = (ROOT / "web/ui/index.html").read_text(encoding="utf-8")
    script = (ROOT / "web/ui/app.js").read_text(encoding="utf-8")
    tabs = re.findall(r'data-stab="(\w+)"', html)
    assert len(tabs) == len(set(tabs)) == len(re.findall(r'id="stab-(\w+)"', html))
    assert all(f'id="stab-{tab}"' in html for tab in tabs + re.findall(r'openSettingsAtTab\("(\w+)"\)', script))
    assert not re.search(r"set-max-steps|set-subagent-(provider|model)", html + script)


def test_a_reply_has_no_step_limit(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    asked = []

    def _answer(*args, **kwargs):
        asked.append(1)
        return ("done" if len(asked) > 60 else f'<tool:read path="a.txt" offset="{len(asked)}"></tool:read>'), ""

    monkeypatch.setattr(session_runtime, "stream_chat_completion", _answer)
    runtime = session_runtime.SessionRuntime(str(tmp_path), "localllmapi", "m", settings_manager=SettingsManager(str(tmp_path)))
    assert runtime.run_turn("go", max_steps=0) == "done" and len(asked) == 61
