"""Checkpoint diffs in separate files, cheap session saves, lazy start-up."""

import json
import os
import subprocess
import sys
import threading
import time


from cmdai.core.checkpoints import CheckpointManager
from cmdai.core.sessions import SessionManager


def _legacy_store(wd, count=3):
    folder = wd / ".cmdai_code_project" / "checkpoints"
    folder.mkdir(parents=True)
    entries = [
        {"id": f"cp_{i}", "prompt": f"p{i}", "timestamp": float(i), "files_changed": ["a.py"],
         "stats": {"added": 1, "removed": 0}, "diff": f"+zażółć {i}\r\n+x", "is_active": i == 0}
        for i in range(count)
    ]
    meta = folder / "checkpoints.json"
    meta.write_text(json.dumps({"active_id": "cp_0", "checkpoints": entries}), encoding="utf-8")
    return meta, entries


def test_old_checkpoints_are_moved_without_losing_a_diff(tmp_path):
    meta, entries = _legacy_store(tmp_path)
    original = meta.read_bytes()
    (tmp_path / "a.py").write_text("1", encoding="utf-8")
    mgr = CheckpointManager(str(tmp_path))
    assert [mgr.load_diff(c) for c in mgr.list_checkpoints()] == [e["diff"] for e in entries]

    new = mgr.create_checkpoint("next")
    again = CheckpointManager(str(tmp_path))
    listed = again.list_checkpoints()
    assert [c.id for c in listed] == [new.id, "cp_0", "cp_1", "cp_2"]
    assert all(c.diff == "" for c in listed)
    assert [again.load_diff(c) for c in listed[1:]] == [e["diff"] for e in entries]
    assert (meta.parent / "checkpoints.json.old-format.bak").read_bytes() == original


def test_failed_diff_write_keeps_the_old_file(tmp_path, monkeypatch):
    meta, entries = _legacy_store(tmp_path)
    original = meta.read_bytes()

    def fail(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(CheckpointManager, "_write_atomic", staticmethod(fail))
    CheckpointManager(str(tmp_path)).create_checkpoint("next")
    assert meta.read_bytes() == original


def test_only_diffs_of_dropped_checkpoints_are_removed(tmp_path):
    _legacy_store(tmp_path, count=50)
    mgr = CheckpointManager(str(tmp_path))
    mgr.create_checkpoint("one more")
    ids = {c.id for c in mgr.list_checkpoints()}
    assert len(ids) == 50 and "cp_49" not in ids
    assert not os.path.exists(mgr._diff_file("cp_49")) and os.path.exists(mgr._diff_file("cp_48"))


def test_repeated_save_does_not_read_the_session_back(tmp_path, monkeypatch):
    monkeypatch.setenv("CMDAI_SESSIONS_DIR", str(tmp_path / "s"))
    mgr = SessionManager(project_dir=str(tmp_path))
    msgs = [{"role": "user", "content": "zażółć\n\"x\""}, {"role": "assistant", "content": "ok"}]
    assert mgr.save_session("session_1700000000", msgs, "m", title="T", named_by_model=True, todo_list=["a"])
    first = mgr.load_session("session_1700000000")

    loads = []
    real = SessionManager.load_session
    monkeypatch.setattr(SessionManager, "load_session", lambda self, sid: loads.append(sid) or real(self, sid))
    mgr.save_session("session_1700000000", msgs, "m", title="T")
    assert loads == []
    second = real(mgr, "session_1700000000")
    for key in ("created_at", "last_written_ts", "named_by_model", "todo_list", "messages"):
        assert second[key] == first[key]

    # Changed by someone else: the cached fields are not used any more.
    path = os.path.join(mgr.repo_sessions_dir, "session_1700000000.json")
    second["todo_list"] = ["other"]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(second, f)
    mgr.save_session("session_1700000000", msgs, "m", title="T")
    assert loads and real(mgr, "session_1700000000")["todo_list"] == ["other"]


def test_waiting_saves_are_merged_and_the_last_state_is_written():
    from cmdai.tui.app_parts.sessions_mixin import SessionsMixin

    gate, saved = threading.Event(), []

    class Manager:
        def save_session(self, **data):
            gate.wait(5)
            saved.append((data["session_id"], data["n"]))

    app = SessionsMixin.__new__(SessionsMixin)
    app.session_manager = Manager()
    app._queue_session_save({"session_id": "a", "n": 0})
    time.sleep(0.1)
    for n in range(1, 20):
        app._queue_session_save({"session_id": "a", "n": n})
    app._queue_session_save({"session_id": "b", "n": 1})
    assert app._wait_for_session_saves(0.05) is False
    gate.set()
    assert app._wait_for_session_saves(5) is True
    assert saved == [("a", 0), ("a", 19), ("b", 1)]


def test_heavy_packages_are_not_loaded_at_start():
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    code = (
        "import sys, cmdai.tui.app;"
        "print([m for m in ('requests','numpy','gguf','llama_cpp') if m in sys.modules]);"
        "from cmdai import CMDAIClient; from cmdai.core import providers;"
        "print(providers.requests.exceptions.Timeout.__name__)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PYTHONPATH": src}, cwd=os.path.expanduser("~"))
    assert out.stdout.split("\n")[:2] == ["[]", "Timeout"], out.stderr
