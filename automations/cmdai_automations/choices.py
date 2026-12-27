"""The choices of an automation in plain words, the same in the terminal and on the web page."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict

from . import automations as au

# One plain sentence for every value, shown next to it.
VALUE_HELP: Dict[str, Dict[str, str]] = {
    "repeat": {
        "once": "One time, on the date you choose.",
        "daily": "Each day at the time you choose.",
        "weekly": "One day of the week that you choose.",
        "monthly": "One day of the month that you choose.",
    },
    "project": {
        "folder": "You see the changes here and save them in the folder.",
        "cloud": "A copy of your folder in the cloud. Works with this computer off.",
        "repo": "Takes the newest files itself. Its changes become a pull request.",
    },
    "access": {
        "read": "It reads and writes you a report. Nothing changes.",
        "edit": "It can change files, but cannot run anything.",
        "full": "It can change files, install packages and run tests.",
    },
    "apply": {
        "ask": "You see the changes first and decide. Safest choice.",
        "tests": "Saves the changes if the tests pass. Otherwise it asks you.",
        "auto": "Saves the changes without asking. You can still undo them.",
    },
    "where": {
        "local": "Works only while this computer is on.",
        "github": "Also works with this computer off. Files go to a private repository.",
        "server": "Also works with this computer off. Needs Linux or macOS.",
    },
}

PROJECT = {"folder": "Folder on this computer", "cloud": "CMDAI CODE Cloud", "repo": "Repository on GitHub"}
REPEAT = {
    "once": "Custom (choose a date)",
    "daily": "Every day",
    "weekly": "Once a week",
    "monthly": "Once a month",
}
# Still understood and shown, but no longer offered.
OLD_REPEAT = {
    "weekdays": "Monday to Friday",
    "days": "On several days",
    "interval": "Every few minutes or hours",
    "manual": "Only when I start it",
    "cron": "Cron",
}
INTERVALS = {"5m": "5 minutes", "15m": "15 minutes", "30m": "30 minutes", "1h": "hour", "2h": "2 hours",
              "3h": "3 hours", "6h": "6 hours", "12h": "12 hours"}
WEEK = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday",
         "sat": "Saturday", "sun": "Sunday"}


def split_schedule(schedule: str) -> Dict[str, Any]:
    """The schedule text as separate choices, with defaults for the unused ones."""
    parts: Dict[str, Any] = {"repeat": "manual", "time": "09:00", "days": ["mon"], "day": 1, "every": "1h",
                             "date": (date.today() + timedelta(days=1)).isoformat(),
                             "cron": "0 9 * * 1-5"}
    words = au.normalize_schedule(schedule).split()
    if words[0] in ("daily", "weekdays"):
        parts.update(repeat=words[0], time=words[1])
    elif words[0] == "monthly":
        parts.update(repeat="monthly", day=int(words[1]), time=words[2])
    elif words[0] == "once":
        parts.update(repeat="once", date=words[1], time=words[2])
    elif words[0] == "every":
        parts.update(repeat="interval", every="".join(words[1:]))
    elif words[0] == "hourly":
        parts.update(repeat="interval", every="1h")
    elif words[0][:3] in WEEK and len(words) == 2:
        days = words[0].split(",")
        parts.update(repeat="weekly" if len(days) == 1 else "days", days=days, time=words[1])
    elif words[0] != "manual":
        parts.update(repeat="cron", cron=" ".join(words))
    return parts


def join_schedule(parts: Dict[str, Any]) -> str:
    repeat = "weekly" if parts["repeat"] == "days" else parts["repeat"]
    return au.normalize_schedule({
        "daily": f"daily {parts['time']}", "weekdays": f"weekdays {parts['time']}",
        "weekly": f"{','.join(d for d in WEEK if d in parts['days'])} {parts['time']}",
        "monthly": f"monthly {parts['day']} {parts['time']}", "interval": f"every {parts['every']}",
        "once": f"once {parts['date']} {parts['time']}",
        "manual": "manual", "cron": parts["cron"],
    }[repeat])
