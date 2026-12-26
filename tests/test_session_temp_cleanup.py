"""Orphaned session temp files are removed only when nothing can be lost."""

import json
import os
import time

from cmdai.core.sessions import SessionManager


def _put(path, text, age_hours):
    path.write_text(text, encoding="utf-8")
    ts = time.time() - age_hours * 3600
    os.utime(path, (ts, ts))


def test_orphan_temp_cleanup_is_conservative(tmp_path):
    good = json.dumps({"messages": []})
    # name -> (temp age h, session json text, session json age h)
    cases = {
        "stale": (48, good, 1),
        "fresh": (1, good, 0),
        "newer_than_json": (48, good, 72),
        "broken_json": (48, "{", 1),
    }
    for sid, (tmp_age, text, json_age) in cases.items():
        _put(tmp_path / f".{sid}.tmp", "partial", tmp_age)
        _put(tmp_path / f"{sid}.json", text, json_age)
    _put(tmp_path / ".no_json.tmp", "partial", 48)

    SessionManager(conversations_dir=str(tmp_path))

    left = {p.name for p in tmp_path.glob(".*.tmp")}
    assert left == {".fresh.tmp", ".newer_than_json.tmp", ".broken_json.tmp", ".no_json.tmp"}
