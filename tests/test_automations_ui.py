import asyncio

import pytest
from textual.app import App

pytest.importorskip("cmdai_automations", reason="the automations part is not installed")
from cmdai_automations import automations as au
from cmdai_automations.window import (
    AutomationFormModal, AutomationNoticeModal, AutomationsModal, _CalendarModal, _FolderModal, _SendModal, _DetailModal, _TimeModal, join_schedule, use_style,
    split_schedule, _HELP, OLD_REPEAT, REPEAT,
)
from cmdai.tui.modals.subagent_chat import SubagentChatModal
from cmdai_automations.review import ReviewApp, ReviewPane, ReviewScreen


@pytest.fixture
def automation(tmp_path):
    (tmp_path / "p").mkdir()
    return au.create_automation("Weekly update", "update packages", str(tmp_path / "p"), "mon 08:00")


def drive(screen, steps):
    async def _run():
        app = App()
        async with app.run_test(size=(110, 45)) as pilot:
            closed = []
            use_style(app)
            app.push_screen(screen, closed.append)
            await pilot.pause()
            await steps(app, pilot)
            return closed
    return asyncio.run(_run())


def keys(page, section):
    return [item[0] for item in page.query_one(section).items]


async def open_detail(app, pilot, key):
    highlight(app.screen, "#mine", key)
    await pilot.press("enter")
    await pilot.pause()
    assert isinstance(app.screen, _DetailModal)
    return app.screen


async def open_page(app, pilot, section, key):
    """The settings of an existing automation."""
    await press(pilot, await open_detail(app, pilot, key), "edit")
    await pilot.pause()
    assert isinstance(app.screen, AutomationFormModal)
    return app.screen


async def open_new(app, pilot):
    await pilot.press("tab")
    await pilot.pause(0.1)
    assert isinstance(app.screen, AutomationFormModal) and app.screen.is_new
    return app.screen


def buttons(page):
    return [b.key for b in page.query("_Button") if b.display]


async def press(pilot, page, key):
    next(b for b in page.query("_Button") if b.display and b.key == key).focus()
    await pilot.press("enter")
    await pilot.pause()


def highlight(page, section, key):
    rows = page.query_one(section)
    rows.focus()
    rows.highlighted = keys(page, section).index(key)


async def write(pilot, page, text):
    page.query_one("#f-prompt").text = text
    await pilot.pause()


def test_page_shows_everything_and_saves_at_once(automation):
    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        assert page.focused.id == "f-name"
        assert keys(page, "#when") == ["repeat", "days", "time"]
        assert keys(page, "#how") == ["project", "workdir", "where", "model", "access", "apply", "notify"]
        assert buttons(page) == ["save"]
        assert all("\n" not in str(r.get_option_at_index(i).prompt) for r in page.query("_Rows") for i in range(r.option_count))
        highlight(page, "#how", "apply")
        await pilot.press("enter", "down", "enter")
        await pilot.pause()
        assert au.get_automation(automation.id).apply == "tests"
        assert page.focused.key == "apply"
        assert _HELP["apply"] in str(page.query_one("#automations-help").render())
        page.query_one("#f-name").value = "New name"
        await write(pilot, page, "do something else")
        await press(pilot, page, "save")
        saved = au.get_automation(automation.id)
        assert (saved.name, saved.prompt) == ("New name", "do something else")
        detail = app.screen
        assert isinstance(detail, _DetailModal) and buttons(detail) == ["run", "edit", "pause", "delete"]
        await press(pilot, detail, "pause")
        assert not au.get_automation(automation.id).enabled and "resume" in buttons(detail)
        await press(pilot, detail, "resume")
        assert au.get_automation(automation.id).enabled
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen.query_one("#mine").key == automation.id
    drive(AutomationsModal(automation.workdir), steps)


def test_delete_button_asks_first(automation):
    async def steps(app, pilot):
        mine = app.screen
        page = await open_detail(app, pilot, automation.id)
        await press(pilot, page, "delete")
        assert app.screen is not page and au.get_automation(automation.id)
        app.screen.dismiss(True)
        await pilot.pause()
        await pilot.pause()
        assert app.screen is mine and au.list_automations() == [] and keys(mine, "#mine") == ["new"]
    drive(AutomationsModal(automation.workdir), steps)


