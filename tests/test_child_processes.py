"""Helper processes stop with the app, however the app ends."""

import subprocess
import sys
import time

import pytest

from cmdai.core import children, shell

SLEEP = "import time; time.sleep(60)"
HOST = """
import subprocess, sys, time
from cmdai.core import children, shell
flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
direct = [children.adopt(subprocess.Popen([sys.executable, "-c", %r], creationflags=flags)) for _ in range(2)]
# A shell command: Bash and what it starts.
command = shell.popen('"' + sys.executable.replace(chr(92), "/") + '" -c "import os, time; print(os.getpid(), flush=True); time.sleep(60)"',
                      stdout=subprocess.PIPE)
inner = command.stdout.readline().decode().strip()
print(*(p.pid for p in direct), inner, flush=True)
time.sleep(60)
""" % SLEEP


def _alive(pid: str) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                         errors="replace").stdout
    return f" {pid} " in out


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows feature")
def test_killed_app_takes_its_processes_with_it(monkeypatch):
    import os
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    env = {**os.environ, "PYTHONPATH": src}
    host = subprocess.Popen([sys.executable, "-c", HOST], stdout=subprocess.PIPE, text=True, env=env, cwd=src)
    try:
        pids = host.stdout.readline().split()
        assert len(pids) == 3 and all(_alive(p) for p in pids)
        host.kill()  # as Task Manager does: no exit code of the app runs
        host.wait(timeout=10)
        deadline = time.monotonic() + 5.0
        while any(_alive(p) for p in pids) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert [p for p in pids if _alive(p)] == []
    finally:
        host.kill()


def test_kill_all_stops_adopted_processes():
    proc = children.adopt(subprocess.Popen([sys.executable, "-c", SLEEP]))
    command = shell.popen("sleep 60")
    children.kill_all()
    assert proc.wait(timeout=5) is not None
    assert command.wait(timeout=5) is not None
