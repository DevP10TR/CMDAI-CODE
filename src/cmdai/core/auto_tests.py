"""Runs the project's tests after the agent changed files and hands new failures back to it.

There is no limit on attempts or time. A turn ends when the tests pass, when only
failures from before the turn are left, when the user stops it, or when the agent
answers twice in a row without changing anything.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from . import shell
from .path_utils import normalize_separators
from .tool_output import head_tail

_READ_ONLY = {
    "read", "ls", "glob", "search", "code_search", "git_status", "git_diff", "bugs", "web", "webfetch", "ask",
    "todo", "tasks", "scratch", "memory", "mcp", "screenshot", "shots", "browser", "agent_note",
}
_SKIP_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "venv", ".venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", "target", "dist", "build", ".idea", ".vscode", ".cmdaicode", ".cmdai", ".cmdai_code_project",
}
_PY_TEST = re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$")
_FAILED_ID = re.compile(r"^(?:FAILED|ERROR) (.+?)(?: - .*)?$", re.MULTILINE)
# Contents kept from before the turn, to tell old failures from new ones.
_KEEP_FILES, _KEEP_BYTES, _KEEP_ONE = 5000, 50_000_000, 2_000_000

State = Dict[str, Tuple[int, int]]


def list_files(workdir: str) -> List[str]:
    """Project files as posix paths. In a git repository ignored files are left out."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-coz", "--exclude-standard"], cwd=workdir, capture_output=True,
            stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if out.returncode == 0:
            names = {n for n in out.stdout.decode("utf-8", "surrogateescape").split("\0") if n}
            return sorted(n for n in names if not _SKIP_DIRS & set(n.split("/")[:-1]))
    except OSError:
        pass
    found: List[str] = []
    for root, dirs, files in os.walk(workdir):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        rel = os.path.relpath(root, workdir).replace("\\", "/")
        found += [f if rel == "." else f"{rel}/{f}" for f in files]
    return sorted(found)


def _state(workdir: str) -> State:
    state: State = {}
    for name in list_files(workdir):
        try:
            info = os.stat(os.path.join(workdir, name))
        except OSError:
            continue
        state[name] = (info.st_mtime_ns, info.st_size)
    return state


def _python(workdir: str) -> str:
    for folder in (".venv", "venv"):
        for exe in ("Scripts/python.exe", "bin/python"):
            path = os.path.join(workdir, folder, *exe.split("/"))
            if os.path.isfile(path):
                return path
    return shutil.which("python") or shutil.which("python3") or sys.executable


def find_tests(workdir: str, files: Optional[List[str]] = None) -> Tuple[str, str]:
    """(kind, Bash command) for the project's tests, or ("", "") when it has none."""
    names = list_files(workdir) if files is None else files
    tests = [n for n in names if _PY_TEST.search(n)]
    if tests:
        python = shlex.quote(_python(workdir).replace("\\", "/"))
        return "pytest", f"{python} -m pytest -q --tb=short -rfE -p no:cacheprovider"
    if "package.json" in names:
        try:
            script = str(json.loads(Path(workdir, "package.json").read_text("utf-8"))["scripts"]["test"])
        except (OSError, ValueError, KeyError, TypeError):
            script = ""
        if script and "no test specified" not in script:
            return "npm", "npm test"
    if "Cargo.toml" in names:
        return "cargo", "cargo test"
    if "go.mod" in names and any(n.endswith("_test.go") for n in names):
        return "go", "go test ./..."
    return "", ""


