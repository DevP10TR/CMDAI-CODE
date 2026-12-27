"""The diff editor of CMDAI CODE showing what one run of an automation changed.

It is the window that `/diff` opens, only with the files of the run and with
its two decisions at the bottom. Started in a window of its own as
``python review.py <run id>``.
"""

from __future__ import annotations

import os
import sys
import threading
import webbrowser
from typing import Any, Dict, Optional

if __name__ == "__main__":
    _HERE = os.path.dirname(os.path.abspath(__file__))
    # As a script its own folder comes first, where names like "style" would hide other modules.
    sys.path = [p for p in sys.path if os.path.normcase(os.path.abspath(p or ".")) != os.path.normcase(_HERE)]
    sys.path.append(os.path.dirname(_HERE))

from cmdai.core.project_scope import compute_single_file_diff
from cmdai.editor.ui.app import CMDAIEditorApp
from cmdai.editor.ui.diff_view import EditorFileDiffPane
from cmdai.editor.ui.status_bar import EditorStatusBar
from textual.app import ComposeResult
from textual.binding import Binding
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button

from cmdai_automations import automations as au

_YES, _NO, _CLOSE = "#diff-keep", "#diff-revert", "#diff-cancel"


class ReviewPane(EditorFileDiffPane):
    """The changed files of a run instead of those in Git, to save or reject together."""

    BINDINGS = [Binding("s", "save", "Save", show=False), Binding("a", "save_theirs", "Save", show=False)]
    COLUMNS = ("BEFORE", "AFTER")

    class Done(Message):
        """The user decided, or wants to leave."""

        def __init__(self, text: str = "") -> None:
            super().__init__()
            self.text = text

    def __init__(self, workdir: str = ".", run_id: str = "", **kwargs: Any) -> None:
        super().__init__(workdir, **kwargs)
        self.run_id = run_id
        self._sending = False  # The pull request is on its way.
        self.diff_root = self.workdir  # Not the Git folder around it: the run has only this one.

    @property
    def run(self) -> Optional[au.Run]:
        return au.get_run(self.run_id)

    # --------------------------------------------------------------- files

    async def _reload_files(self, token: int) -> None:
        run = self.run
        self._files = [(item["path"], item["status"]) for item in run.changed_files] if run else []
        self._populate_list(0)
        self._update_footer()
        if self._files:
            self._select_index(0, force=True)
        else:
            self._render_message("This run changed no files.")

    async def _load_diff(self, path: str, token: int) -> None:
        if token != self._load_token or self._selected_index is None:
            return
        rel, status = self._files[self._selected_index]
        folder = au._run_dir(self.run_id)
        old, new = au._read(folder / "base" / rel) or b"", au._read(folder / "new" / rel) or b""
        if b"\0" in old or b"\0" in new:
            data: Dict[str, Any] = {"message": "This is not a text file, so its lines cannot be shown."}
        else:
            data = compute_single_file_diff(str(folder / "new" / rel), str(folder / "new"), old.decode("utf-8", "replace"))
            if not data.get("diff_lines"):
                data["message"] = "Only an empty file or the line endings changed."
        self._last_diff_data = {**data, "relpath": rel, "status": status}
        self.current_status = status
        self.current_added, self.current_deleted = int(data.get("added") or 0), int(data.get("deleted") or 0)
        self._render_current()
        self._update_title()
        self.post_message(self.SelectionChanged())

    def _render_current(self) -> None:
        if self._last_diff_data.get("message"):
            self._render_message(str(self._last_diff_data["message"]))
        else:
            super()._render_current()

    # ------------------------------------------------------------ decision

    def _update_footer(self) -> None:
        run = self.run
        waits = run is not None and run.apply_state == "pending"
        if not waits:
            labels = ("", "", "Close (Esc)")
        elif self._sending:
            labels = ("Opening the pull request…", "", "")
        elif self._confirming:
            labels = ("", "Yes, reject (Y)", "Cancel (Esc)")
        elif run.conflicts:
            labels = ("Save, keep my lines (S)", "Reject (R)", "Save, use the agent's lines (A)")
        else:
            labels = ("Open pull request (S)" if run.project else "Save to my project (S)", "Reject (R)", "")
        for id, label in zip((_YES, _NO, _CLOSE), labels):
            button = self.query_one(id, Button)
            button.label, button.display = label, bool(label)

    def _save(self, conflict: str) -> None:
        run = self.run
        if self._confirming or self._sending or run is None or run.apply_state != "pending":
            return
        if run.project:
            self._sending = True
            self._update_footer()
            threading.Thread(target=self._open_pull, args=(self.app,), daemon=True, name="cmdai-automation-pull").start()
            return
        try:
            run = au.apply_run(self.run_id, conflict=conflict)
        except (OSError, ValueError) as exc:
            self.app.notify(str(exc), severity="error", markup=False)
            return
        if run.conflicts:
            self._update_footer()
            self.app.notify(f"You also changed the same lines in {', '.join(run.conflicts[:3])}. Choose whose lines to keep.",
                            severity="warning", timeout=8.0, markup=False)
        else:
            self.post_message(self.Done("Saved to your project."))

    def _open_pull(self, app: Any) -> None:
        """Takes some seconds, so the window must not wait for it."""
        error, address = "", ""
        try:
            address = au.apply_run(self.run_id).pull
        except Exception as exc:
            error = str(exc) or type(exc).__name__

        def _finish() -> None:
            self._sending = False
            if address.startswith("https://"):
                webbrowser.open(address)
            if not self.is_attached:
                return
            self._update_footer()
            if error:
                app.notify(error, severity="error", timeout=8.0, markup=False)
            else:
                self.post_message(self.Done("The pull request is open on GitHub."))

        try:
            app.call_from_thread(_finish)
        except RuntimeError:
            pass  # The window closed meanwhile.

    def action_save(self) -> None:
        run = self.run
        self._save("mine" if run is not None and run.conflicts else "")

    def action_save_theirs(self) -> None:
        run = self.run
        if run is not None and run.conflicts:
            self._save("theirs")

    def action_request_revert(self) -> None:
        run = self.run
        if run is not None and run.apply_state == "pending" and not self._sending:
            self._confirming = True
            self._update_footer()

    def action_confirm_revert(self) -> None:
        if not self._confirming:
            return
        self._confirming = False
        try:
            au.reject_run(self.run_id)
        except ValueError as exc:  # Decided in another window.
            self._update_footer()
            self.app.notify(str(exc), severity="warning", markup=False)
            return
        self.post_message(self.Done("Rejected. Your project stays as it was."))

    def action_edit_file(self) -> None:
        """Nothing is edited here: the files are not in the project yet."""

    def action_close_diff(self) -> None:
        if self._sending:
            return  # It closes by itself in a moment.
        if self._confirming:
            self.action_cancel_confirm()
        else:
            self.post_message(self.Done())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        # Before the handlers of the ordinary diff, which do other things.
        event.stop()
        event.prevent_default()
        id = f"#{event.button.id}"
        if id == _YES:
            self.action_save()
        elif id == _NO:
            self.action_confirm_revert() if self._confirming else self.action_request_revert()
        elif self._confirming or not (self.run and self.run.conflicts):
            self.action_close_diff()
        else:
            self.action_save_theirs()