def test_how_often_offers_four_choices_and_custom_opens_the_calendar(automation):
    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        highlight(page, "#when", "repeat")
        await pilot.press("enter")
        await pilot.pause()
        assert list(app.screen.names) == ["once", "daily", "weekly", "monthly"]
        await pilot.press("up", "up", "enter")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, _CalendarModal)
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen is page and au.get_automation(automation.id).schedule.startswith("once ")
        highlight(page, "#when", "time")
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, _TimeModal)
        await pilot.press("right", "down", "enter", "right", "right", "enter")
        await pilot.pause()
        assert page.when["time"] == "15:10"
        await pilot.press("enter")
        await pilot.pause()
        days = app.screen.query_one("#calendar-days")
        await pilot.click(days, offset=(6 * 5 + 2, 1))
        await pilot.click(days, offset=(6 * 3 + 2, 8))
        await pilot.pause()
        assert page.when["time"] == "05:45"
    drive(AutomationsModal(automation.workdir), steps)


def test_older_schedules_are_still_shown(automation):
    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        for text, rows in {"every 45m": ["repeat", "every"], "0 9 * * 1-5": ["repeat"], "manual": ["repeat"],
                           "mon,thu 08:00": ["repeat", "days", "time"], "weekdays 08:00": ["repeat", "time"]}.items():
            page.when = split_schedule(text)
            page.redraw()
            assert keys(page, "#when") == rows
            assert page.when["repeat"] in OLD_REPEAT and len(page._names("repeat")) == 5
    drive(AutomationsModal(automation.workdir), steps)


def test_place_picker_ends_with_connecting(automation):
    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        highlight(page, "#how", "where")
        await pilot.press("enter")
        await pilot.pause()
        assert list(app.screen.names) == ["local", "connect", "servers"]
    drive(AutomationsModal(automation.workdir), steps)


def test_connecting_a_server(automation, monkeypatch):
    from cmdai_automations import servers, window
    done = []
    monkeypatch.setattr(servers, "key_line", lambda: "echo key")
    monkeypatch.setattr(servers, "connect", lambda address: done.append(address) or address)
    monkeypatch.setattr(servers, "preview", lambda i, address: {"files": ["a"], "skipped": [], "bytes": 1, "folder": "app",
                                                               "repo": address, "provider": "p", "workdir": automation.workdir})
    monkeypatch.setattr(servers, "move_to_server", lambda *a: done.append(a))
    monkeypatch.setattr(window, "copy_text_to_clipboard", done.append)

    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)

        async def until(kind):
            for _ in range(60):
                await pilot.pause(0.05)
                if type(app.screen).__name__ == kind:
                    return
            raise AssertionError(type(app.screen).__name__)

        page._choose_server()
        await until("_PickModal")
        app.screen.dismiss("new")
        await until("_FormModal")
        await pilot.press("ctrl+y", "enter")  # Nothing typed yet, so it stays open.
        assert type(app.screen).__name__ == "_FormModal"
        await pilot.press("m", "e", "down")
        await pilot.press(*["full_stop" if c == "." else c for c in "example.com"], "enter")
        await until("_SendModal")
        app.screen.dismiss("send")
        for _ in range(60):
            await pilot.pause(0.05)
            if len(done) == 3:
                break
        assert done == ["echo key", "me@example.com", (automation.id, automation.workdir, "me@example.com")]
    drive(AutomationsModal(automation.workdir), steps)


@pytest.mark.parametrize("where", ["local", "github", "server"])
def test_deleting_also_takes_it_off_the_other_place_at_once(automation, monkeypatch, where):
    monkeypatch.setattr(au, "connected_places", lambda: [("github:me", ""), ("server:me@example.com", "")])
    au.update_automation(automation.id, where=where, account={"server": "me@example.com", "github": "me"}.get(where, ""))
    told = []
    from cmdai_automations import window
    monkeypatch.setattr(window.cloud, "sync_in_background", lambda: told.append(au.get_automation(automation.id)))

    async def steps(app, pilot):
        await open_detail(app, pilot, automation.id)
        app.screen.press("delete")
        await pilot.pause()
        await pilot.press("enter")  # "Cancel" comes first.
        await pilot.pause()
        assert au.get_automation(automation.id) and not told
        app.screen.press("delete")
        await pilot.pause()
        await pilot.press("right", "enter")
        await pilot.pause()
        assert au.get_automation(automation.id) is None
        assert told == ([] if where == "local" else [None])
    drive(AutomationsModal(automation.workdir), steps)