class AutoTests:
    """One agent turn. Call `before_tools` before every batch and `finish` when the agent is done."""

    def __init__(
        self,
        workdir: str,
        config: Optional[Dict[str, Any]] = None,
        is_aborted: Optional[Callable[[], bool]] = None,
        on_start: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        may_run: Optional[Callable[[str], bool]] = None,
    ):
        agent = (config or {}).get("agent") or {}
        self.enabled = bool(agent.get("auto_tests", True))
        self.custom = str(agent.get("test_command") or "").strip()
        self.workdir = os.path.abspath(workdir)
        self.is_aborted = is_aborted or (lambda: False)
        self.on_start = on_start
        self.on_finish = on_finish
        self.may_run = may_run
        self.status = ""  # "", "passed", "failed" or "not_run"
        self.summary = ""
        self._before: Optional[State] = None
        self._checked: State = {}
        self._originals: Dict[str, bytes] = {}
        self._gave_up = False
        self._last_failure: Any = None

    # ------------------------------------------------------------ before

    def before_tools(self, calls: List[Tuple[str, Any]]) -> None:
        """Remember the project as it was, right before the first tool that may change it."""
        if not self.enabled or all(str(name).lower() in _READ_ONLY for name, _ in calls):
            return
        try:
            if self._before is None:
                self._before = self._checked = _state(self.workdir)
                total = 0
                for name, (_, size) in list(self._before.items())[:_KEEP_FILES]:
                    if size <= _KEEP_ONE and total + size <= _KEEP_BYTES:
                        self._keep(name)
                        total += size
            for _, args in calls:
                path = str(args.get("path") or "") if isinstance(args, dict) else ""
                if path:
                    full = os.path.join(self.workdir, normalize_separators(path))
                    name = os.path.relpath(full, self.workdir).replace("\\", "/")
                    if name in self._before and name not in self._originals:
                        self._keep(name)
        except (OSError, ValueError):
            pass

    def _keep(self, name: str) -> None:
        try:
            self._originals[name] = Path(self.workdir, name).read_bytes()
        except OSError:
            pass

    # ------------------------------------------------------------- after

    def finish(self) -> str:
        """Run the tests if files changed. A non-empty result is the next message for the model."""
        if not self.enabled or self._before is None or self.is_aborted():
            return ""
        try:
            return self._finish()
        except OSError as exc:
            self._set("not_run", f"Tests could not run: {exc}")
            return ""

    def _finish(self) -> str:
        now = _state(self.workdir)
        if now == self._checked:
            if self.status == "failed" and not self._gave_up:
                self._gave_up = True
                return ("The project's tests still fail and you changed nothing. Look for another cause and fix it. "
                        "If the failure is not caused by your work, or you cannot fix it, say so and finish.")
            return ""
        self._gave_up = False
        kind, command = ("custom", self.custom) if self.custom else find_tests(self.workdir, list(now))
        if not command:
            self._checked = now
            self._set("", "")
            return ""

        if self.may_run and not self.may_run(command):
            self._checked = now
            self._set("not_run", "Tests did not run: commands are not allowed here.")
            return ""

        unstable = False
        code, out = self._run(command, self.workdir, show=True)
        failed = set(_FAILED_ID.findall(out)) if kind == "pytest" else set()
        if code not in (0, None) and failed:
            # Tests that pass on their own a moment later are unstable, not broken.
            again = f"{command} {' '.join(shlex.quote(t) for t in sorted(failed))}"
            if len(failed) <= 20 and self._run(again, self.workdir)[0] == 0:
                code, unstable = 0, True
        # The tests may write files too; those are not changes made by the agent.
        self._checked = _state(self.workdir)

        if code is None:
            self._set("not_run", "Tests stopped.")
        elif code == 0:
            self._set("passed", "Tests passed." if not unstable else
                      f"Tests passed on the second run (unstable: {', '.join(sorted(failed)[:5])}).")
        elif kind == "pytest" and code == 5:
            self._set("", "")  # no tests collected
        elif kind == "pytest" and "No module named pytest" in out:
            self._set("not_run", "Tests did not run: pytest is not installed in this project's Python.")
        elif code == 127:
            self._set("not_run", f"Tests did not run: {command.split()[0]} is not installed.")
        else:
            return self._failure(command, failed, out)
        return ""

    def _failure(self, command: str, failed: Set[str], out: str) -> str:
        old = self._old_failures(command, failed, out) if failed else None
        if self.is_aborted():
            self._set("not_run", "Tests stopped.")
            return ""
        new = failed - (old or set())
        if failed and not new:
            self._set("passed", f"Tests: nothing new fails ({len(failed)} failed before this turn too).")
            return ""
        count = f" ({len(new)})" if new else ""
        self._set("failed", f"Tests failed{count}: " + (", ".join(sorted(new)[:5]) or command))

        lines = ["The app ran the project's tests after your changes and they fail. Fix the cause, then finish; "
                 "the app runs the tests again by itself."]
        if new:
            lines.append("Failing because of this turn:\n" + "\n".join(f"- {t}" for t in sorted(new)[:30]))
        if old:
            lines.append("These failed before you started, leave them: " + ", ".join(sorted(old)[:10]))
        elif old is None:
            lines.append("It is not known whether they passed before. Leave failures unrelated to your work.")
        # Durations and addresses differ between equal runs.
        signature = re.sub(r"0x[0-9a-fA-F]+|\d[\d.]*s\b", "", out)
        if signature == self._last_failure:
            lines.append("The same failure came back. Your last idea did not work: re-read the test and the code "
                         "it reaches, and try a different approach.")
        self._last_failure = signature
        lines.append(f"$ {command}\n{head_tail(out, 6000)}")
        return "\n\n".join(lines)

    def _old_failures(self, command: str, failed: Set[str], out: str) -> Optional[Set[str]]:
        """Which of `failed` also fail in a copy of the project from before the turn. None: unknown."""
        assert self._before is not None
        now = _state(self.workdir)
        changed = {n for n, stamp in self._before.items() if now.get(n) != stamp}
        if len(self._before) > _KEEP_FILES or not changed <= set(self._originals):
            return None
        test_files = sorted({t.split("::")[0] for t in failed} & set(self._before))
        if not test_files:
            return set()  # every failing test is new
        copy = tempfile.mkdtemp(prefix="cmdai_tests_")
        try:
            for name in self._before:
                target = Path(copy, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                if name in self._originals:
                    target.write_bytes(self._originals[name])
                else:
                    shutil.copy2(os.path.join(self.workdir, name), target)
            code, before = self._run(f"{command} {' '.join(map(shlex.quote, test_files))}", copy, isolated=True)
            return None if code is None else failed & set(_FAILED_ID.findall(before))
        except OSError:
            return None
        finally:
            shutil.rmtree(copy, ignore_errors=True)

    # --------------------------------------------------------------- run

    def _run(self, command: str, cwd: str, show: bool = False, isolated: bool = False) -> Tuple[Optional[int], str]:
        """(exit code, output). The code is None when the user stopped it."""
        from ..agent.tasks import _decode_log_bytes

        env = {**os.environ, "CI": "1", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        if isolated:
            # An installed copy of the project must not win over the old files.
            paths = [cwd, os.path.join(cwd, "src"), env.get("PYTHONPATH", "")]
            env["PYTHONPATH"] = os.pathsep.join(p for p in paths if p)
        if show and self.on_start:
            self.on_start(command)
        with tempfile.TemporaryFile() as log:
            proc = shell.popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                               stderr=subprocess.STDOUT)
            while True:
                try:
                    code: Optional[int] = proc.wait(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    if self.is_aborted():
                        shell.kill_tree(proc)
                        code = None
                        break
            log.seek(0)
            out = _decode_log_bytes(log.read()).replace("\r\n", "\n")
        if show and self.on_finish:
            self.on_finish(command, {"success": code == 0, "cmd": command, "returncode": -1 if code is None else code,
                                     "stdout": head_tail(out, 6000), "stderr": ""})
        return code, out

    def _set(self, status: str, summary: str) -> None:
        self.status, self.summary = status, summary
