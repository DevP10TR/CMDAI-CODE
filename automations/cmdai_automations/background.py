"""Starting automations while CMDAI CODE is closed.

There is no server that stays on. Like OpenCode's scheduler, this leaves the
clock to the system: a Windows Task Scheduler entry looks once a minute
whether something is due. It exists only after the user turned it on.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.sax.saxutils import escape

from . import automations as au

TASK_NAME = "CMDAI CODE automations"
_known: bool | None = None

_TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Starts CMDAI CODE automations when their time comes. Turn it off in /automations.</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>2020-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>false</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{command}</Command><Arguments>{arguments}</Arguments></Exec>
  </Actions>
</Task>
"""


def supported() -> bool:
    return os.name == "nt"


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, timeout=30,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def enabled(refresh: bool = False) -> bool:
    global _known
    if not supported():
        return False
    if _known is None or refresh:
        try:
            _known = _schtasks("/Query", "/TN", TASK_NAME).returncode == 0
        except (OSError, subprocess.SubprocessError):
            _known = False
    return _known


def task_xml() -> str:
    # pythonw opens no window. A path in quotes may hold spaces, not quotes.
    python = Path(sys.executable).with_name("pythonw.exe")
    command = str(python if python.is_file() else sys.executable)
    import cmdai

    folders = [Path(p).resolve().parents[1].as_posix().replace("'", "\\'") for p in (cmdai.__file__, __file__)]
    code = (f"import sys; sys.path[:0] = ['{folders[0]}', '{folders[1]}']; "
            "from cmdai_automations.background import check; check()")
    return _TASK.format(command=escape(command), arguments=escape(f'-c "{code}"'))


def enable() -> None:
    global _known
    fd, path = tempfile.mkstemp(suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as fh:
            fh.write(task_xml())
        done = _schtasks("/Create", "/TN", TASK_NAME, "/XML", path, "/F")
    finally:
        os.unlink(path)
    _known = None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).decode(errors="replace").strip()
        raise RuntimeError(f"Windows did not accept it: {detail}"[:300])


def disable() -> None:
    global _known
    done = _schtasks("/Delete", "/TN", TASK_NAME, "/F")
    _known = None
    if done.returncode != 0 and enabled():
        raise RuntimeError("Windows did not remove it. Try again.")


def last_check() -> float:
    """When the system last looked for due automations; 0 when it never did."""
    try:
        return float(json.loads((au.root_dir() / "background.json").read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def check() -> None:
    """What the system runs once a minute."""
    try:
        au.tick()
        from . import cloud
        if cloud.moving():
            cloud.sync_in_background()  # The next minute must not wait for it.
        if (au.root_dir() / "items").is_dir():
            au._write_json(au.root_dir() / "background.json", {"at": time.time()})
    except TimeoutError:
        pass  # An open CMDAI CODE is doing it right now.
    except Exception as exc:
        with open(au.root_dir() / "background.log", "w", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}: {exc}\n")