def test_arrows_walk_through_the_whole_page(automation):
    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        seen = []
        for _ in range(30):
            now = page.focused.key if hasattr(page.focused, "key") else page.focused.id
            if now == "save":
                break
            assert now not in seen
            seen.append(now)
            await pilot.press("down")
        assert seen == ["f-name", "f-prompt"] + keys(page, "#when") + keys(page, "#how")
        for _ in range(len(seen)):
            await pilot.press("up")
        assert page.focused.id == "f-name"
        await pilot.press("down", "down")
        marked = [r.id for r in page.query("_Rows") for i in range(r.option_count)
                  if any(c in str(r.get_option_at_index(i).prompt) for c in "↵")]
        assert marked == ["when"]
    drive(AutomationsModal(automation.workdir), steps)


def test_create_manually_with_choices_only(tmp_path):
    async def steps(app, pilot):
        page = await open_new(app, pilot)
        assert buttons(page) == ["improve", "create"] and page.focused.id == "f-name"
        await press(pilot, page, "create")
        assert app.screen is page and page.problem and page.focused.id == "f-prompt"
        page.query_one("#f-name").value = "Checks"
        await write(pilot, page, "Run the tests")
        highlight(page, "#when", "repeat")
        await pilot.press("enter", "down", "enter")
        await pilot.pause()
        assert page.when["repeat"] == "weekly"
        highlight(page, "#when", "days")
        await pilot.press("enter", "down", "down", "enter")
        await pilot.pause()
        assert app.screen is page and page.when["days"] == ["wed"]
        highlight(page, "#how", "notify")
        await pilot.press("right")
        await pilot.pause()
        await press(pilot, page, "create")
        saved = au.list_automations()[0]
        assert (saved.name, saved.schedule, saved.model) == ("Checks", "wed 09:00", "mod")
        assert (saved.notify, saved.where) == (False, "local")
        assert app.screen.automation_id == saved.id
    drive(AutomationsModal(str(tmp_path), "prov", "mod"), steps)


@pytest.mark.parametrize("existing", [True, False])
def test_improve_rewrites_task_and_name_and_can_be_taken_back(automation, monkeypatch, existing):
    monkeypatch.setattr(au, "improve_task", lambda *_: {"name": "Run tests", "prompt": "Run the tests."})
    au.update_automation(automation.id, provider="prov", model="mod")

    async def steps(app, pilot):
        page = await (open_page(app, pilot, "#mine", automation.id) if existing else open_new(app, pilot))
        page.query_one("#f-prompt").text = "run tst"
        before = page._texts()
        page.query_one("#f-prompt").focus()
        await pilot.press("down")
        assert page.focused.id == "b-improve"
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert page._texts() == {"name": "Run tests", "prompt": "Run the tests."} and not page.busy
        assert app.screen is page and page.note
        if existing:
            assert au.get_automation(automation.id).prompt == "Run the tests."
        await pilot.press("right", "enter")
        await pilot.pause()
        assert page._texts() == before and "original" not in buttons(page)
        if existing:
            assert au.get_automation(automation.id).prompt == "run tst"
        await pilot.press("down")
        assert page.focused.id == "when"
        await pilot.press("up")
        assert page.focused.id == "b-improve"
    drive(AutomationsModal(automation.workdir, "prov", "mod"), steps)


def test_improve_needs_a_model_and_shows_its_error(automation, monkeypatch):
    def fail(*_):
        raise RuntimeError("Connection error: refused")
    monkeypatch.setattr(au, "improve_task", fail)

    async def steps(app, pilot):
        page = await open_new(app, pilot)
        assert "improve" not in buttons(page)
        page.values.update(provider="prov", model="mod")
        page.redraw()
        await press(pilot, page, "improve")
        assert page.problem and page.focused.id == "f-prompt"
        page.query_one("#f-prompt").text = "x"
        await press(pilot, page, "improve")
        await pilot.pause(0.3)
        assert "refused" in page.problem and not page.busy
    drive(AutomationsModal(automation.workdir), steps)


def test_model_can_be_chosen(automation):
    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        highlight(page, "#how", "model")
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert type(app.screen).__name__ == "ModelSelectModal"
    drive(AutomationsModal(automation.workdir), steps)


