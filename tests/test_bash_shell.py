import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from cmdai.agent.tasks import BackgroundTaskManager, _decode_log_bytes
from cmdai.agent.tools import AgentContext, tool_command
from cmdai.core import shell
from cmdai.core.path_utils import from_bash_path
from cmdai.core.sandbox import is_command_out_of_workspace

windows = pytest.mark.skipif(os.name != "nt", reason="Git Bash paths")
PY = Path(sys.executable).as_posix()


@pytest.fixture
def ctx(tmp_path):
    folder = tmp_path / "mój projekt"
    folder.mkdir()
    return AgentContext(workdir=str(folder))


def test_scripts_arrive_unchanged(ctx):
    text = "zażółć \"q\" 'a' \\ \\\\ \\\" \\n $X `x` * ? %PATH% ^ & |\n" + "a" * 40000
    before = set(Path(tempfile.gettempdir()).glob("cmdai_cmd_*"))
    res = tool_command(ctx, f"cat <<'EOF'\n{text}\nEOF")
    assert res["success"] and res["stdout"] == text + "\n"
    assert not set(Path(tempfile.gettempdir()).glob("cmdai_cmd_*")) - before


def test_bash_features_and_exit_code(ctx):
    res = tool_command(ctx, f"for i in 1 2; do echo $i; done; '{PY}' - <<'EOF'\nprint('ż')\nEOF\nexit 3")
    assert res["returncode"] == 3 and not res["success"]
    assert res["stdout"].splitlines() == ["1", "2", "ż"]


def test_cd_is_remembered(ctx):
    (Path(ctx.workdir) / "pod folder").mkdir()
    assert tool_command(ctx, 'cd "pod folder"')["success"]
    assert Path(ctx.current_cwd).name == "pod folder"


# The child of Bash writes a line every 0.1 s, so a survivor is easy to notice.
LOOP = f"echo start; '{PY}' -c \"import time\nwhile True:\n open('beat','a').write('x'); time.sleep(0.1)\"; echo end"


def _wait_for(check):
    for _ in range(100):
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("timed out")


def _assert_dead(beat):
    size = beat.stat().st_size
    time.sleep(0.6)
    assert beat.stat().st_size == size


def test_stopping_kills_what_the_command_started(ctx):
    beat = Path(ctx.workdir) / "beat"
    started = time.time()
    res = tool_command(ctx, LOOP, is_aborted=beat.exists)
    assert res["error"] == "Stopped by the user." and time.time() - started < 15
    _assert_dead(beat)


def test_timeout_and_background_kill(ctx):
    beat = Path(ctx.workdir) / "beat"
    res = tool_command(ctx, LOOP, timeout=1)
    assert "timed out" in res["error"] and "start" in res["stdout"]
    if beat.exists():
        _assert_dead(beat)
        beat.unlink()
    manager = BackgroundTaskManager()
    task = manager.spawn(LOOP, ctx.workdir)["task_id"]
    _wait_for(beat.exists)
    assert manager.kill_task(task)
    _assert_dead(beat)


def test_run_timeout_does_not_hang(ctx):
    began = time.time()
    with pytest.raises(subprocess.TimeoutExpired):
        shell.run("sleep 30 & sleep 30", cwd=ctx.workdir, timeout=0.5)
    assert time.time() - began < 10


def test_stopping_at_once_leaves_no_file(ctx):
    for _ in range(10):
        proc = shell.popen("sleep 5", cwd=ctx.workdir)
        shell.kill_tree(proc)
        assert proc.poll() is not None and not os.path.exists(proc._cmdai_script)


def test_missing_bash_is_explained(ctx, monkeypatch):
    monkeypatch.setattr(shell, "find_bash", lambda: "")
    assert "Bash was not found" in tool_command(ctx, "echo hi")["error"]
    assert "Bash was not found" in BackgroundTaskManager().spawn("echo hi", ctx.workdir)["error"]


@windows
def test_wsl_bash_is_never_used(monkeypatch):
    monkeypatch.setattr(shell, "_found", "")
    monkeypatch.setattr(shell, "_windows_candidates", lambda: [])
    monkeypatch.setenv("PATH", r"C:\Windows\System32")
    assert shell.find_bash() == ""