class ReviewApp(CMDAIEditorApp):
    """The editor, open on a run. It closes after the decision."""

    def __init__(self, run_id: str) -> None:
        run = au.get_run(run_id)
        automation = au.get_automation(run.automation_id) if run else None
        if run is None or automation is None:
            raise ValueError("That run no longer exists.")
        super().__init__(initial_path=str(au._run_dir(run_id)) if run.project else automation.workdir, start_in_diff=True)
        self.run_id, self.run_name = run_id, run.name
        self.initial_file = None

    def _diff_pane(self) -> EditorFileDiffPane:
        return ReviewPane(self.root_dir, self.run_id, id="diff-pane", classes="hidden")

    def on_mount(self) -> None:
        # The editor sets its own title right after this.
        self.call_later(setattr, self, "title", f"{self.run_name}: changes")
        self.query_one("#status-bar", EditorStatusBar).diff_hints = "Esc close"

    # Only for looking and deciding, so no way leads to editing a file.
    def open_file_path(self, filepath: str, force_edit: bool = False) -> None:
        self.notify("Save or reject the changes first. Then open the file with /editor.", timeout=3.0)

    def open_file_diff(self, filepath: str) -> None:
        super().open_file_diff(self.root_dir)

    def action_toggle_diff_view(self) -> None:
        pass

    def action_handle_escape(self) -> None:
        self.query_one("#diff-pane", ReviewPane).action_close_diff()

    def on_review_pane_done(self, _event: ReviewPane.Done) -> None:
        self.exit()


class ReviewScreen(ModalScreen[str]):
    """The same inside CMDAI CODE, where no second window can be opened."""

    STAYS_VISIBLE = True
    DEFAULT_CSS = "ReviewScreen { background: #0d1117; }"

    def __init__(self, run_id: str) -> None:
        super().__init__()
        self.run_id = run_id

    def compose(self) -> ComposeResult:
        yield ReviewPane(".", self.run_id)

    def on_mount(self) -> None:
        self.query_one(ReviewPane).open_root()

    def on_review_pane_done(self, event: ReviewPane.Done) -> None:
        self.dismiss(event.text)


if __name__ == "__main__":
    import cmdai.editor.main  # noqa: F401  (sets the console to UTF-8)

    ReviewApp(sys.argv[1]).run()
