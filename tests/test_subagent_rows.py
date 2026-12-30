"""Rows of background subagents in the real app: each one closes when its own work ends."""

import asyncio
import json
import os
import subprocess
from unittest.mock import patch

from cmdai.agent.tasks import BackgroundTaskManager
from cmdai.core.providers import _finalize_accumulated_tool_calls
from cmdai.tui.widgets import StepGroup, ToolBlock

from test_chat_stability import STREAM, _until, make_app  # noqa: F401

ROLES = ["Jets", "Planes", "Airport"]


class Worker:
    """Stands in for the process that runs a batch of subagents."""

    jobs = []
    real = subprocess.Popen

    def __new__(cls, args, *rest, **kwargs):
        if "cmdai.agent.subagents.worker_proc" not in args:
            return cls.real(args, *rest, **kwargs)
        return super().__new__(cls)

    def __init__(self, args, *rest, **kwargs):
        self.dir, self.code = args[-1], None
        with open(os.path.join(self.dir, "job.json"), encoding="utf-8") as fh:
            self.sids = [c["_sid"] for c in json.load(fh)["calls"]]
        Worker.jobs.append(self)

    def poll(self):
        return self.code

    def terminate(self):
        self.code = 1

    kill = terminate

    def wait(self, timeout=None):
        return self.code

    def write(self, name, data):
        tmp = os.path.join(self.dir, name + ".new")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, os.path.join(self.dir, name))

    def status(self, done):
        self.write("status.json", {"agents": {
            sid: {"live_tool": "Thinking", "elapsed": 5.0, "running": role not in done,
                  "status": "completed" if role in done else "running"}
            for sid, role in zip(self.sids, ROLES)
        }})

    def finish(self):
        self.write("result.json", {"success": True, "subagents": [
            {"subagent_id": sid, "role": role, "status": "completed", "summary": f"Report of {role}", "elapsed": 9.0}
            for sid, role in zip(self.sids, ROLES)
        ]})
        self.code = 0


def _model(sent):
    def fake(*args, messages=None, on_token=None, on_usage=None, **kwargs):
        sent.append(json.dumps(messages))
        out = []
        if len(sent) == 1:
            raw = json.dumps({"background": True, "subagents": [{"name": r, "task": f"Build {r}"} for r in ROLES]})
            usage = {}
            _finalize_accumulated_tool_calls({0: {"id": "c1", "name": "subagent", "arguments": raw}}, out, usage, on_token)
            on_usage(usage)
        else:
            out.append("All set.")
            on_token("All set.")
        return "".join(out), ""
    return fake


def test_a_finished_subagent_does_not_wait_for_the_others(make_app, monkeypatch):  # noqa: F811
    sent = []
    mgr = BackgroundTaskManager()
    monkeypatch.setattr(BackgroundTaskManager, "_instance", mgr)
    monkeypatch.setattr(subprocess, "Popen", Worker)
    Worker.jobs = []

    async def go():
        app = make_app()
        with patch(STREAM, _model(sent)):
            async with app.run_test(size=(110, 40)) as pilot:
                app._handle_submit("Build an air show", from_hero=True)
                await _until(pilot, lambda: Worker.jobs and len(sent) >= 2, 20)
                (job,) = Worker.jobs
                job.status(done=[])
                rows = {b.subagent_role: b for b in app.query(ToolBlock) if b.subagent_role}
                assert sorted(rows) == sorted(ROLES)
                line = app.query(StepGroup).first()
                await _until(pilot, lambda: "3 in background" in line.label().plain)
                assert not any(b.display for b in rows.values()), "inside the closed line"

                job.status(done=["Planes", "Airport"])
                await _until(pilot, lambda: not rows["Planes"].tool_running)
                await pilot.pause(0.5)
                assert "1 in background" in line.label().plain
                for role in ("Planes", "Airport"):
                    text = str(rows[role].header_widget.render())
                    assert "background" not in text and "Thinking" not in text
                assert [s["role"] for s in mgr.list_subagents() if s["status"] == "running"] == ["Jets"]
                assert not mgr.has_finished_notifications(), "no report without its text"

                job.finish()
                await _until(pilot, lambda: not rows["Jets"].tool_running)
                await _until(pilot, lambda: any("Report of Planes" in s for s in sent), 20)
                assert "background" not in line.label().plain
                assert rows["Planes"].result_data["summary"] == "Report of Planes"
                app.abort_requested = True

    asyncio.run(go())


def test_a_reopened_chat_shows_no_dead_subagent_as_working(make_app, monkeypatch):  # noqa: F811
    mgr = BackgroundTaskManager()
    monkeypatch.setattr(BackgroundTaskManager, "_instance", mgr)

    def item(sid, status):
        return {"kind": "subagent", "subagent_id": sid, "role": sid, "is_backgrounded": True,
                "agent": {"subagent_id": sid, "status": status, "is_backgrounded": True, "summary": "x"}}

    async def go():
        app = make_app()
        async with app.run_test(size=(110, 40)) as pilot:
            app.current_session_id = "s1"
            for sid in ("live", "ended"):
                mgr.register_subagent(sid, sid, "task", background=True, session_id="s1")
            mgr.mark_subagent_done("ended")
            app._replay_transcript([
                {"kind": "user", "text": "Go"},
                item("live", "running"), item("ended", "running"), item("lost", "running"), item("old", "completed"),
            ])
            await pilot.pause(0.5)
            rows = {b.subagent_role: b for b in app.query(ToolBlock) if b.subagent_role}
            assert {role: b.tool_running for role, b in rows.items()} == {
                "live": True, "ended": False, "lost": False, "old": False,
            }
            assert rows["lost"].subagent_status == "cancelled"
            assert rows["live"].subagent_id == "live"

    asyncio.run(go())