@windows
def test_bash_paths_become_windows_paths(ctx):
    assert from_bash_path("/c/Users/x") == "C:/Users/x" and from_bash_path("/d") == "D:/"
    assert from_bash_path("/tmp/a") == tempfile.gettempdir().replace("\\", "/") + "/a"
    assert from_bash_path("/api/x") == "/api/x" and from_bash_path("src/a") == "src/a"
    drive, rest = os.path.splitdrive(ctx.workdir)
    assert ctx.resolve_path(f"/{drive[0].lower()}{rest}/a.py".replace("\\", "/")) == os.path.join(ctx.workdir, "a.py")


@windows
@pytest.mark.parametrize("cmd, outside", [
    ("rm -rf /c/Users/someone", True), ("echo x >/c/evil.txt", True), ("cat /tmp/x", True), ("cat /etc/passwd", True),
    ("rm -rf $HOME/x", True), ("cat ${USERPROFILE}/x", True), ("rm -rf ~/x", True), ("cat C:/Windows/win.ini", True),
    ("python x.py 2>/dev/null", False), ("taskkill //F //PID 1", False), ("curl -s localhost:80/api", False),
    ('grep "/api/users" src/a.py', False), ("echo $PATH", False),
])
def test_workspace_boundary_knows_bash_paths(tmp_path, cmd, outside):
    assert is_command_out_of_workspace(cmd, str(tmp_path / "w"))[0] is outside


def test_mixed_encodings_decode_line_by_line():
    assert _decode_log_bytes("ą\n".encode() + "ż\r\n".encode("cp1250")) == "ą\nż\r\n"


def test_parallel_commands(ctx):
    out = {}
    threads = [threading.Thread(target=lambda i=i: out.update({i: tool_command(ctx, f"echo {i}")["stdout"]})) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert out == {i: f"{i}\n" for i in range(8)}


@windows
@pytest.mark.parametrize("damaged", [False, True])
def test_install_bash_downloads_checks_and_unpacks(tmp_path, monkeypatch, damaged):
    import hashlib

    source = tmp_path / "web"
    source.mkdir()
    (source / "git.exe").write_bytes(b"archive")
    sha = hashlib.sha256(b"other" if damaged else b"archive").hexdigest()
    home = tmp_path / "local"
    monkeypatch.setenv("LOCALAPPDATA", str(home))
    own = home / "cmdai-git" / "bin" / "bash.exe"
    monkeypatch.setattr(shell, "_found", "")
    monkeypatch.setattr(shell, "_windows_candidates", lambda: [str(own)])
    monkeypatch.setattr(shell, "_GIT_URL", source.as_uri() + "/")
    monkeypatch.setattr(shell, "_GIT_FILES", {"amd64": ("git.exe", sha), "arm64": ("git.exe", sha)})
    unpacked = []

    def unpack(archive, folder):
        unpacked.append(archive)
        os.makedirs(os.path.join(folder, "bin"))
        Path(folder, "bin", "bash.exe").write_bytes(b"x")

    monkeypatch.setattr(shell, "_unpack", unpack)
    said = []
    assert shell.install_bash(said.append) is not damaged
    assert own.exists() is not damaged and bool(unpacked) is not damaged
    assert [p.name for p in home.iterdir()] == ([] if damaged else ["cmdai-git"])
    assert ("damaged" in said[-1]) is damaged
    if not damaged:
        said.clear()
        assert shell.install_bash(said.append) and not said and len(unpacked) == 1


@windows
def test_own_git_is_put_on_path(tmp_path, monkeypatch):
    own = tmp_path / "g" / "bin" / "bash.exe"
    own.parent.mkdir(parents=True)
    own.write_bytes(b"x")
    monkeypatch.setattr(shell, "_found", "")
    monkeypatch.setattr(shell, "_windows_candidates", lambda: [str(own)])
    monkeypatch.setenv("PATH", str(tmp_path))
    assert shell.find_bash() == str(own)
    assert os.environ["PATH"].endswith(os.path.join(str(tmp_path / "g"), "cmd"))
