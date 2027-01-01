"""CMDAI Code as a library: no server, read-only unless the program says otherwise."""

import io
import re

import pytest

from cmdai_code import CMDAICode, display, TextDelta, ToolEnd, ToolStart, TurnComplete

WRITE = '<tool:write path="new.txt">hello</tool:write>'
READ = '<tool:read path="a.txt" />'


def model(*replies):
    left = list(replies)
    return lambda *_: (left.pop(0) if left else "done", "")


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("CMDAI_SDK_DIR", str(tmp_path / "sdk"))
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "a.txt").write_text("content", encoding="utf-8")
    return folder


def run(project, **options):
    with CMDAICode.create(**options) as code:
        session = code.sessions.create(directory=str(project))
        return list(code.sessions.stream(session.id, "go"))


def test_streams_text_tools_and_result(project):
    events = run(project, completion_fn=model(READ, "all good"))
    assert [type(e) for e in events if not isinstance(e, TextDelta)] == [ToolStart, ToolEnd, TurnComplete]
    assert events[-1].ok and "all good" in events[-1].response


def test_only_reads_by_default(project):
    events = run(project, completion_fn=model(WRITE, "could not"))
    assert not (project / "new.txt").exists()
    assert any(isinstance(e, ToolEnd) and not e.ok for e in events)


def test_approval_decides(project):
    asked = []
    run(project, completion_fn=model(WRITE, "no"), on_approval=lambda tool, target: asked.append(tool) or False)
    assert asked == ["write"] and not (project / "new.txt").exists()
    run(project, completion_fn=model(WRITE, "yes"), on_approval=lambda *_: True)
    assert (project / "new.txt").exists()


def test_a_session_remembers(project):
    seen = []

    def remember(_provider, _model, messages):
        seen.append(len(messages))
        return "ok", ""

    with CMDAICode.create(completion_fn=remember) as code:
        session = code.sessions.create(directory=str(project))
        assert code.sessions.prompt(session.id, "one").ok
        assert code.sessions.prompt(session.id, "two").ok
    assert seen[1] > seen[0]


def test_display_keeps_one_empty_line():
    out = io.StringIO()
    done = display.show([TextDelta("Look."), TextDelta("\n\n\n"), ToolStart("ls", "{'path': '.'}"), ToolEnd("ls"),
                         ToolEnd("read"), TextDelta("\n\nDone "), TextDelta("now.\n"), TurnComplete(True, "x", "")], out)
    plain = re.sub(r"\033\[\d+m", "", out.getvalue())
    assert done.ok and plain == "Look.\n\n● List(.)\n\n● Read()\n\nDone now.\n\n"


def test_display_with_your_own_tool_line():
    out = io.StringIO()
    display.show([ToolStart("read", "{'path': 'a.txt'}"), ToolEnd("read")], out,
                 tool_line=lambda name, target, ok, error: f"-> {name} {target}")
    assert out.getvalue() == "-> Read a.txt\n\n"


def test_display_works_in_an_old_code_page():
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1250")
    display.show([ToolStart("ls", "{}"), ToolEnd("ls")], out)
    assert "● List()" in raw.getvalue().decode("utf-8")
