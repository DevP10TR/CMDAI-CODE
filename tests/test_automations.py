import subprocess
import time

import pytest

pytest.importorskip("cmdai_automations", reason="the automations part is not installed")
from cmdai_automations import automations as au


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\nfour\r\nfive\r\n")
    (folder / "gone.txt").write_text("bye")
    (folder / ".env").write_text("SECRET=1")
    return folder


def model(*replies):
    """A model that gives these replies in order and then repeats the last."""
    left = list(replies)
    return lambda *_: ((left.pop(0) if len(left) > 1 else left[0]), "")


def run_once(automation, *replies):
    return au.execute_run(au.start_run(automation.id, spawn=False).id, completion_fn=model(*replies))


WRITE = '<tool:write path="new.txt" content="hello" />'
REPORT = "All good.\n\nWHAT CHANGED:\n- Added a greeting\n- Nothing else"


@pytest.mark.parametrize("text,cron", [
    ("daily 8:00", "0 8 * * *"), ("weekdays 07:30", "30 7 * * 1-5"), ("Mon, Thu 08:00", "0 8 * * 1,4"),
    ("monthly 1 09:05", "5 9 1 * *"), ("hourly", "0 * * * *"), ("*/5 * * * *", "*/5 * * * *"),
])
def test_schedule_words(text, cron):
    normalized, got, _ = au._schedule_parts(text)
    assert got == cron
    assert au.normalize_schedule(normalized) == normalized


@pytest.mark.parametrize("bad", ["tomorrow", "every 5s", "daily 25:00", "monthly 40 08:00"])
def test_bad_schedule(bad):
    with pytest.raises(ValueError):
        au.normalize_schedule(bad)


def test_run_leaves_project_alone_until_applied(project):
    a = au.create_automation("Greet", "say hello", str(project))
    run = run_once(a, WRITE, REPORT)
    assert (run.status, run.apply_state) == ("done", "pending")
    assert run.changes == ["Added a greeting", "Nothing else"]
    assert run.report == "All good."
    assert not (project / "new.txt").exists()
    assert not (au._run_dir(run.id) / "work").exists()

    assert au.apply_run(run.id).apply_state == "applied"
    assert (project / "new.txt").read_text() == "hello"
    assert au.undo_run(run.id).apply_state == "undone"
    assert not (project / "new.txt").exists()


def test_secrets_are_not_copied(project, tmp_path):
    work = tmp_path / "work"
    au._copy_project(project, work, "latest")
    assert (work / "a.txt").read_bytes() == (project / "a.txt").read_bytes()
    assert not (work / ".env").exists()


def test_git_project_respects_ignore_and_last_commit(project, tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=project, check=True,
                       capture_output=True)
    (project / ".gitignore").write_text("build/\n")
    (project / "build").mkdir()
    (project / "build" / "x.bin").write_text("x")
    git("init")
    git("add", "-A")
    git("commit", "-m", "x")
    (project / "later.txt").write_text("later")
    au._copy_project(project, tmp_path / "w1", "latest")
    au._copy_project(project, tmp_path / "w2", "commit")
    assert (tmp_path / "w1" / "later.txt").exists() and not (tmp_path / "w1" / "build").exists()
    assert not (tmp_path / "w2" / "later.txt").exists() and (tmp_path / "w2" / "a.txt").exists()



