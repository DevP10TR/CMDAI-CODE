from cmdai.core.scheduler import (
    LoopScheduler,
    compute_next_cron_run,
    is_valid_cron,
    parse_interval_seconds,
    parse_schedule_spec,
)


def test_interval_and_cron_parsing():
    assert parse_interval_seconds("30s") == 30.0
    assert parse_interval_seconds("5m") == 300.0
    assert parse_interval_seconds("1h30m") == 5400.0
    assert is_valid_cron("*/5 * * * *") is True
    assert is_valid_cron("bad cron") is False

    kind, iv, _ = parse_schedule_spec("in 10m")
    assert kind == "oneshot"
    assert iv == 600.0

    nxt = compute_next_cron_run("*/5 * * * *", now_ts=1700000000.0)
    assert nxt > 1700000000.0


def test_scheduler_lifecycle_and_persistence(tmp_path):
    sched = LoopScheduler(str(tmp_path))
    job = sched.add_job("5m", "check pytest", persistent=True, run_immediately=False, now_ts=1000.0)
    assert job.next_run_at == 1300.0
    assert sched.has_active_loop() is True

    # Not due yet
    assert sched.poll_due_jobs(now_ts=1200.0) == []

    # Due now
    due = sched.poll_due_jobs(now_ts=1300.0)
    assert len(due) == 1
    assert due[0].iteration == 1

    # Overlap skipped while running
    assert sched.poll_due_jobs(now_ts=1301.0) == []

    sched.mark_finished(job.job_id, now_ts=1305.0)
    jobs = sched.list_jobs()
    assert len(jobs) == 1
    assert jobs[0].next_run_at == 1605.0

    # Reload from .cmdaicode/schedules.json
    sched2 = LoopScheduler(str(tmp_path))
    assert len(sched2.list_jobs()) == 1
    assert sched2.remove_job(job.job_id) is True
    assert sched2.has_active_loop() is False


def test_loop_command_doc_and_user_card_args():
    from cmdai.tui.modals.help import COMMANDS_DOC, HELP_CATEGORIES
    from cmdai.tui.widgets.user_card import UserMessageCard

    assert "/loop" in COMMANDS_DOC
    assert any("/loop" in cmds for _cat, cmds in HELP_CATEGORIES)
    card = UserMessageCard("test", turn_id=1, time_str="12:00", timestamp=1000.0)
    assert card.prompt == "test"