def test_every_row_is_explained_and_reports_hide_change_options(tmp_path):
    async def steps(app, pilot):
        page = await open_new(app, pilot)
        for repeat in {**REPEAT, **OLD_REPEAT}:
            page._set("repeat", repeat)
            assert set(keys(page, "#when")) <= set(_HELP)
        assert set(keys(page, "#how")) <= set(_HELP)
        page._set("access", "read")
        assert "apply" not in keys(page, "#how")
    drive(AutomationsModal(str(tmp_path), "prov", "mod"), steps)


def test_choosing_github_first_asks_to_connect(tmp_path):
    async def steps(app, pilot):
        page = await open_new(app, pilot)
        await write(pilot, page, "Run the tests")
        highlight(page, "#how", "where")
        await pilot.press("enter", "down", "enter")
        await pilot.pause()
        await press(pilot, page, "create")
        await pilot.pause(0.3)
        assert au.list_automations()[0].where == "local"
        assert list(app.screen.names) == ["github-token"]
    drive(AutomationsModal(str(tmp_path), "prov", "mod"), steps)


@pytest.mark.parametrize("text", ["manual", "daily 08:00", "weekdays 07:30", "mon,thu 08:00", "monthly 3 09:05", "once 2030-05-06 07:30",
                                  "every 30m", "every 45m", "*/5 * * * *"])
def test_schedule_survives_the_form(text):
    assert join_schedule(split_schedule(text)) == text


def test_notice_is_a_list_like_the_changelog(automation):
    runs = [au.Run(id=str(i), automation_id=automation.id, name=f"Run {i}", status="done",
                   changes=[f"change {i}"], finished_at=1) for i in range(2)]
    for run in runs:
        au._save_run(run)
    modal = AutomationNoticeModal(runs)

    async def steps(app, pilot):
        rows = [str(modal.listing.get_option_at_index(i).prompt) for i in range(2)]
        assert "Run 0" in rows[0] and "Run 1" in rows[1] and "change 0" not in rows[0] and "$" not in "".join(rows)
        await pilot.press("down", "enter")
        await pilot.pause()
        report = app.screen
        assert report.run_shown is runs[1]
        assert "change 1" in "".join(str(line.text) for line in report.query_one("#releases-body").render_lines(report.query_one("#releases-body").size.region))
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, SubagentChatModal) and app.screen.agents[0]["role"] == "Run 1"
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is report
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is modal
    drive(modal, steps)


def test_tabs_keep_an_unfinished_automation(automation):
    async def steps(app, pilot):
        mine = app.screen
        page = await open_new(app, pilot)
        await write(pilot, page, "half a thought")
        page._set("apply", "auto")
        await pilot.press("tab")
        await pilot.pause()
        assert app.screen is mine
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen.automation_id == automation.id
        page = await open_new(app, pilot)
        assert page.is_new and page.query_one("#f-prompt").text == "half a thought"
        assert page.values["apply"] == "auto" and "apply" in page.touched
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is mine
    drive(AutomationsModal(automation.workdir), steps)


def test_date_is_picked_in_a_calendar(automation):
    from datetime import date, timedelta

    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        page._set("repeat", "once")
        tomorrow = date.today() + timedelta(days=1)
        highlight(page, "#when", "date")
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, _CalendarModal)
        await pilot.press("up", "up")
        assert app.screen.day == date.today()  # never in the past
        await pilot.press("right", "down", "enter")
        await pilot.pause()
        expected = tomorrow + timedelta(days=7)
        assert au.get_automation(automation.id).schedule == f"once {expected} 08:00"
        assert page.focused.key == "date"
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("pagedown")
        window, days = app.screen, app.screen.query_one("#calendar-days")
        row, column = next((r, c) for r, week in enumerate(window._weeks()) for c, d in enumerate(week) if d == 15)
        year, month = window.day.year, window.day.month
        await pilot.click(days, offset=(column * 6 + 2, row + 1))
        await pilot.pause()
        assert page.when["date"] == date(year, month, 15).isoformat()
        page._set("repeat", "monthly")
        highlight(page, "#when", "day")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
        assert au.get_automation(automation.id).schedule == "monthly 8 08:00"
    drive(AutomationsModal(automation.workdir), steps)


