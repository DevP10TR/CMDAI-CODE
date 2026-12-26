import os

from cmdai.agent.lsp_client import _ruff_severity
from cmdai.agent.tools import AgentContext, tool_edit, tool_write
from cmdai.cli import is_version_request, normalize_command_flags


def test_edit_keeps_change_with_unused_import(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    res = tool_edit(AgentContext(str(tmp_path)), "a.py", "x = 1", "import os\nx = 1")
    assert res["success"], res
    assert "import os" in (tmp_path / "a.py").read_text(encoding="utf-8")


def test_write_rejecting_broken_new_file_removes_it(tmp_path):
    res = tool_write(AgentContext(str(tmp_path)), "b.py", "def (:\n")
    assert not res["success"]
    assert not os.path.exists(tmp_path / "b.py")


def test_write_rejecting_broken_content_restores_old_bytes(tmp_path):
    (tmp_path / "c.py").write_bytes(b"x = 1\n")
    res = tool_write(AgentContext(str(tmp_path)), "c.py", "def (:\n")
    assert not res["success"]
    assert (tmp_path / "c.py").read_bytes() == b"x = 1\n"


def test_ruff_severity_ignores_letters_in_path():
    assert _ruff_severity("E:\\F\\a.py:1:8: F401 `os` imported but unused") == "warning"
    assert _ruff_severity("E:\\a.py:1:5: E999 SyntaxError: bad") == "error"
    assert _ruff_severity("E:\\a.py:1:5: invalid-syntax: bad") == "error"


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