def test_edits_in_different_places_merge(project):
    a = au.create_automation("Edit", "x", str(project))
    run = run_once(a, WRITE.replace("new.txt", "a.txt").replace("hello", "ONE\ntwo\nthree\nfour\nfive\n"), REPORT)
    new = au._run_dir(run.id) / "new" / "a.txt"
    new.write_bytes(b"ONE\r\ntwo\r\nthree\r\nfour\r\nfive\r\n")
    (project / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\nfour\r\nFIVE\r\n")
    assert au.apply_run(run.id).apply_state == "applied"
    assert (project / "a.txt").read_bytes() == b"ONE\r\ntwo\r\nthree\r\nfour\r\nFIVE\r\n"


def test_conflict_writes_nothing_until_decided(project):
    a = au.create_automation("Edit", "x", str(project))
    run = run_once(a, '<tool:write path="a.txt" content="agent" />', WRITE, REPORT)
    (project / "a.txt").write_text("mine")
    waiting = au.apply_run(run.id)
    assert waiting.apply_state == "pending" and waiting.conflicts == ["a.txt"]
    assert (project / "a.txt").read_text() == "mine" and not (project / "new.txt").exists()
    au.apply_run(run.id, conflict="mine")
    assert (project / "a.txt").read_text() == "mine" and (project / "new.txt").exists()


def test_undo_refuses_after_later_edits(project):
    a = au.create_automation("Greet", "x", str(project), apply="auto")
    run = run_once(a, WRITE, REPORT)
    assert run.apply_state == "applied"
    (project / "new.txt").write_text("edited later")
    with pytest.raises(ValueError):
        au.undo_run(run.id)
    assert (project / "new.txt").read_text() == "edited later"


def test_unreviewed_runs_build_on_each_other(project):
    a = au.create_automation("Weekly", "x", str(project))
    first = run_once(a, WRITE, REPORT)
    second = run_once(a, '<tool:write path="second.txt" content="2" />', REPORT)
    assert au.get_run(first.id).apply_state == "superseded"
    assert {f["path"] for f in second.changed_files} == {"new.txt", "second.txt"}
    au.reject_run(second.id)
    third = run_once(a, '<tool:write path="third.txt" content="3" />', REPORT)
    assert {f["path"] for f in third.changed_files} == {"third.txt"}


def test_read_only_cannot_write_and_nothing_escapes(project, tmp_path):
    a = au.create_automation("Look", "x", str(project), access="read")
    assert run_once(a, WRITE, REPORT).changed_files == []
    outside = tmp_path / "outside.txt"
    b = au.create_automation("Escape", "x", str(project))
    run_once(b, f'<tool:write path="{outside.as_posix()}" content="x" />', REPORT)
    assert not outside.exists()


@pytest.mark.parametrize("command,applied", [("exit 0", True), ("exit 1", False)])
def test_apply_only_when_tests_pass(project, command, applied):
    a = au.create_automation("T", "x", str(project), apply="tests", check=command)
    run_once(a, WRITE, REPORT)
    assert (project / "new.txt").exists() is applied


def test_stuck_agent_is_stopped(project):
    a = au.create_automation("Stuck", "x", str(project))
    run = run_once(a, '<tool:ls path="." />')
    assert run.status == "failed" and "repeating" in run.reason


def test_due_missed_and_single_start(project):
    now = time.time()
    once = au.create_automation("Once", "x", str(project), "daily 08:00")
    skip = au.create_automation("Skip", "x", str(project), "daily 08:00", missed="skip")
    off = au.create_automation("Off", "x", str(project), "daily 08:00", enabled=False)
    for a in (once, skip, off):
        a.next_run_at = now - 7200
        au._save_automation(a)
    started = au.tick(now, spawn=False)
    assert [au.get_run(r).automation_id for r in started] == [once.id]
    assert au.tick(now, spawn=False) == []
    assert au.get_automation(skip.id).next_run_at > now


def test_interrupted_run_continues_from_saved_messages(project):
    a = au.create_automation("Long", "x", str(project))
    run = au.start_run(a.id, spawn=False)

    class Killed(BaseException):
        pass

    calls = []

    def dies(_p, _m, _messages):
        calls.append(1)
        if len(calls) == 2:
            raise Killed
        return WRITE, ""

    with pytest.raises(Killed):
        au.execute_run(run.id, completion_fn=dies)
    au._update_run(run.id, pid=999999999)
    assert au.tick(spawn=False) == [run.id]

    seen = []

    def finishes(_p, _m, messages):
        seen.extend(messages)
        return REPORT, ""

    done = au.execute_run(run.id, completion_fn=finishes)
    assert [f["path"] for f in done.changed_files] == ["new.txt"]
    assert any("new.txt" in str(m.get("content")) for m in seen)


def test_caches_are_not_changes(project, tmp_path):
    work = tmp_path / "work"
    base = au._copy_project(project, work, "latest")
    (work / "src" / "__pycache__").mkdir(parents=True)
    (work / "src" / "__pycache__" / "a.pyc").write_bytes(b"x")
    (work / "src" / "a.py").write_text("x")
    assert [c["path"] for c in au._collect_changes(work, base, "r1")] == ["src/a.py"]


def test_a_run_is_shown_as_a_chat_and_never_saved_as_a_session(project):
    from cmdai.core.sessions import SessionManager
    a = au.create_automation("Chatty", "say hello", str(project))
    shown = au.chat(run_once(a, WRITE, REPORT).id)
    assert (shown["role"], shown["goal"]) == ("Chatty", "say hello")
    assert [e.get("tool") or e["type"] for e in shown["events"]] == ["write", "text"]
    assert shown["events"][0]["target"] == "new.txt" and "Added a greeting" in shown["events"][-1]["content"]
    assert SessionManager(project_dir=str(project)).list_sessions() == []


@pytest.mark.parametrize("left,text", [
    (0, "starts in a moment"), (42, "in 42 s"), (754, "in 12 min 34 s"), (3725, "in 1 h 2 min 5 s"),
    (90061, "in 1 day 1 h 1 min"), (200000, "in 2 days 7 h 33 min")])
def test_countdown(project, left, text):
    a = au.create_automation("A", "x", str(project), "daily 08:00")
    a.next_run_at = 1000.0 + left
    assert au.time_left(a, now=1000.0) == text
    a.enabled = False
    assert au.time_left(a, now=1000.0) == ""


def test_a_passed_date_says_how_long_ago(project):
    import time
    a = au.create_automation("A", "x", str(project), "manual")
    assert au.time_left(a) == ""
    a.schedule = "once 2026-12-27 13:35"
    then = time.mktime((2026, 12, 27, 13, 35, 0, 0, 0, -1))
    assert au.time_left(a, now=then + 3725) == "1 h 2 min 5 s ago"


def test_only_the_newest_run_keeps_its_report(project):
    a = au.create_automation("Tidy", "x", str(project))
    first = run_once(a, WRITE, REPORT)
    second = au.Run(id="failed", automation_id=a.id, name="Tidy", status="failed", report="x", started_at=first.started_at + 0.001,
                    finished_at=first.started_at + 0.002)
    au._save_run(second)
    au._prune_runs(a.id)
    assert au.get_run(first.id).report and (au._run_dir(first.id) / "new").exists()  # still waits for the user
    au.reject_run(first.id)
    third = run_once(a, REPORT)
    for old in (first, second):
        left = au.get_run(old.id)
        assert (left.report, left.changes, left.steps) == ("", [], []) and left.finished_at
        assert [p.name for p in au._run_dir(old.id).iterdir() if p.name in ("base", "new", "backup", "chat.json")] == []
    assert au.last_result(a.id).id == third.id and au.get_run(third.id).report


def test_older_runs_show_the_names_of_their_tools(project):
    a = au.create_automation("Old", "x", str(project))
    au._save_run(au.Run(id="r1", automation_id=a.id, name="Old", status="done", report="fine", steps=["read a.py"]))
    tool, text = au.chat("r1")["events"]
    assert (tool["tool"], tool["target"], text["content"]) == ("read", "a.py", "fine")


@pytest.mark.parametrize("wanted", [True, False])
def test_windows_says_when_it_is_done(project, monkeypatch, wanted):
    from cmdai_automations import background
    told = []
    monkeypatch.setattr(background, "show_message", lambda title, text: told.append((title, text)))
    a = au.create_automation("Loud", "x", str(project), notify=wanted)
    run_once(a, WRITE, REPORT)
    assert told == ([("Loud", "1 file changed, waiting for you.")] if wanted else [])


def test_task_and_name_are_improved(project):
    better = au.improve_task("", "run tst", str(project), "p", "m", completion_fn=model(
        "Sure!", '```json\n{"name": "Run  tests", "prompt": "Run the tests."}\n```'))
    assert better == {"name": "Run tests", "prompt": "Run the tests."}
    with pytest.raises(ValueError):
        au.improve_task("", "x", str(project), "p", "m", completion_fn=model("no", "[]"))


def test_once_starts_on_its_date_and_never_again(project):
    from datetime import datetime
    a = au.create_automation("Once", "x", str(project), "once 2030-05-06 7:30")
    due = datetime(2030, 5, 6, 7, 30).timestamp()
    assert (a.schedule, a.next_run_at) == ("once 2030-05-06 07:30", due)
    assert au.tick(due - 60, spawn=False) == []
    assert len(au.tick(due + 5, spawn=False)) == 1
    assert au.get_automation(a.id).next_run_at == 0
    with pytest.raises(ValueError):
        au.normalize_schedule("once 2030-02-31 08:00")


@pytest.mark.parametrize("schedule,text", [
    ("daily 08:00", "Every day at 08:00"), ("mon,thu 08:00", "Every Monday, Thursday at 08:00"),
    ("monthly 3 08:00", "On day 3 of every month at 08:00"), ("once 2027-01-04 08:00", "Once, on Monday, 4 January 2027 at 08:00"),
    ("weekdays 08:00", "Monday to Friday at 08:00"), ("every 30m", "Every 30m"), ("manual", "Only when you start it"),
    ("0 9 * * 1", "On the cron schedule 0 9 * * 1")])
def test_schedules_in_plain_words(schedule, text):
    assert au.describe_schedule(schedule) == text


def test_start_during_a_run_waits_for_it(project):
    a = au.create_automation("Long", "x", str(project), "daily 08:00")
    due = au.get_automation(a.id).next_run_at
    first = au.tick(due + 1, spawn=False)
    au._update_run(first[0], pid=__import__("os").getpid())
    au.update_automation(a.id, schedule="every 5m")
    item = au.get_automation(a.id)
    item.next_run_at = due + 60
    au._save_automation(item)
    assert au.tick(due + 61, spawn=False) == [] and au.get_automation(a.id).queued
    assert "right after the current run" in au.outlook(au.get_automation(a.id), True)
    assert au.tick(due + 90, spawn=False) == []
    au._update_run(first[0], status="done", finished_at=due + 100)
    assert len(au.tick(due + 101, spawn=False)) == 1
    assert not au.get_automation(a.id).queued


def test_missed_start_is_in_the_history(project):
    a = au.create_automation("Off", "x", str(project), "daily 08:00", missed="skip")
    due = a.next_run_at
    assert au.tick(due + 7200, spawn=False) == []
    (run,) = au.list_runs(a.id)
    assert (run.status, run.started_at) == ("skipped", due) and "off" in au.outcome_text(run)
    assert au.unseen_runs() == []
    with pytest.raises(ValueError):
        au.chat(run.id)


@pytest.mark.parametrize("change,text", [
    ({"enabled": False}, "Paused"), ({"next_run_at": 0.0}, "Run now"), ({"next_run_at": 1090.0}, "Starts in 2 min, if CMDAI"),
    ({"workdir": "/no/such"}, "folder is gone"), ({"next_run_at": 0.0, "schedule": "once 2020-01-01 08:00"}, "has passed")])
def test_outlook_says_what_will_happen(project, change, text):
    a = au.create_automation("A", "x", str(project), "manual")
    for key, value in change.items():
        setattr(a, key, value)
    assert text in au.outlook(a, now=1000.0)
    assert "is open" not in au.outlook(a, background=True, now=1000.0)


def test_background_entry_is_valid_and_checks(project, monkeypatch):
    import xml.etree.ElementTree as ET
    from cmdai_automations import background
    root = ET.fromstring(background.task_xml().replace(' encoding="UTF-16"', ""))
    code = next(e.text for e in root.iter() if e.tag.endswith("Arguments"))
    assert code.startswith('-c "import sys') and code.count('"') == 2
    au.create_automation("A", "x", str(project), "daily 08:00")
    called = []
    monkeypatch.setattr(au, "tick", lambda: called.append(1))
    background.check()
    assert called and background.last_check()


@pytest.mark.parametrize("answer", ["Connection error: refused", "\u26a0 API Error [401]: bad key"])
def test_model_that_does_not_answer_is_a_failed_run(project, answer):
    a = au.create_automation("Down", "x", str(project))
    run = run_once(a, answer)
    assert run.status == "failed" and answer in run.reason and answer in au.outcome_text(run)
