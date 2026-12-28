"""Every written file is checked at once, and the check never blocks the work."""
import os
import shutil
import stat

import pytest

from cmdai.agent import file_check
from cmdai.agent.runner import AgentRunner
from cmdai.agent.tools import AgentContext, tool_edit, tool_write


@pytest.fixture(autouse=True)
def no_language_server(monkeypatch):
    monkeypatch.setattr(file_check, "_language_server", lambda path, workdir: None)


@pytest.fixture
def ctx(tmp_path):
    return AgentContext(str(tmp_path))


def test_a_broken_file_is_kept_and_can_be_repaired_in_place(ctx, tmp_path):
    res = tool_write(ctx, "a.py", "x = 1\ndef f(:\n    pass\n")
    assert res["success"] and "line 2" in res["file_check"][0]
    assert "def f(:" in (tmp_path / "a.py").read_text()
    text = AgentRunner(ctx).format_tool_result_for_llm("write", res)
    assert "The file is saved as written" in text and "line 2" in text
    fixed = tool_edit(ctx, "a.py", "def f(:", "def f():")
    assert fixed["file_check"] == [] and "File check: OK" in AgentRunner(ctx).format_tool_result_for_llm("edit", fixed)


@pytest.mark.skipif(not shutil.which("ruff"), reason="needs ruff")
def test_real_mistakes_are_reported_and_style_only_when_the_project_asks(ctx, tmp_path):
    code = "import os\nx = '%r' % missing\n"
    found = " ".join(tool_write(ctx, "a.py", code)["file_check"])
    assert "Line 2" in found and "F821" in found and "F401" not in found and "UP031" not in found
    (tmp_path / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["UP031"]\n')
    assert "UP031" in " ".join(tool_write(ctx, "a.py", code)["file_check"])


def test_a_file_nothing_can_check_gets_no_verdict(ctx):
    res = tool_write(ctx, "notes.txt", "hello")
    assert res["file_check"] is None and "check" not in AgentRunner(ctx).format_tool_result_for_llm("write", res)


def test_a_broken_checker_does_not_stop_the_write(ctx, monkeypatch):
    monkeypatch.setattr(file_check, "verify_code_syntax", lambda *a: 1 / 0)
    res = tool_write(ctx, "a.py", "x = 1\n")
    assert res["success"] and res["file_check"] is None


def test_json_with_comments_is_accepted_where_it_is_normal(ctx):
    assert tool_write(ctx, "tsconfig.json", "{ // strict\n}")["file_check"] is None
    assert tool_write(ctx, "data.json", "{ // no\n}")["file_check"]


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
def test_shell_scripts_are_parsed_not_run(ctx, tmp_path):
    assert tool_write(ctx, "a.sh", "touch ran\n")["file_check"] == []
    assert tool_write(ctx, "b.sh", "if true; then\n")["file_check"]
    assert not (tmp_path / "ran").exists()


def test_typescript_uses_the_project_settings_and_respects_permissions(ctx, tmp_path, monkeypatch):
    folder = tmp_path / "node_modules" / ".bin"
    folder.mkdir(parents=True)
    lines = ["src/a.ts(3,1): error TS2304: Cannot find name 'q'.", "src/b.ts(1,1): error TS2304: Other file."]
    if os.name == "nt":
        body = "@echo off\r\necho %*> args.txt\r\n" + "".join(f"echo {x.replace('(', '^(').replace(')', '^)')}\r\n" for x in lines) + "exit /b 2\r\n"
        (folder / "tsc.cmd").write_text(body)
    else:
        (folder / "tsc").write_text("#!/bin/sh\necho \"$@\" > args.txt\n" + "".join(f'echo "{x}"\n' for x in lines) + "exit 2\n")
        (folder / "tsc").chmod(stat.S_IRWXU)
    (tmp_path / "tsconfig.json").write_text("{}")
    real = shutil.which
    monkeypatch.setattr(file_check.shutil, "which", lambda name, *a, **k: None if name == "tsc" and not k else real(name, *a, **k))
    assert tool_write(ctx, "src/a.ts", "q\n")["file_check"] is None  # nobody allowed the project's program
    ctx.may_run_silently = lambda cmd: True
    assert tool_write(ctx, "src/a.ts", "q\n")["file_check"] == ["Line 3: TS2304: Cannot find name 'q'."]
    assert "-p" in (tmp_path / "args.txt").read_text()


def test_rules_that_ask_or_deny_keep_the_project_program_off(ctx, monkeypatch):
    runner = AgentRunner(ctx)
    for decision, expected in (("allow", True), ("ask", False), ("deny", False)):
        monkeypatch.setattr(runner, "check_tool_permission", lambda *a, _d=decision, **k: _d)
        assert runner._may_run_silently("tsc --noEmit") is expected