def test_folder_comes_from_the_window_of_windows(automation, tmp_path, monkeypatch):
    from cmdai.core import folder_window
    from cmdai_automations import background
    answers = iter(["", str(tmp_path), None])
    monkeypatch.setattr(background, "supported", lambda: True)
    monkeypatch.setattr(folder_window, "ask_folder", lambda start: next(answers))

    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        highlight(page, "#how", "workdir")
        for expected in (automation.workdir, str(tmp_path)):  # cancelled, then chosen
            await pilot.press("enter")
            await pilot.pause(0.2)
            assert app.screen is page and au.get_automation(automation.id).workdir == expected
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert isinstance(app.screen, _FolderModal)  # that window could not open
    drive(AutomationsModal(automation.workdir), steps)


def test_folder_is_picked_like_in_an_explorer(automation, tmp_path, monkeypatch):
    from cmdai_automations import background
    monkeypatch.setattr(background, "supported", lambda: False)
    (tmp_path / "shop" / "api").mkdir(parents=True)

    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        highlight(page, "#how", "workdir")
        await pilot.press("enter")
        await pilot.pause()
        window = app.screen
        assert isinstance(window, _FolderModal)
        await pilot.press("left")
        assert window.folder == str(tmp_path) and window.entries[int(window.selected()[1:])][0] == "p"
        await pilot.press(*"sho", "enter", "down", "down", "right")
        assert window.folder == str(tmp_path / "shop" / "api")
        await pilot.press("enter")
        await pilot.pause()
        assert au.get_automation(automation.id).workdir == str(tmp_path / "shop" / "api")
    drive(AutomationsModal(automation.workdir), steps)


def test_many_files_can_be_shown_before_sending():
    plan = {"files": [f"f{i}" for i in range(1500)], "skipped": [".env", "key.pem"], "bytes": 5, "folder": "app", "repo": "me/x", "provider": "p"}

    async def steps(app, pilot):
        await pilot.press("enter")
        await pilot.pause()
    assert drive(_SendModal(plan), steps) == ["send"]


def test_running_shows_only_the_time_and_can_be_stopped(automation):
    import os
    run = au.Run(id="r1", automation_id=automation.id, name="Weekly update", pid=os.getpid())
    au._save_run(run)

    async def steps(app, pilot):
        row = str(app.screen.query_one("#mine").get_option_at_index(0).prompt)
        assert "Running, " in row
        page = await open_detail(app, pilot, automation.id)
        assert "Running, " in str(page.query_one("#live").render())
        await press(pilot, page, "stop")
        assert (au._run_dir("r1") / "stop").exists()
        au._update_run("r1", status="stopped", reason="Stopped by the user.", finished_at=run.started_at + 60)
        page.redraw()
        assert "Running" not in str(page.query_one("#live").render()) and keys(page, "#runs") == ["r1"]
        assert "Stopped by the user" in page.query_one("#report").text and not page.query_one("#waiting").display
        highlight(page, "#last", "chat")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, SubagentChatModal)
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is page and page.focused.key == "chat"
    drive(AutomationsModal(automation.workdir), steps)


def waiting_run(automation, count=80):
    folder = au._run_dir("r1")
    for side, end in (("base", "old"), ("new", "new")):
        (folder / side / "src").mkdir(parents=True)
        (folder / side / "src" / "a.py").write_text("".join(f"line {i}\n" for i in range(count)) + f"\t[b]{end}[/b]\n", encoding="utf-8")
    (folder / "new" / "notes.txt").write_text("x" * 300 + "\n-- end\n", encoding="utf-8")
    au._save_run(au.Run(id="r1", automation_id=automation.id, name="Weekly update", status="done", apply_state="pending",
                        report="**Done.** " + "word " * 60 + "last", changes=["fixed"], started_at=1, finished_at=9,
                        changed_files=[{"path": "src/a.py", "status": "M"}, {"path": "notes.txt", "status": "A"}]))


def in_the_app(monkeypatch):
    """Without a second window, so the editor opens on top."""
    from cmdai_automations import window
    monkeypatch.setattr(window, "_EDITORS", {})


async def open_editor(app, pilot, automation):
    page = await open_detail(app, pilot, automation.id)
    assert page.focused.id == "waiting" and keys(page, "#waiting") == ["view"]
    assert "diff editor" in str(page.query_one("#automations-help").render())
    await pilot.press("enter")
    await pilot.pause(0.3)
    assert isinstance(app.screen, ReviewScreen)
    return page, app.screen


