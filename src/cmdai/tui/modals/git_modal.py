import os
import subprocess
from typing import List, Dict, Tuple, Optional
from rich.markup import escape
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

GIT_MODAL_CSS = """
GitBranchesModal {
    align: center middle;
    background: rgba(0, 0, 0, 0.72);
}

#git-dialog {
    width: 78;
    max-width: 92%;
    height: auto;
    max-height: 82%;
    background: #0d1117;
    border: none;
    padding: 1 2;
}

#git-header {
    height: 1;
    margin: 0 0 1 0;
}

#git-title {
    width: 1fr;
    color: #e6edf3;
    text-style: bold;
    text-overflow: ellipsis;
    overflow: hidden;
}

#git-esc-hint {
    width: auto;
    color: #6e7681;
}

#git-input-row {
    height: 1;
    margin: 0 0 1 0;
    align: left middle;
}

#git-branch-input {
    width: 1fr;
    height: 1;
    min-height: 1;
    max-height: 1;
    background: #0d1117;
    background-tint: transparent;
    color: #e6edf3;
    border: none !important;
    outline: none !important;
    padding: 0;
    margin: 0 1 0 0;
}

#git-branch-input:focus {
    background: #0d1117;
    background-tint: transparent;
    border: none !important;
    outline: none !important;
}

#git-branch-input .input--cursor {
    background: #ffffff;
    color: #0d1117;
}

#git-create-btn {
    width: auto;
    height: 1;
    min-height: 1;
    background: #1b3826;
    color: #7ee787;
    border: none !important;
    padding: 0 2;
    text-style: bold;
}

#git-create-btn:hover,
#git-create-btn:focus {
    background: #234730;
    color: #ffffff;
    border: none !important;
}

#git-branches-list {
    width: 100%;
    height: auto;
    max-height: 18;
    background: #0d1117;
    border: none;
    padding: 0;
    margin: 0;
    scrollbar-size-vertical: 0;
    scrollbar-size-horizontal: 0;
}

#git-branches-list > .option-list--option-highlighted,
#git-branches-list:focus > .option-list--option-highlighted {
    background: #253449;
    color: #ffffff;
}
"""

