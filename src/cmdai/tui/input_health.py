"""Windows console input health watchdog & terminal mode recovery for Textual TUI.

Prevents the symptom where background timers and agent generation continue
running normally while mouse clicks and keyboard typing stop working after
idle periods, screen lock, or child process console-mode mutations.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import sys
from ctypes import wintypes
from typing import Any, Optional

_LOG = logging.getLogger("cmdai.tui.input_health")

STD_INPUT_HANDLE = -10
STD_OUTPUT_HANDLE = -11

ENABLE_LINE_INPUT = 0x0002
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004


def _get_kernel32() -> Optional[Any]:
    if sys.platform != "win32":
        return None
    try:
        return ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception:
        return None


def ensure_windows_console_input_mode(kernel32: Optional[Any] = None) -> bool:
    """Verify Windows console input/output modes and repair if drifted.

    Returns True if a drifted mode was detected and repaired, False otherwise.
    Safe no-op on non-Windows platforms or when stdin/stdout is not a console.
    """
    k32 = kernel32 if kernel32 is not None else _get_kernel32()
    if k32 is None:
        return False

    repaired = False
    try:
        h_in = k32.GetStdHandle(STD_INPUT_HANDLE)
        if h_in and h_in != -1:
            mode_in = wintypes.DWORD()
            if k32.GetConsoleMode(h_in, ctypes.byref(mode_in)):
                val = int(mode_in.value)
                missing_vt = (val & ENABLE_VIRTUAL_TERMINAL_INPUT) == 0
                has_quick_edit = (val & ENABLE_QUICK_EDIT_MODE) != 0
                has_line_input = (val & ENABLE_LINE_INPUT) != 0
                if missing_vt or has_quick_edit or has_line_input:
                    if k32.SetConsoleMode(h_in, ENABLE_VIRTUAL_TERMINAL_INPUT):
                        repaired = True
                        _LOG.warning(
                            "Repaired Windows console input mode (was 0x%x -> 0x%x)",
                            val,
                            ENABLE_VIRTUAL_TERMINAL_INPUT,
                        )
    except Exception:
        pass

    try:
        h_out = k32.GetStdHandle(STD_OUTPUT_HANDLE)
        if h_out and h_out != -1:
            mode_out = wintypes.DWORD()
            if k32.GetConsoleMode(h_out, ctypes.byref(mode_out)):
                val_out = int(mode_out.value)
                if (val_out & ENABLE_VIRTUAL_TERMINAL_PROCESSING) == 0:
                    if k32.SetConsoleMode(h_out, val_out | ENABLE_VIRTUAL_TERMINAL_PROCESSING):
                        repaired = True
    except Exception:
        pass

    return repaired


def ensure_event_monitor_alive(app: Any) -> bool:
    """Restart Textual's Windows EventMonitor thread if it died unexpectedly.

    Returns True if the thread was dead and successfully restarted.
    """
    driver = getattr(app, "_driver", None)
    if driver is None:
        return False

    thread = getattr(driver, "_event_thread", None)
    exit_ev = getattr(driver, "exit_event", None)
    if thread is None or exit_ev is None:
        return False
    if thread.is_alive() or exit_ev.is_set():
        return False

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False

    try:
        from textual.drivers.win32 import EventMonitor

        new_thread = EventMonitor(loop, app, exit_ev, driver.process_message)
        driver._event_thread = new_thread
        new_thread.start()
        _LOG.warning("Restarted dead Textual Windows EventMonitor thread.")
        return True
    except Exception as exc:
        _LOG.error("Failed to restart EventMonitor thread: %s", exc)
        return False


def reassert_terminal_modes(app: Any) -> None:
    """Repair console modes, EventMonitor, VT mouse/focus/paste, and focus."""
    ensure_windows_console_input_mode()
    ensure_event_monitor_alive(app)

    driver = getattr(app, "_driver", None)
    if driver is not None:
        try:
            enable_mouse = getattr(driver, "_enable_mouse_support", None)
            if callable(enable_mouse):
                enable_mouse()
        except Exception:
            pass
        try:
            write = getattr(driver, "write", None)
            if callable(write):
                write("\x1b[?1004h")  # Re-enable FocusIn/FocusOut
            enable_paste = getattr(driver, "_enable_bracketed_paste", None)
            if callable(enable_paste):
                enable_paste()
            flush = getattr(driver, "flush", None)
            if callable(flush):
                flush()
        except Exception:
            pass

    try:
        screen = getattr(app, "screen", None)
        if screen is not None and getattr(screen, "mouse_captured", None) is not None:
            release = getattr(screen, "release_mouse", None)
            if callable(release):
                release()
    except Exception:
        pass

    try:
        from textual.screen import ModalScreen

        screen = getattr(app, "screen", None)
        if not isinstance(screen, ModalScreen) and getattr(app, "focused", None) is None:
            in_chat = bool(getattr(app, "in_chat_mode", False))
            sel = "#prompt-input" if in_chat else "#hero-prompt-input"
            try:
                inp = app.query_one(sel)
                app.set_focus(inp)
            except Exception:
                pass
    except Exception:
        pass