def choices(editor):
    return [str(b.label) for b in editor.query("Button") if b.display]


@pytest.mark.parametrize("pressed,state", [(["r", "y"], "rejected"), (["s"], "applied"), (["r", "escape", "escape"], "pending")])
def test_changes_are_decided_in_the_diff_editor(automation, monkeypatch, pressed, state):
    waiting_run(automation)
    in_the_app(monkeypatch)
    monkeypatch.setattr(au, "apply_run", lambda id, conflict="": au._update_run(id, apply_state="applied"))

    async def steps(app, pilot):
        page, editor = await open_editor(app, pilot, automation)
        pane = editor.query_one(ReviewPane)
        assert choices(editor) == ["Save to my project (S)", "Reject (R)"]
        assert pane._files == [("src/a.py", "M"), ("notes.txt", "A")]
        assert (pane.last_diff_data["relpath"], pane.current_added, pane.current_deleted) == ("src/a.py", 1, 1)
        await pilot.press("down")
        await pilot.pause(0.2)
        assert (pane.last_diff_data["relpath"], pane.current_added, pane.current_deleted) == ("notes.txt", 2, 0)
        await pilot.press(*pressed)
        await pilot.pause(0.2)
        assert app.screen is page and au.get_run("r1").apply_state == state
        assert page.query_one("#waiting").display is (state == "pending")
        assert ("undo" in keys(page, "#last")) is (state == "applied")
    drive(AutomationsModal(automation.workdir), steps)


def test_conflict_stays_open_with_both_versions(automation, monkeypatch):
    waiting_run(automation)
    in_the_app(monkeypatch)
    monkeypatch.setattr(au, "apply_run", lambda id, conflict="": au._update_run(
        id, **({"apply_state": "applied", "conflicts": []} if conflict == "theirs" else {"conflicts": ["src/a.py"]})))

    async def steps(app, pilot):
        page, editor = await open_editor(app, pilot, automation)
        await pilot.click("#diff-keep")
        await pilot.pause(0.2)
        assert app.screen is editor and choices(editor) == [
            "Save, keep my lines (S)", "Reject (R)", "Save, use the agent's lines (A)"]
        await pilot.click("#diff-cancel")
        await pilot.pause(0.2)
        assert app.screen is page and au.get_run("r1").apply_state == "applied"
    drive(AutomationsModal(automation.workdir), steps)


def test_diff_editor_opens_in_its_own_window_once(automation, monkeypatch):
    from types import SimpleNamespace

    from cmdai_automations import window
    waiting_run(automation)
    in_the_app(monkeypatch)
    monkeypatch.setattr(window.os, "name", "nt")
    opened = []

    async def steps(app, pilot):
        app._spawn_terminal_window = lambda *args: opened.append(args) or SimpleNamespace(poll=lambda: None)
        page = await open_detail(app, pilot, automation.id)
        await pilot.press("enter", "enter")
        await pilot.pause()
        assert app.screen is page
    drive(AutomationsModal(automation.workdir), steps)
    assert len(opened) == 1 and opened[0][0].endswith("review.py") and opened[0][2] == "r1"


def test_the_window_itself_is_the_editor(automation):
    waiting_run(automation)

    async def run():
        app = ReviewApp("r1")
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            pane = app.query_one("#diff-pane")
            assert isinstance(pane, ReviewPane) and not pane.has_class("hidden") and pane.file_count == 2
            await pilot.press("e", "ctrl+d")
            await pilot.pause()
            assert not pane.has_class("hidden") and not app.buffer_manager.list_open_buffers()
            await pilot.press("r", "y")
            await pilot.pause(0.3)
        assert app._exit
    asyncio.run(run())
    assert au.get_run("r1").apply_state == "rejected"


def test_chat_is_whole_when_a_tool_has_no_target(automation):
    au._save_run(au.Run(id="r1", automation_id=automation.id, name="Weekly update", status="done", report="All fixed.",
                        steps=["ls .", "bugs", "read a.py"], started_at=1, finished_at=9))

    async def steps(app, pilot):
        page = await open_detail(app, pilot, automation.id)
        highlight(page, "#last", "chat")
        await pilot.press("enter")
        await pilot.pause(0.5)
        card = app.screen.query_one("#subagent-assistant-card")
        assert "All fixed." in " ".join(w._raw_markdown for w in card.body_widgets)
        assert "update packages" in str(app.screen.query_one("#subagent-task-body").render())
    drive(AutomationsModal(automation.workdir), steps)


