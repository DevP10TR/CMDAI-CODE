import io
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from rich.console import Console
from cmdai.cli import _fmt_exit_duration, _fmt_exit_tokens, handle_mcp, print_exit_summary


def test_fmt_exit_helpers():
    assert _fmt_exit_duration(0) == "0s"
    assert _fmt_exit_duration(45) == "45s"
    assert _fmt_exit_duration(754) == "12m 34s"
    assert _fmt_exit_duration(3720) == "1h 02m"
    assert _fmt_exit_tokens(0) == "0"
    assert _fmt_exit_tokens(950) == "950"
    assert _fmt_exit_tokens(42300) == "42.3K"
    assert _fmt_exit_tokens(2_500_000) == "2.5M"


def test_print_exit_summary_has_session_duration_tokens_and_continue():
    buf = io.StringIO()
    con = Console(file=buf, width=100, highlight=False, color_system=None)
    print_exit_summary(
        session_name="Poprawa wykresu Overview",
        duration_sec=754,
        tokens_in=38100,
        tokens_out=4200,
        console=con,
    )
    out = buf.getvalue()
    assert "Session" in out
    assert "Poprawa wykresu Overview" in out
    assert "Duration" in out
    assert "12m 34s" in out
    assert "Tokens" in out
    assert "42.3K" in out
    assert "Continue" in out
    assert 'cmdai code --resume "Poprawa wykresu Overview"' in out


def test_handle_mcp_uses_cmdai_code_mcp(capsys, tmp_path):
    with patch("cmdai.mcp.client.MCPClient.config_file", return_value=str(tmp_path / "missing.json")):
        rc = handle_mcp(["list"])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "cmdai code --mcp" in captured
    assert "cmdai mcp add" not in captured