class GitBranchesModal(ModalScreen[None]):

    CSS = GIT_MODAL_CSS

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Back/Close"),
    ]

    def __init__(self, workdir: str = ".", **kwargs):
        super().__init__(**kwargs)
        self.workdir = os.path.abspath(workdir)
        self._branch_id_map: Dict[str, str] = {}

    def _is_git_repo(self) -> bool:
        try:
            res = subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],
                cwd=self.workdir,
                capture_output=True,
                text=True,
                timeout=3
            )
            return res.returncode == 0 and res.stdout.strip() == "true"
        except Exception:
            return False

    def _get_branches(self) -> Tuple[str, List[str]]:
        current_branch = ""
        branches: List[str] = []
        if not self._is_git_repo():
            return "", []
        try:
            res = subprocess.run(
                ["git", "branch", "-a"],
                cwd=self.workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    clean = line.strip()
                    if clean.startswith("*"):
                        current_branch = clean.lstrip("*").strip()
                    elif clean and "->" not in clean:
                        b_name = clean
                        if b_name.startswith("remotes/"):
                            b_name = b_name.replace("remotes/", "")
                        if b_name and b_name != current_branch and b_name not in branches:
                            branches.append(b_name)
        except Exception:
            pass
        return current_branch, branches

    def _get_recent_log(self) -> str:
        if not self._is_git_repo():
            return "(Directory is not a git repository)"
        try:
            res = subprocess.run(
                ["git", "log", "--oneline", "-n", "6"],
                cwd=self.workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5
            )
            if res.returncode == 0 and res.stdout:
                return res.stdout.strip()
        except Exception:
            pass
        return "(No commits recorded yet in repository)"

    def compose(self) -> ComposeResult:
        with Vertical(id="git-dialog"):
            with Horizontal(id="git-header"):
                yield Static("Git Branches", id="git-title")
                yield Static("[dim]esc[/dim]", id="git-esc-hint")

            with Horizontal(id="git-input-row"):
                yield Input(placeholder="Create & switch to new branch name... (Enter to fork)", id="git-branch-input")
                yield Button("Fork / Branch", id="git-create-btn")

            yield OptionList(id="git-branches-list")

    def on_mount(self) -> None:
        self._populate_branches()
        try:
            self.query_one("#git-branches-list", OptionList).focus()
        except Exception:
            pass

    def _populate_branches(self) -> None:
        is_repo = self._is_git_repo()
        curr, other_branches = self._get_branches()
        self._branch_id_map.clear()
        ol = self.query_one("#git-branches-list", OptionList)
        ol.clear_options()

        if not is_repo:
            ol.add_option(
                Option(
                    Text.from_markup("  [#d29922]⚠[/] Not a git repository  [dim]Enter to run git init[/]"),
                    id="btn_git_init",
                )
            )
            ol.highlighted = 0
            return

        active_label = curr if curr else "(uncommitted HEAD)"
        ol.add_option(
            Option(
                Text.from_markup(f"  [#3fb950]●[/] [bold #7ee787]{escape(active_label)}[/]  [dim]HEAD[/]"),
                id="branch_active",
            )
        )
        if not other_branches:
            ol.add_option(
                Option(
                    Text.from_markup("  [dim]No other branches — type a name above to create one[/]"),
                    disabled=True,
                )
            )
        else:
            for idx, b in enumerate(other_branches):
                safe_id = f"branch_{idx}"
                self._branch_id_map[safe_id] = b
                row = Text.from_markup(f"  [#6e7681]○[/] [#c9d1d9]{escape(b)}[/]  [dim]checkout[/]")
                row.no_wrap = True
                row.overflow = "ellipsis"
                ol.add_option(Option(row, id=safe_id))
        ol.highlighted = 0

    @on(Input.Submitted, "#git-branch-input")
    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._create_and_checkout(event.value)

    @on(Button.Pressed, "#git-create-btn")
    def on_create_pressed(self) -> None:
        inp = self.query_one("#git-branch-input", Input)
        self._create_and_checkout(inp.value)

    def _run_git_init(self) -> None:
        try:
            res = subprocess.run(["git", "init"], cwd=self.workdir, capture_output=True, text=True, timeout=5)
            if res.returncode == 0:
                self.notify("Git repository initialized successfully!", severity="information")
                self.dismiss()
            else:
                self.notify(f"git init error: {res.stderr.strip() or res.stdout.strip()}", severity="error")
        except Exception as e:
            self.notify(f"Failed to run git init: {e}", severity="error")

    def _create_and_checkout(self, branch_name: str) -> None:
        branch_name = branch_name.strip()
        if not branch_name:
            self.notify("Please specify a branch or fork name.", severity="warning")
            return
        if not self._is_git_repo():
            self.notify("Cannot create branch: Directory is not a git repository. Run 'git init' first.", severity="error")
            return
        try:
            res = subprocess.run(
                ["git", "checkout", "-b", branch_name],
                cwd=self.workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5
            )
            if res.returncode == 0:
                self.notify(f"Created and checked out branch: {branch_name}", severity="information")
                self.dismiss()
            else:
                self.notify(f"Git error: {res.stderr.strip() or res.stdout.strip()}", severity="error")
        except Exception as e:
            self.notify(f"Failed to create branch: {e}", severity="error")

    @on(OptionList.OptionSelected, "#git-branches-list")
    def on_branch_selected(self, event: OptionList.OptionSelected) -> None:
        bid = str(event.option.id or "")
        if bid == "btn_git_init":
            self._run_git_init()
            return
        if bid == "branch_active" or not bid:
            return
        if bid in self._branch_id_map:
            target_branch = self._branch_id_map[bid]
            checkout_args = ["git", "checkout"]
            if target_branch.startswith("origin/"):
                local_name = target_branch.replace("origin/", "")
                checkout_args += ["-B", local_name, target_branch]
            else:
                checkout_args.append(target_branch)

            try:
                res = subprocess.run(
                    checkout_args,
                    cwd=self.workdir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5
                )
                if res.returncode == 0:
                    self.notify(f"Switched to branch: {target_branch}", severity="information")
                    self.dismiss()
                else:
                    self.notify(f"Git checkout: {res.stderr.strip() or res.stdout.strip()}", severity="error")
            except Exception as e:
                self.notify(f"Failed to checkout branch: {e}", severity="error")

    def action_dismiss_modal(self) -> None:
        self.dismiss()