def test_countdown_stands_next_to_the_date(automation):
    async def steps(app, pilot):
        page = await open_detail(app, pilot, automation.id)
        first = str(page.query_one("#live").render()).split("\n")[0]
        assert first.startswith("Every Monday at 08:00   in ")
        au.update_automation(automation.id, enabled=False)
        page.redraw()
        assert "Paused" in str(page.query_one("#live").render()) and "   in " not in str(page.query_one("#live").render())
    drive(AutomationsModal(automation.workdir), steps)


def test_last_report_stands_above_the_history(automation):
    waiting_run(automation)

    async def steps(app, pilot):
        page = await open_detail(app, pilot, automation.id)
        report = page.query_one("#report")
        assert "Done." in report.text and "- fixed" in report.text and "**" not in report.text
        assert report.region.y < page.query_one("#runs").region.y and report.size.height == len(report.lines)
        assert not report.can_focus  # it fits
        au._update_run("r1", report="\n".join(f"line {i}" for i in range(40)))
        page.redraw()
        await pilot.pause()
        assert report.can_focus and report.size.height == report.MOST
        await pilot.press("down")
        assert page.focused is report
        await pilot.press(*["down"] * 5)
        page.redraw()
        assert page.focused is report and report.scroll_y == 5
    drive(AutomationsModal(automation.workdir), steps)


def test_steps_in_the_chat_window_follow_the_setting_and_ctrl_o(automation):
    from cmdai.tui.modals.subagent_chat import SubagentChatModal
    from cmdai.tui.widgets.step_group import StepGroup

    steps_done = [{"tool": "read", "target": f"{i}.py", "result": {"success": True, "content": "x"}, "ok": True} for i in range(3)]
    window = SubagentChatModal("Greet", "goal", "", agents=[{"role": "Greet", "goal": "goal", "status": "completed", "events": steps_done}])

    async def steps(app, pilot):
        await pilot.pause(0.5)
        chosen = []
        app._set_steps_folded = chosen.append
        folded = window.query(StepGroup).first().folded
        await pilot.press("ctrl+o")
        assert chosen == [not folded]
    drive(window, steps)


SHOP = "https://github.com/me/shop/tree/main"


def test_repository_and_branch_are_chosen(tmp_path, monkeypatch):
    from cmdai_automations import cloud
    monkeypatch.setattr(cloud, "accounts", lambda: {"me": {"repo": "me/cmdai-code-cloud"}})
    monkeypatch.setattr(cloud, "last_error", lambda *_: "")
    monkeypatch.setattr(cloud, "repositories", lambda: [
        {"name": n, "private": n != "me/blog", "branch": "main", "account": "me"} for n in ("me/blog", "me/shop", "me/shoes")])
    monkeypatch.setattr(cloud, "branches", lambda repo, login: ["main", "dev"])
    looked = []

    def preview(id, login, *project):
        looked.append((login, *project))
        return {"project": "me/shop (dev)", "private": True, "provider": "p", "repo": "me/cmdai-code-cloud", "workdir": SHOP}
    monkeypatch.setattr(cloud, "preview", preview)

    async def steps(app, pilot):
        page = await open_new(app, pilot)
        page.query_one("#f-prompt").text = "do it"
        highlight(page, "#how", "project")
        await pilot.press("enter")
        await pilot.pause()
        assert list(app.screen.names.values()) == ["Folder on this computer", "CMDAI Code Cloud", "Repository on GitHub"]
        await pilot.press("down", "down", "enter")
        await pilot.pause(0.3)
        assert list(app.screen.names) == ["me/blog", "me/shop", "me/shoes"]
        await pilot.press(*"zzz")
        assert app.screen.listing.option_count == 1 and app.screen.selected() == ""
        await pilot.press("backspace", "backspace", "backspace", *"shop")
        await pilot.pause()
        assert app.screen.selected() == "me/shop"
        await pilot.press("enter")
        await pilot.pause()
        assert (page.values["workdir"], page.values["where"]) == (SHOP, "github:me")
        assert keys(page, "#how")[:4] == ["project", "workdir", "branch", "where"] and "apply" not in keys(page, "#how")
        assert list(page._places()) == ["github:me"]
        highlight(page, "#how", "branch")
        await pilot.press("enter")
        await pilot.pause(0.3)
        await pilot.press("down", "enter")
        await pilot.pause()
        assert page.values["workdir"].endswith("/tree/dev")
        await press(pilot, page, "create")
        await pilot.pause(0.5)
        assert isinstance(app.screen, _SendModal) and looked == [("me",)]
        await pilot.press("escape")
        await pilot.pause()
        (a,) = au.list_automations()
        assert a.where == "local" and "Choose GitHub" in au.outlook(a)
    drive(AutomationsModal(str(tmp_path), "p", "m"), steps)


