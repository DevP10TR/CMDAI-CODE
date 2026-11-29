"""Minimalist manual verification modal for `/verify` (styled like `/update`)."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from rich.markup import escape as _escape_markup
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Center, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ...agent.verifier import detect_verify_commands, run_verify_command


GLYPHS = ["⌬", "✻"]


def _display_command(cmd: str) -> str:
    return "syntax-scan" if (cmd or "").strip() == "__syntax_scan__" else (cmd or "").strip()


def render_verify_banner(percent: int, state: str = "idle") -> str:
    """Render CC logo with a 16-block progress bar matching UpdateProgressModal."""
    pct = max(0, min(100, int(percent)))
    total_blocks = 16
    filled = int((pct * total_blocks) / 100)
    empty = total_blocks - filled
    fill_color = {
        "idle": "#484f58",
        "running": "#58a6ff",
        "passed": "#3fb950",
        "failed": "#f85149",
    }.get(state, "#58a6ff")
    pct_color = "#ffffff" if state != "idle" else "#8b949e"
    bar_str = f"[{fill_color}]{'▓' * filled}[/][#484f58]{'░' * empty}[/]  [bold {pct_color}]{pct:>3}%[/]"
    return (
        f" [bold #ffffff]█████╗    █████╗[/]\n"
        f"[bold #ffffff]██╔═══╝   ██╔═══╝[/]\n"
        f"[bold #ffffff]██║       ██║[/]        {bar_str}\n"
        f"[bold #ffffff]╚█████╗   ╚█████╗[/]\n"
        f" [bold #ffffff]╚════╝    ╚════╝[/]"
    )


class VerifyModal(ModalScreen[Optional[Dict[str, Any]]]):
    """Run detected project checks or custom commands manually and inspect logs."""

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True),
        Binding("f5", "run_current", "Run", show=False, priority=True),
        Binding("ctrl+f", "fix_with_ai", "Fix with AI", show=False, priority=True),
    ]

    DEFAULT_CSS = """
    VerifyModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.72);
    }
    #modal-dialog.verify-dialog {
        width: 74;
        max-width: 92%;
        height: auto;
        max-height: 82%;
        background: #0d1117;
        padding: 1 2;
    }
    #verify-banner-container {
        width: 100%;
        height: 5;
        margin: 1 0 1 0;
        align: center middle;
    }
    #verify-banner {
        width: auto;
        height: 5;
    }
    #verify-cmd-row {
        width: 100%;
        height: 1;
        margin: 0;
        align-vertical: middle;
    }
    #verify-cmd-prefix {
        width: auto;
        height: 1;
        color: #58a6ff;
        padding-right: 1;
    }
    #verify-cmd-input {
        width: 1fr;
    }
    #verify-status {
        width: 100%;
        height: 1;
        color: #6e7681;
        margin: 1 0 0 0;
        display: none;
    }
    #verify-log {
        width: 100%;
        height: auto;
        max-height: 12;
        min-height: 3;
        overflow-y: auto;
        background: #0d1117;
        border: none;
        border-top: solid #21262d;
        padding: 1 0 0 0;
        margin: 1 0 0 0;
        display: none;
        scrollbar-size-vertical: 1;
    }
    #verify-log-body {
        width: 100%;
        height: auto;
        color: #e6edf3;
    }
    #btn-verify-fix {
        width: auto;
        height: 1;
        padding: 0 1;
        margin-top: 1;
        background: #1c2430;
        color: #79c0ff;
        text-style: bold;
        display: none;
    }
    #btn-verify-fix:hover {
        background: #253449;
    }
    """

    def __init__(self, workdir: str, initial_command: str = "", **kwargs) -> None:
        super().__init__(**kwargs)
        self.workdir = workdir
        self.initial_command = (initial_command or "").strip()
        self.detected_checks: List[Dict[str, str]] = detect_verify_commands(self.workdir)
        self._verify_running = False
        self._started_at = 0.0
        self._verify_timer = None
        self._verify_closed = False
        self._last_result: Optional[Dict[str, Any]] = None

    def compose(self) -> ComposeResult:
        first_cmd = self.initial_command or (
            _display_command(self.detected_checks[0]["command"]) if self.detected_checks else "syntax-scan"
        )
        with Vertical(id="modal-dialog", classes="update-dialog verify-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Verify Project", id="modal-title")
                yield Static("[#6e7681]esc[/]", id="modal-esc")
            with Center(id="verify-banner-container"):
                yield Static(render_verify_banner(0, "idle"), id="verify-banner")
            with Horizontal(id="verify-cmd-row"):
                yield Static("›", id="verify-cmd-prefix")
                yield Input(value=first_cmd, placeholder="Command to run (e.g. pytest -q)", id="verify-cmd-input")
            yield Static("", id="verify-status")
            with VerticalScroll(id="verify-log"):
                yield Static("", id="verify-log-body")
            yield Static("Fix with AI (Ctrl+F)", id="btn-verify-fix")

    def on_mount(self) -> None:
        try:
            self.query_one("#verify-cmd-input", Input).focus()
        except Exception:
            pass
        if self.initial_command:
            self._start_run(self.initial_command)

    def on_unmount(self) -> None:
        self._verify_closed = True
        self._stop_timer()

    def _stop_timer(self) -> None:
        t = getattr(self, "_verify_timer", None)
        if t is not None:
            try:
                t.stop()
            except Exception:
                pass
            self._verify_timer = None

    def _tick_running(self) -> None:
        if not self._verify_running or self._verify_closed:
            return
        el = time.monotonic() - self._started_at
        glyph = GLYPHS[int(el / 0.35) % 2]
        pct = min(92, 15 + int(el * 12))
        cmd = self.query_one("#verify-cmd-input", Input).value.strip()
        try:
            self.query_one("#verify-banner", Static).update(render_verify_banner(pct, "running"))
        except Exception:
            pass
        st = self.query_one("#verify-status", Static)
        st.styles.display = "block"
        st.update(
            f"[#d29922]{glyph}  Running[/] [#e6edf3]{_escape_markup(cmd)}[/] [#6e7681]({el:.1f}s)[/]"
        )

    def _start_run(self, cmd: Optional[str] = None) -> None:
        if self._verify_running:
            return
        inp = self.query_one("#verify-cmd-input", Input)
        target_cmd = _display_command(cmd if cmd is not None else inp.value)
        if not target_cmd:
            st = self.query_one("#verify-status", Static)
            st.styles.display = "block"
            st.update("[#f85149]Enter a verification command first.[/]")
            return
        inp.value = target_cmd
        self._verify_running = True
        self._started_at = time.monotonic()
        self._last_result = None
        try:
            self.query_one("#verify-banner", Static).update(render_verify_banner(15, "running"))
            self.query_one("#btn-verify-fix").styles.display = "none"
            self.query_one("#verify-log").styles.display = "none"
            self.query_one("#verify-log-body", Static).update("")
        except Exception:
            pass
        self._stop_timer()
        self._verify_timer = self.set_interval(0.25, self._tick_running)
        self._tick_running()

        def _worker() -> None:
            res = run_verify_command(self.workdir, target_cmd)
            if not self._verify_closed:
                try:
                    self.app.call_from_thread(self._finish_run, res)
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_run(self, res: Dict[str, Any]) -> None:
        if self._verify_closed:
            return
        self._verify_running = False
        self._stop_timer()
        self._last_result = res

        ok = bool(res.get("ok"))
        rc = res.get("returncode", -1)
        el = float(res.get("elapsed", 0.0))
        out = str(res.get("output") or "").strip()

        status_el = self.query_one("#verify-status", Static)
        status_el.styles.display = "block"
        try:
            self.query_one("#verify-banner", Static).update(
                render_verify_banner(100, "passed" if ok else "failed")
            )
        except Exception:
            pass
        if ok:
            status_el.update(f"[b #3fb950]✔  PASSED (exit {rc} · {el:.2f}s)[/]")
            self.query_one("#btn-verify-fix").styles.display = "none"
            footer_hint = ""
        else:
            status_el.update(f"[b #f85149]✖  FAILED (exit {rc} · {el:.2f}s)[/]")
            self.query_one("#btn-verify-fix").styles.display = "block"
            footer_hint = "[#8b949e]Ctrl+F[/] [#6e7681]Fix with AI[/]"

        try:
            self.query_one("#modal-footer-left", Static).update(footer_hint)
        except Exception:
            pass

        self.query_one("#verify-log-body", Static).update(_escape_markup(out or "(no output)"))
        self.query_one("#verify-log").styles.display = "block"

    def action_run_current(self) -> None:
        self._start_run()

    def action_fix_with_ai(self) -> None:
        if self._last_result and not self._last_result.get("ok"):
            self._verify_closed = True
            self.dismiss({
                "action": "fix",
                "command": self._last_result.get("command", ""),
                "returncode": self._last_result.get("returncode", 1),
                "output": self._last_result.get("output", ""),
            })

    def action_close(self) -> None:
        self._verify_closed = True
        self.dismiss(None)

    @on(Input.Submitted, "#verify-cmd-input")
    def _on_cmd_submitted(self, event: Input.Submitted) -> None:
        self._start_run(event.value)

    @on(OptionList.OptionSelected, "#verify-presets")
    def _on_preset_selected(self, event: OptionList.OptionSelected) -> None:
        oid = str(event.option.id or "")
        if oid.startswith("chk:"):
            try:
                idx = int(oid.split(":", 1)[1])
                chk = self.detected_checks[idx]
                disp_cmd = _display_command(chk["command"])
                self.query_one("#verify-cmd-input", Input).value = disp_cmd
                self._start_run(disp_cmd)
            except Exception:
                pass

    def on_click(self, event) -> None:
        wid = getattr(getattr(event, "widget", None), "id", "")
        if wid == "btn-verify-fix":
            self.action_fix_with_ai()
        elif wid == "modal-esc":
            self.action_close()
