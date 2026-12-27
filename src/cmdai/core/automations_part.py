"""The door to the automations, which are installed separately like the web UI.

Their code lives in ``automations/`` next to ``src/`` and comes from the
``automations`` branch. Nothing else in CMDAI CODE imports it directly, so the
app works the same without it.
"""

from __future__ import annotations

import importlib
import os
import shutil
import stat
import sys
from pathlib import Path
from types import ModuleType
from typing import Callable, Optional, Tuple

NAME = "automations"
PACKAGE = "cmdai_automations"
ROOT = Path(__file__).resolve().parents[3]


def ready() -> bool:
    return (ROOT / "automations" / PACKAGE / "__init__.py").is_file()


def load(module: str) -> ModuleType:
    """One module of the installed part, e.g. ``load("cloud")``."""
    folder = str(ROOT / "automations")
    if folder not in sys.path:
        sys.path.append(folder)
    return importlib.import_module(f"{PACKAGE}.{module}")


def forget() -> None:
    """Make the next ``load`` read the files again, after they changed."""
    importlib.invalidate_caches()
    for name in [n for n in sys.modules if n.split(".")[0] == PACKAGE]:
        del sys.modules[name]


def install(on_status: Optional[Callable[[str], None]] = None) -> Tuple[bool, str]:
    """Download the part and let the system start automations by itself.

    Only call it after the user agreed: on Windows it adds a scheduled task.
    """
    from .components import ensure_installed

    say = on_status or (lambda _text: None)
    say("Downloading...")
    done, detail = ensure_installed(NAME, str(ROOT))
    if not done:
        return False, detail
    forget()
    background = load("background")
    if not background.supported():
        return True, "Installed. Open them with /automations. On this computer they start only while CMDAI CODE is open."
    say("Setting up the background start...")
    try:
        background.enable()
    except Exception as exc:
        return True, f"Installed, but they start only while CMDAI CODE is open. {exc}"
    return True, "Installed. Open them with /automations. They start also when CMDAI CODE is closed."


def remove(everything: bool = False) -> Tuple[bool, str]:
    """Take the part away again. ``everything`` also deletes the user's automations."""
    from .components import get_component, remove_files

    component = get_component(NAME)
    if not ready():
        return True, "Automations are not installed."
    automations, background = load("automations"), load("background")
    if any(run.status == "running" and not run.remote for run in automations.list_runs()):
        return False, "An automation is working right now. Stop it first."
    fine, detail = remove_files(component, str(ROOT), dry_run=True)
    if not fine:
        return False, detail
    try:
        if everything:
            load("cloud").delete_everything()
        if background.enabled(refresh=True):
            background.disable()
        # An older version of the part does not have it.
        getattr(background, "forget_messages", lambda: None)()
    except Exception as exc:
        return False, str(exc)
    fine, detail = remove_files(component, str(ROOT))
    forget()
    return fine, detail or "Automations were removed."


def delete_folder(path: str) -> None:
    def _writable(function, target, _error) -> None:
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onerror=_writable)


def run_command(action: str) -> int:
    """``cmdai code --automations install|update|remove``."""
    if action == "install" and not ready():
        print("\n  Automations: tasks the agent does for you on schedule.")
        if os.name == "nt":
            print("  This adds one entry to the Windows Task Scheduler, named CMDAI CODE automations.\n"
                  "  Once a minute it looks whether an automation should start.")
        if not _yes("Install?"):
            return 0
        done, detail = install(lambda text: print(f"  {text}"))
    elif action in ("install", "update") and ready():
        from .updater import run_cli_update
        return run_cli_update(str(ROOT), components=[NAME])
    elif action == "remove":
        print("\n  This removes the automations part and its background start.\n"
              "  The automations you made stay, and those on GitHub keep running there.")
        if not _yes("Remove?"):
            return 0
        done, detail = remove()
    else:
        print("  Usage: cmdai code --automations install | update | remove\n"
              f"  Automations are {'installed. Open them with /automations' if ready() else 'not installed'}.")
        return 0
    print(f"  {detail}")
    return 0 if done else 1


def _yes(question: str) -> bool:
    try:
        return input(f"  {question} [y/N] ").strip().lower() in ("y", "yes", "t", "tak")
    except (EOFError, KeyboardInterrupt):
        return False
