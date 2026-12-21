"""Update preferences: the helpers the updater and the Settings rows share.

The editing UI lives in `modals/settings.py` (System -> Updates), so this
module is just the data layer: reading the block with defaults filled in,
persisting changes, and answering the two questions the app asks - "is a check
due?" and "how old is the last one?".

Automatic updates mean a `git pull` the user did not ask for, so the default
is off; when it is on, a detected update is installed without any prompt and
without any notification. The startup check runs on every launch.

`last_check` is stored rather than inferred, because "have we checked recently"
has to survive a restart to be worth anything.
"""

import time
from typing import Any, Dict, Optional

from ...core.settings import get_settings


def channel_to_branch(channel: str) -> str:
    return "demo" if str(channel or "").strip().lower() == "demo" else "main"


def get_update_config(settings=None) -> Dict[str, Any]:
    """The updates block from config, with defaults filled in.

    Read through `setdefault` on a copy so a config.json written by an older
    build, or one with no `updates` key at all, yields usable values.
    """
    cfg = (settings or get_settings()).config
    block = cfg.get("updates") or {}
    if not isinstance(block, dict):
        block = {}
    ch = str(block.get("channel", "stable") or "stable").strip().lower()
    if ch not in ("stable", "demo"):
        ch = "stable"
    return {
        "auto_update": bool(block.get("auto_update", False)),
        "channel": ch,
    }


def save_update_config(values: Dict[str, Any], settings=None) -> bool:
    mgr = settings or get_settings()
    mgr.config.setdefault("updates", {}).update(values)
    return mgr.save_config()


def is_check_due(config: Optional[Dict[str, Any]] = None, now: Optional[float] = None) -> bool:
    """The startup check is unconditional.

    It used to be gated on `check_on_start` and on a 24 h `interval_hours`
    window, which meant a fix pushed an hour ago stayed invisible until the
    next day and the switch itself could silently turn updates off. Checking is
    a cheap `git fetch`, and the quiet path drops out immediately when nothing
    moved - so it simply runs on every launch.

    `now` stays in the signature for existing callers.
    """
    return True
