import os

from cmdai.agent.tools import AgentContext, tool_glob, tool_read, tool_write
from cmdai.core.path_utils import display_path, is_within, normalize_separators, to_posix
from cmdai.core.web_overview import _safe_join


def test_normalize_accepts_both_separator_styles():
    assert normalize_separators("src\\app.py", sep="/") == "src/app.py"
    assert normalize_separators("src/app.py", sep="\\") == "src\\app.py"
    assert normalize_separators('"src\\app.py"', sep="/") == "src/app.py"
    assert normalize_separators("", sep="/") == ""


def test_display_path_uses_host_separator():
    assert display_path("src\\app.py") == f"src{os.sep}app.py"
    assert display_path("src/app.py") == f"src{os.sep}app.py"
    assert to_posix("src\\app.py") == "src/app.py"


def test_is_within_blocks_escapes(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    assert is_within(str(root), str(root / "src" / "app.py"))
    assert not is_within(str(root), str(root / ".." / "outside.py"))


def test_agent_context_resolves_windows_style_relative_path(tmp_path):
    ctx = AgentContext(workdir=str(tmp_path))
    target = tmp_path / "pkg" / "mod.py"
    target.parent.mkdir()
    target.write_text("print('ok')\n", encoding="utf-8")

    assert ctx.resolve_path("pkg\\mod.py") == str(target)
    assert ctx.resolve_path("pkg/mod.py") == str(target)


def test_tools_read_and_write_with_mixed_separators(tmp_path):
    ctx = AgentContext(workdir=str(tmp_path))

    written = tool_write(ctx, "pkg\\hello.txt", "hello\n")
    assert written["success"] is True

    read = tool_read(ctx, "pkg/hello.txt")
    assert read["success"] is True
    assert read["content"] == "hello\n"


def test_glob_accepts_windows_style_pattern(tmp_path):
    ctx = AgentContext(workdir=str(tmp_path))
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "a.py").write_text("", encoding="utf-8")
    (pkg / "b.txt").write_text("", encoding="utf-8")

    result = tool_glob(ctx, pattern="pkg\\*.py")

    assert result["success"] is True
    assert len(result["matches"]) == 1
    assert result["matches"][0].endswith("a.py")


def test_safe_join_accepts_windows_style_relative_path(tmp_path):
    target = _safe_join(str(tmp_path), "src\\app.py")

    assert target == str(tmp_path / "src" / "app.py")
    assert _safe_join(str(tmp_path), "../outside.py") is None
