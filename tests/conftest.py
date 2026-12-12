"""Make the package importable without the root ``cmdai.py`` shadowing it."""

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, "src")
if _SRC in sys.path:
    sys.path.remove(_SRC)
sys.path.insert(0, _SRC)


@pytest.fixture(autouse=True)
def _isolate_cmdai_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv("CMDAI_SESSIONS_DIR", str(tmp_path / "cmdai_sessions"))
