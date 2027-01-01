"""Run a last save when the terminal is closed under the app."""

from __future__ import annotations

import os
import signal
from typing import Any, Callable

# Closing the window, logging off, shutting down.
_CLOSE_EVENTS = (2, 5, 6)


def on_terminal_close(save: Callable[[], None], quit_app: Callable[[], None]) -> Any:
    """Call ``save`` when the terminal goes away. Keep the returned object alive.

    Windows ends the process as soon as the handler returns (and after about
    five seconds in any case), so ``save`` must finish its writing before that.
    """
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            def _handler(event: int) -> bool:
                if event in _CLOSE_EVENTS:
                    try:
                        save()
                    except Exception:
                        pass
                return False

            callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(_handler)
            if not ctypes.windll.kernel32.SetConsoleCtrlHandler(callback, True):
                return None
            return callback

        def _signal(_number: int, _frame: Any) -> None:
            try:
                save()
            finally:
                quit_app()

        for name in ("SIGHUP", "SIGTERM"):
            signal.signal(getattr(signal, name), _signal)
        return _signal
    except Exception:
        return None
