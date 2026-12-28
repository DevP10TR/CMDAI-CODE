from cmdai.agent.tools import AgentContext, tool_edit
from cmdai.cli import is_version_request, normalize_command_flags


def test_edit_keeps_change_with_unused_import(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    res = tool_edit(AgentContext(str(tmp_path)), "a.py", "x = 1", "import os\nx = 1")
    assert res["success"], res
    assert "import os" in (tmp_path / "a.py").read_text(encoding="utf-8")


def test_version_request():
    assert is_version_request(["--version"])
    assert is_version_request(["--workdir", "C:\\p", "code", "-V"])
    assert not is_version_request(["run", "explain", "--version"])
    assert not is_version_request(["editor", "--version"])
    assert not is_version_request([])


def test_command_flags():
    n = normalize_command_flags
    assert n(["code", "--update"]) == ["update"]
    assert n(["--workdir", "p", "code", "--mcp", "list"]) == ["mcp", "list", "--workdir", "p"]
    assert n(["code", "update"]) == ["update"]
    assert n(["code", "--run", "fix it"]) == ["run", "fix it"]
    assert n(["-p", "x", "--attach", "url"]) == ["-p", "x", "--attach", "url"]
    assert n(["code", "somedir"]) == ["code", "somedir"]
    assert n(["code"]) == ["code"]