@pytest.mark.parametrize("works", [True, False])
def test_pull_request_is_opened_in_the_diff_editor(automation, monkeypatch, works):
    import webbrowser
    from cmdai_automations import cloud
    opened = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    waiting_run(automation)
    au.update_automation(automation.id, workdir=SHOP)
    au._update_run("r1", project=SHOP, commit="a" * 40)
    in_the_app(monkeypatch)

    def send(run_id):
        if not works:
            raise cloud.CloudError("No connection to GitHub")
        return au._update_run(run_id, apply_state="applied", pull="https://github.com/me/shop/pull/1")
    monkeypatch.setattr(cloud, "open_pull_request", send)

    async def steps(app, pilot):
        page, editor = await open_editor(app, pilot, automation)
        assert choices(editor) == ["Open pull request (S)", "Reject (R)"]
        await pilot.press("s")
        await pilot.pause(0.5)
        if not works:
            assert app.screen is editor and choices(editor) == ["Open pull request (S)", "Reject (R)"] and not opened
            return
        assert app.screen is page and opened == ["https://github.com/me/shop/pull/1"]
        assert "pull" in keys(page, "#last") and "undo" not in keys(page, "#last")
    drive(AutomationsModal(automation.workdir), steps)


def test_cloud_is_a_kind_of_project_of_its_own(automation, tmp_path, monkeypatch):
    from cmdai.core import folder_window
    from cmdai_automations import background
    from cmdai_automations import cloud
    monkeypatch.setattr(cloud, "accounts", lambda: {"me": {"repo": "me/cmdai-code-cloud"}})
    monkeypatch.setattr(cloud, "last_error", lambda *_: "")
    monkeypatch.setattr(cloud, "preview", lambda id, login, *folder: {
        "files": ["a"], "skipped": [], "bytes": 5, "folder": "p", "repo": "me/x", "provider": "p", "workdir": folder[0]})
    monkeypatch.setattr(cloud, "readiness", lambda a: "Ready")
    (tmp_path / "there").mkdir()
    monkeypatch.setattr(cloud, "folders_there", lambda: [str(tmp_path / "there")])
    (tmp_path / "new").mkdir()
    monkeypatch.setattr(background, "supported", lambda: True)
    monkeypatch.setattr(folder_window, "ask_folder", lambda start: str(tmp_path / "new"))
    monkeypatch.setattr(cloud, "move_to_github", lambda id, folder, login: au.update_automation(id, where="github", account=login, workdir=folder))

    async def pick(app, pilot, page, *pressed):
        highlight(page, "#how", "project")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press(*pressed, "enter")
        await pilot.pause(0.3)

    async def steps(app, pilot):
        page = await open_page(app, pilot, "#mine", automation.id)
        assert page._kind() == "folder"
        await pick(app, pilot, page, "down")
        assert list(app.screen.names.values()) == ["Already in the cloud", "New project"]
        assert app.screen.notes["there"].startswith("1 project ") and app.screen.selected() == "new"
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, _SendModal) and au.get_automation(automation.id).where == "local"
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert page._kind() == "cloud" and au.get_automation(automation.id).where == "github"
        assert au.get_automation(automation.id).workdir == str(tmp_path / "new")  # from the window of Windows
        highlight(page, "#how", "workdir")
        await pilot.press("enter")
        await pilot.pause(0.3)
        await pilot.press("up", "enter")
        await pilot.pause(0.3)
        assert list(app.screen.names.values()) == ["there"]
        await pilot.press("enter")
        await pilot.pause(0.3)
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert au.get_automation(automation.id).workdir == str(tmp_path / "there")
        await pick(app, pilot, page, "up")
        assert page._kind() == "folder" and au.get_automation(automation.id).where == "local"
    drive(AutomationsModal(automation.workdir), steps)
