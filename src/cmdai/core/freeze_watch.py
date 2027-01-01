"""Write down what every thread was doing when the interface stops answering."""

from __future__ import annotations

import faulthandler
import time
from pathlib import Path
from typing import IO, Optional

STALL_SECONDS = 5.0
_MAX_LOG = 1_000_000


class FreezeWatch:
    """``beat()`` from the interface's own timer; a missed beat dumps the stacks.

    faulthandler runs its own C thread, so it still works while a long regex or
    another C call holds the GIL, which is when a Python thread could not.
    """

    def __init__(self, path: Path, timeout: float = STALL_SECONDS) -> None:
        self.path = Path(path)
        self.timeout = float(timeout)
        self._file: Optional[IO[str]] = None
        self._last = 0.0

    def start(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            old = self.path.exists() and self.path.stat().st_size > _MAX_LOG
            self._file = open(self.path, "w" if old else "a", encoding="utf-8")
            self._arm()
        except Exception:
            self.stop()
            return False
        return True

    def _arm(self) -> None:
        self._last = time.monotonic()
        faulthandler.dump_traceback_later(self.timeout, file=self._file)

    def beat(self) -> float:
        """Seconds the interface was stuck since the last beat, else 0."""
        if self._file is None:
            return 0.0
        gap = time.monotonic() - self._last
        try:
            self._arm()
            if gap < self.timeout:
                return 0.0
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            self._file.write(f"--- {stamp}: interface did not answer for {gap:.0f} s (stacks above)\n\n")
            self._file.flush()
        except Exception:
            return 0.0
        return gap

    def stop(self) -> None:
        if self._file is None:
            return
        try:
            faulthandler.cancel_dump_traceback_later()
            self._file.close()
        except Exception:
            pass
        self._file = None
