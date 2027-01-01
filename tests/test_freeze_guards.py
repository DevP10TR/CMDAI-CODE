"""A large write, a stuck language server or a stuck interface must not hang the app silently."""

import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from cmdai.agent import file_check, lsp_client
from cmdai.agent.render import StreamingMarkupFilter, strip_internal_markup
from cmdai.agent.runner import AgentRunner
from cmdai.core.freeze_watch import FreezeWatch

LINE = '<div class="card" data-x="1">const a = "b"; if (x > 0) { y = \'z\' }</div>\n'


@pytest.mark.parametrize("kilobytes", [10, 120, 500])
def test_large_write_is_handled_quickly(kilobytes):
    body = LINE * (kilobytes * 1024 // len(LINE))
    text = f'Writing.\n<tool:write path="a.html">\n{body}</tool:write>\nDone.'
    runner = AgentRunner.__new__(AgentRunner)
    started = time.perf_counter()
    stream = StreamingMarkupFilter()
    shown = "".join(stream.feed(text[i:i + 16]) for i in range(0, len(text), 16)) + stream.flush()
    segments = runner.parse_chronological_segments(text)
    strip_internal_markup(text[:-len("</tool:write>\nDone.")])
    # Generous for a slow machine; the quadratic version took many times longer.
    assert time.perf_counter() - started < 4.0
    assert shown == "Writing.\n\nDone."
    assert [s[0] for s in segments] == ["text", "tool", "text"]


def test_language_server_that_stops_reading_does_not_hang_the_write(monkeypatch):
    monkeypatch.setattr(lsp_client, "WRITE_TIMEOUT", 0.5)
    client = lsp_client.PersistentLSPClient(["unused"], ".", "python")
    client._proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    proc = client._proc
    try:
        started = time.perf_counter()
        assert client._send_raw({"text": "x" * 8_000_000}) is False
        assert time.perf_counter() - started < 5.0
        proc.wait(timeout=5)
    finally:
        proc.kill()


def test_slow_file_check_is_announced(monkeypatch):
    monkeypatch.setattr(file_check, "_SLOW_AFTER", 0.05)
    monkeypatch.setattr(file_check, "_check", lambda *a: time.sleep(0.3) or [])
    told = []
    assert file_check.check_file("a.py", "", SimpleNamespace(on_file_check=told.append)) == []
    assert told == [True, False]


def test_quick_file_check_stays_silent(monkeypatch):
    monkeypatch.setattr(file_check, "_check", lambda *a: [])
    told = []
    file_check.check_file("a.py", "", SimpleNamespace(on_file_check=told.append))
    assert told == []


def test_freeze_watch_logs_the_stuck_thread(tmp_path):
    watch = FreezeWatch(tmp_path / "freeze.log", timeout=0.3)
    assert watch.start()
    try:
        assert watch.beat() == 0.0
        time.sleep(0.8)
        assert watch.beat() > 0.3
    finally:
        watch.stop()
    log = (tmp_path / "freeze.log").read_text(encoding="utf-8")
    assert "test_freeze_watch_logs_the_stuck_thread" in log
    assert "did not answer" in log
