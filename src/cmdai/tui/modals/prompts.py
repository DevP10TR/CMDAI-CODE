import os
from typing import Dict, List, Optional
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option
from ...core.settings import get_settings
from ...core.system_prompts import DEFAULT_PROMPT_NAME, DEFAULT_SYSTEM_PROMPTS

class SystemPromptEditScreen(ModalScreen[Optional[Dict[str, str]]]):
    """Editor modal for a new or existing system prompt (matching AGENTS.md editor style)."""

    BINDINGS = [
        Binding("escape", "cancel_edit", "Cancel"),
        Binding("ctrl+s", "save_prompt", "Save"),
    ]

    DEFAULT_CSS = """
    SystemPromptEditScreen #modal-dialog {
        width: 86;
        max-width: 95%;
        height: 74%;
        max-height: 85%;
    }
    SystemPromptEditScreen #sp-name,
    SystemPromptEditScreen #sp-name:focus {
        background: #0d1117;
        background-tint: transparent;
        border: none;
        padding: 0;
        margin: 0 0 1 0;
        color: #e6edf3;
    }
    SystemPromptEditScreen #sp-text,
    SystemPromptEditScreen #sp-text:focus {
        height: 1fr;
        min-height: 10;
        background: #0d1117;
        background-tint: transparent;
        border: none;
        color: #e6edf3;
    }
    SystemPromptEditScreen #sp-text .text-area--cursor {
        background: #ffffff;
        color: #0d1117;
    }
    """

    def __init__(self, name: str = "", text: str = "", **kwargs):
        super().__init__(**kwargs)
        self._initial_name = name
        self._initial_text = text

    def compose(self) -> ComposeResult:
        title = "Edit system prompt" if self._initial_name else "New system prompt"
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(f"[bold white]{title}[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Input(value=self._initial_name, placeholder="Prompt name...", id="sp-name")
            yield TextArea(
                self._initial_text,
                language="markdown",
                soft_wrap=True,
                id="sp-text",
                placeholder="Write system prompt instructions... Press Ctrl+S to save.",
            )
            with Horizontal(id="modal-footer"):
                yield Static("[#8b949e]Ctrl+S[/] [#6e7681]Save[/]", id="modal-footer-left")
                yield Static("", id="modal-footer-right")

    def on_mount(self) -> None:
        self.query_one("#sp-name", Input).focus()

    def action_cancel_edit(self) -> None:
        self.dismiss(None)

    def action_save_prompt(self) -> None:
        name = self.query_one("#sp-name", Input).value.strip()
        text = self.query_one("#sp-text", TextArea).text.strip()
        if not name or not text:
            self.query_one("#modal-footer-left", Static).update("[b #f85149]Name and text are required[/]")
            return
        self.dismiss({"name": name, "text": text})


class SystemPromptModal(ModalScreen[Optional[Dict[str, str]]]):
    """System prompt selector and manager matching Swift SystemPromptModal."""

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Cancel"),
        Binding("enter", "select_item", "Select"),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("ctrl+e", "edit_item", "Edit", priority=True),
    ]

    def __init__(self, active_name: str = "", **kwargs):
        super().__init__(**kwargs)
        self.active_name = active_name or "Code Agent (Standard)"
        self.settings = get_settings()
        stored = self.settings.config.get("system_prompts", [])
        if not stored:
            stored = list(DEFAULT_SYSTEM_PROMPTS)
            self.settings.config["system_prompts"] = stored
            self.settings.save_config()
        self.prompts: List[Dict[str, str]] = list(stored)
        self.filtered: List[Dict[str, str]] = list(self.prompts)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("[bold white]System prompt[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Input(placeholder="Search prompts...", id="modal-search")
            yield OptionList(id="modal-list")
            yield Static("[#8b949e]Enter[/] [#6e7681]Use[/]  [#8b949e]Ctrl+E[/] [#6e7681]Edit[/]", id="modal-footer-left")

    def on_mount(self) -> None:
        self._refresh_options()
        self.set_timer(0.05, lambda: self.query_one("#modal-search", Input).focus())

    def _refresh_options(self, query: str = "") -> None:
        ol = self.query_one("#modal-list", OptionList)
        ol.clear_options()

        q = query.lower().strip()
        self.filtered = [
            p for p in self.prompts
            if q in p["name"].lower() or q in p.get("text", "").lower()
        ]

        ol.add_option(Option("[b #58a6ff][+][/]  [bold white]New prompt…[/]", id="opt_new"))
        for idx, p in enumerate(self.filtered):
            bullet = "[b #3fb950]●[/] " if p["name"] == self.active_name else "  "
            preview = p.get("text", "")[:40].replace("\n", " ")
            label = f"{bullet}[b white]{p['name']:<24.24}[/]  [dim]{preview}...[/dim]"
            ol.add_option(Option(label, id=f"opt_{idx}"))

        ol.highlighted = 0

    @on(Input.Changed, "#modal-search")
    def on_search_changed(self, event: Input.Changed) -> None:
        self._refresh_options(event.value)

    @on(Input.Submitted, "#modal-search")
    def on_search_submitted(self, event: Input.Submitted) -> None:
        self.action_select_item()

    @on(OptionList.OptionSelected, "#modal-list")
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_select_item()

    def action_cursor_up(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_up()

    def action_cursor_down(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_down()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    def action_select_item(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None:
            self.dismiss(None)
            return
        if idx == 0:
            self.app.push_screen(SystemPromptEditScreen(), self._on_edit_done)
        elif 1 <= idx <= len(self.filtered):
            self.dismiss(self.filtered[idx - 1])
        else:
            self.dismiss(None)

    def action_edit_item(self) -> None:
        idx = self.query_one("#modal-list", OptionList).highlighted
        if idx is None or not 1 <= idx <= len(self.filtered):
            return
        prompt = self.filtered[idx - 1]
        if prompt["name"] == DEFAULT_PROMPT_NAME:
            self.app.notify("The built-in prompt cannot be edited. Create a new one.", title="System Prompt", timeout=3.0)
            return
        self.app.push_screen(
            SystemPromptEditScreen(prompt["name"], prompt.get("text", "")),
            lambda result: self._on_edit_done(result, replaced=prompt["name"]),
        )

    def _on_edit_done(self, result: Optional[Dict[str, str]], replaced: str = "") -> None:
        if result:
            if result["name"] == DEFAULT_PROMPT_NAME:
                self.app.notify("This name belongs to the built-in prompt.", title="System Prompt", severity="warning", timeout=3.0)
                return
            # One name, one prompt: the active one is looked up by its name.
            self.prompts = [p for p in self.prompts if p["name"] not in (result["name"], replaced)]
            self.prompts.insert(0, result)
            self.settings.config["system_prompts"] = self.prompts
            self.settings.save_config()
            self.active_name = result["name"]
            self.dismiss(result)
