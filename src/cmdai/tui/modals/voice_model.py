import importlib.util
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.settings import get_settings
from ...core.voice import (
    get_all_voice_models,
    get_custom_voice_providers,
    install_local_whisper_model,
    is_local_whisper_installed,
)

VOICE_LANGUAGES = [
    "auto", "pl", "en", "de", "uk", "fr", "es", "it",
    "cs", "sk", "pt", "nl", "sv", "no", "da", "fi",
    "tr", "ja", "ko", "zh",
]

VOICE_CAPTURE_MODES = ("auto", "recording", "live")

_PROVIDER_LABELS: Dict[str, str] = {
    "local": "Local Whisper",
    "groq": "Groq",
    "openai": "OpenAI",
    "ovh": "OVHcloud",
}


class VoiceLanguageModal(ModalScreen[Optional[str]]):
    """Prompt for entering any ISO language code (or 'auto') for voice dictation."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("enter", "save", "Save"),
    ]

    def __init__(self, current_lang: str = "auto", **kwargs):
        super().__init__(**kwargs)
        self.current_lang = current_lang

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Voice Language Code", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static(
                "[dim]Enter 'auto' or any Whisper ISO code (e.g. pl, en, de, uk, fr, es, it, cs, ja, zh):[/dim]\n"
            )
            yield Input(value=self.current_lang, placeholder="auto", id="voice-lang-input")

    def on_mount(self) -> None:
        self.query_one("#voice-lang-input", Input).focus()

    @on(Input.Submitted, "#voice-lang-input")
    def on_submitted(self, event: Input.Submitted) -> None:
        self.action_save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        val = self.query_one("#voice-lang-input", Input).value.strip().lower()
        self.dismiss(val or "auto")


class AddVoiceModelModal(ModalScreen[Optional[Dict[str, str]]]):
    """Modal for adding a custom voice model under a built-in or custom voice provider."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "save", "Save"),
    ]

    def __init__(self, default_provider: str = "groq", **kwargs):
        super().__init__(**kwargs)
        self.default_provider = default_provider

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Add Custom Voice Model", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static("[dim]Provider ID (e.g. local, groq, openai, ovh, or your custom provider):[/dim]")
            yield Input(value=self.default_provider, placeholder="groq", id="vm-provider")
            yield Static("[dim]Model ID (e.g. distil-whisper-large-v3-en):[/dim]")
            yield Input(placeholder="whisper-large-v3-turbo", id="vm-id")
            yield Static("[dim]Display Name (optional):[/dim]")
            yield Input(placeholder="My Whisper Model", id="vm-name")
            with Horizontal(id="modal-footer"):
                yield Static("[#8b949e]Enter[/] [#6e7681]Save[/]   [#8b949e]Esc[/] [#6e7681]Cancel[/]")

    def on_mount(self) -> None:
        self.query_one("#vm-id", Input).focus()

    @on(Input.Submitted)
    def on_submitted(self, event: Input.Submitted) -> None:
        self.action_save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        prov = self.query_one("#vm-provider", Input).value.strip().lower()
        mid = self.query_one("#vm-id", Input).value.strip()
        name = self.query_one("#vm-name", Input).value.strip() or mid
        if not prov or not mid:
            self.app.notify("Provider ID and Model ID are required.", title="Voice", severity="warning", timeout=3.0)
            return
        self.dismiss({"provider": prov, "id": mid, "name": name, "note": "custom"})


class AddVoiceProviderModal(ModalScreen[Optional[Dict[str, str]]]):
    """Modal for adding a custom OpenAI-compatible STT voice provider."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "save", "Save"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Add Custom Voice Provider", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static("[dim]Provider ID (lowercase, e.g. my-whisper):[/dim]")
            yield Input(placeholder="my-whisper", id="vp-id")
            yield Static("[dim]Audio Transcriptions Endpoint URL:[/dim]")
            yield Input(placeholder="http://localhost:8000/v1/audio/transcriptions", id="vp-endpoint")
            yield Static("[dim]API Key (optional for local servers):[/dim]")
            yield Input(placeholder="sk-... (leave empty if not required)", password=True, id="vp-key")
            yield Static("[dim]Default Model ID (optional, auto-added to Models):[/dim]")
            yield Input(placeholder="whisper-1", id="vp-model")
            with Horizontal(id="modal-footer"):
                yield Static("[#8b949e]Enter[/] [#6e7681]Save[/]   [#8b949e]Esc[/] [#6e7681]Cancel[/]")

    def on_mount(self) -> None:
        self.query_one("#vp-id", Input).focus()

    @on(Input.Submitted)
    def on_submitted(self, event: Input.Submitted) -> None:
        self.action_save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        pid = self.query_one("#vp-id", Input).value.strip().lower().replace(" ", "-")
        endpoint = self.query_one("#vp-endpoint", Input).value.strip()
        api_key = self.query_one("#vp-key", Input).value.strip()
        default_model = self.query_one("#vp-model", Input).value.strip()
        if not pid or not endpoint:
            self.app.notify("Provider ID and Endpoint URL are required.", title="Voice", severity="warning", timeout=3.0)
            return
        self.dismiss({
            "id": pid,
            "name": pid,
            "endpoint": endpoint,
            "api_key": api_key,
            "default_model": default_model,
        })


class _VoiceTabButton(Static):
    """Clickable tab button in VoiceModelModal header."""

    class Selected(Message):
        def __init__(self, tab_id: str) -> None:
            super().__init__()
            self.tab_id = tab_id

    def __init__(self, tab_id: str, label: str, **kwargs):
        super().__init__(label, classes="voice-tab-btn", **kwargs)
        self.tab_id = tab_id

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Selected(self.tab_id))


class _VoiceActionBtn(Static):
    """Clickable action button styled like /models bottom action bar."""

    class Clicked(Message):
        def __init__(self, action_id: str) -> None:
            super().__init__()
            self.action_id = action_id

    def __init__(self, action_id: str, label: str, **kwargs):
        super().__init__(label, classes="voice-action-btn", **kwargs)
        self.action_id = action_id

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Clicked(self.action_id))


class VoiceModelModal(ModalScreen[Optional[Dict[str, str]]]):
    """Tabbed modal for selecting voice models (in /models style) & voice settings (/voice)."""

    TABS = [
        ("models", "Models"),
        ("settings", "Settings"),
    ]

    BINDINGS = [
        Binding("escape", "cancel", "Close"),
        Binding("enter", "select_item", "Select"),
        Binding("left", "prev_tab", "Prev Tab", show=False),
        Binding("right", "next_tab", "Next Tab", show=False),
        Binding("ctrl+d", "configure_key", "Set API Key"),
        Binding("ctrl+l", "cycle_language", "Language"),
        Binding("ctrl+a", "add_voice_model", "Add Model", show=False),
        Binding("ctrl+p", "add_voice_provider", "Add Provider", show=False),
        Binding("delete", "delete_custom_item", "Delete", show=False),
    ]

    DEFAULT_CSS = """
    VoiceModelModal #modal-dialog.voice-oc-dialog {
        width: 82;
        max-width: 92%;
        height: 24;
        max-height: 84%;
        background: #0d1117 !important;
        border: none;
        padding: 1 2;
    }
    VoiceModelModal #voice-tabs {
        width: 100%;
        height: 1;
        margin: 0 0 1 0;
    }
    VoiceModelModal .voice-tab-btn {
        width: 1fr;
        height: 1;
        content-align: center middle;
        padding: 0 1;
        margin-right: 1;
        color: #8b949e;
        background: #161b22;
    }
    VoiceModelModal #voice-tab-settings {
        margin-right: 0;
    }
    VoiceModelModal .voice-tab-btn.active {
        color: #ffffff;
        background: #253449;
        text-style: bold;
    }
    VoiceModelModal #voice-top-bar {
        width: 100%;
        height: 1;
        margin: 0 0 1 0;
        background: #0d1117 !important;
        align-vertical: middle;
    }
    VoiceModelModal #voice-top-bar #modal-search,
    VoiceModelModal #voice-top-bar #modal-search:focus,
    VoiceModelModal #voice-top-bar #modal-search.-focus {
        width: 1fr;
        height: 1;
        min-height: 1;
        max-height: 1;
        margin: 0;
        padding: 0;
        background: #0d1117 !important;
        background-tint: transparent !important;
        color: #e6edf3;
        border: none !important;
        outline: none !important;
    }
    VoiceModelModal #voice-top-bar #modal-esc {
        width: auto;
        height: 1;
        margin-left: 2;
        color: #6e7681;
    }
    VoiceModelModal #modal-list {
        width: 100%;
        height: 1fr;
        max-height: 100%;
        background: #0d1117 !important;
        border: none;
        padding: 0;
        margin: 0;
        scrollbar-size-vertical: 0 !important;
        scrollbar-size-horizontal: 0 !important;
    }
    VoiceModelModal OptionList > .option-list--option-highlighted {
        background: #253449;
        color: #ffffff;
    }
    VoiceModelModal #voice-install-status {
        color: #8b949e;
        height: auto;
        margin: 0 0 1 0;
        display: none;
    }
    VoiceModelModal #voice-actions {
        width: 100%;
        height: 1;
        margin: 1 0 0 0;
        align-vertical: middle;
    }
    VoiceModelModal .voice-action-btn {
        width: 1fr;
        height: 1;
        padding: 0 1;
        content-align: center middle;
        background: #21262d;
        color: #e6edf3;
        text-style: bold;
    }
    VoiceModelModal #btn-voice-add-model {
        margin-right: 1;
    }
    VoiceModelModal .voice-action-btn:hover {
        background: #30363d;
        color: #ffffff;
    }
    """

    _SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self, initial_tab: str = "models", **kwargs):
        super().__init__(**kwargs)
        self.settings = get_settings()
        self.active_tab: str = initial_tab if initial_tab in ("models", "settings") else "models"
        self._selected_provider: Optional[str] = None  # None = Providers list, str = Models inside provider
        self._row_entries: List[Dict[str, str]] = []
        self._search_query: str = ""
        self._installing = False
        self._installing_model: Optional[str] = None
        self._installing_pkgs: bool = False
        self._spin_idx: int = 0
        self._spin_timer: Any = None

    def on_unmount(self) -> None:
        self._stop_install_spinner()

    def _start_install_spinner(self) -> None:
        self._stop_install_spinner()
        self._spin_idx = 0
        try:
            self._spin_timer = self.set_interval(0.15, self._tick_install_spinner)
        except Exception:
            self._spin_timer = None

    def _stop_install_spinner(self) -> None:
        if self._spin_timer is not None:
            try:
                self._spin_timer.stop()
            except Exception:
                pass
            self._spin_timer = None

    def _tick_install_spinner(self) -> None:
        if not self._installing or not self.is_mounted:
            self._stop_install_spinner()
            return
        self._spin_idx = (self._spin_idx + 1) % len(self._SPINNER_FRAMES)
        try:
            ol = self.query_one("#modal-list", OptionList)
        except Exception:
            return
        vcfg = self._voice_cfg()
        cur_prov = str(vcfg.get("provider", "local") or "local").lower()
        cur_mod = str(vcfg.get("model", "small") or "small")
        if self.active_tab == "models" and self._installing_model:
            for item in get_all_voice_models():
                if item["provider"] == "local" and item["id"] == self._installing_model:
                    try:
                        ol.replace_option_prompt(
                            f"voice_local_{self._installing_model}",
                            self._render_model_row(item, cur_prov, cur_mod),
                        )
                    except Exception:
                        pass
                    break
        elif self.active_tab == "settings" and self._installing_pkgs:
            try:
                ol.replace_option_prompt("voice_set_deps", self._render_deps_row())
            except Exception:
                pass

    def _render_deps_row(self) -> Text:
        has_fw = self._pkg_installed("faster_whisper")
        has_sd = self._pkg_installed("sounddevice")
        deps_ok = has_fw and has_sd
        dep_row = Text(no_wrap=True, overflow="ellipsis")
        dep_row.append("  Optional Voice Deps:   ", style="dim")
        if self._installing and self._installing_pkgs:
            spin = self._SPINNER_FRAMES[self._spin_idx % len(self._SPINNER_FRAMES)]
            dep_row.append(f"{spin} installing...", style="bold #58a6ff")
        elif deps_ok:
            dep_row.append("✓ installed (faster-whisper + sounddevice)", style="#3fb950")
        else:
            missing = [n for n, ok in (("faster-whisper", has_fw), ("sounddevice", has_sd)) if not ok]
            dep_row.append(f"↓ install missing ({', '.join(missing)})", style="#d29922")
        return dep_row

    def _render_model_row(self, item: Dict[str, str], cur_prov: str, cur_mod: str) -> Text:
        prov = item["provider"]
        mid = item["id"]
        name = item["name"]
        note = item.get("note", "")
        is_active = (prov == cur_prov and mid == cur_mod)
        compact_note = note.split("·")[-1].strip() if "·" in note else note

        row = Text(no_wrap=True, overflow="ellipsis")
        row.append("  ⌬ " if is_active else "    ", style="bold #58a6ff" if is_active else "")
        row.append(f"{name:<34}", style="bold white" if is_active else "white")
        row.append(f"  {compact_note:<14}", style="dim")

        if prov == "local":
            if self._installing and self._installing_model == mid:
                spin = self._SPINNER_FRAMES[self._spin_idx % len(self._SPINNER_FRAMES)]
                row.append(f"  {spin} installing...", style="bold #58a6ff")
            elif is_local_whisper_installed(mid):
                row.append("  ✓", style="#3fb950")
            else:
                row.append("  ↓", style="#6e7681")
        else:
            custom_provs = get_custom_voice_providers()
            if prov in custom_provs:
                row.append("  ✓", style="#3fb950")
            else:
                has_key = bool(self.settings.get_api_key(prov))
                if has_key:
                    row.append("  ✓", style="#3fb950")
                else:
                    row.append("  no key", style="#d29922")
        return row

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="voice-oc-dialog"):
            with Horizontal(id="voice-tabs"):
                for tid, label in self.TABS:
                    btn = _VoiceTabButton(tid, label, id=f"voice-tab-{tid}")
                    if tid == self.active_tab:
                        btn.add_class("active")
                    yield btn

            with Horizontal(id="voice-top-bar"):
                yield Input(placeholder="Search providers or models...", id="modal-search")
                yield Static("esc", id="modal-esc")

            yield Static("", id="voice-install-status", markup=True)
            yield OptionList(id="modal-list")

            with Horizontal(id="voice-actions"):
                yield _VoiceActionBtn("add_model", "+ Add Model", id="btn-voice-add-model")
                yield _VoiceActionBtn("add_provider", "+ Add Provider", id="btn-voice-add-provider")

    @staticmethod
    def _pkg_installed(mod_name: str) -> bool:
        return importlib.util.find_spec(mod_name) is not None

    def _sync_tab_visibility(self) -> None:
        is_models = self.active_tab == "models"
        try:
            self.query_one("#voice-top-bar", Horizontal).styles.display = "block" if is_models else "none"
            self.query_one("#voice-actions", Horizontal).styles.display = "block" if is_models else "none"
        except Exception:
            pass

    def _switch_tab(self, tab_id: str) -> None:
        if tab_id not in ("models", "settings") or tab_id == self.active_tab:
            return
        self.active_tab = tab_id
        for tid, _ in self.TABS:
            try:
                btn = self.query_one(f"#voice-tab-{tid}", _VoiceTabButton)
                btn.set_class(tid == self.active_tab, "active")
            except Exception:
                pass
        self._sync_tab_visibility()
        self.rebuild()
        if self.active_tab == "models":
            self.query_one("#modal-search", Input).focus()
        else:
            self.query_one("#modal-list", OptionList).focus()

    @on(_VoiceTabButton.Selected)
    def _on_tab_selected(self, msg: _VoiceTabButton.Selected) -> None:
        self._switch_tab(msg.tab_id)

    @on(_VoiceActionBtn.Clicked)
    def _on_action_btn(self, msg: _VoiceActionBtn.Clicked) -> None:
        if msg.action_id == "add_model":
            self.action_add_voice_model()
        elif msg.action_id == "add_provider":
            self.action_add_voice_provider()

    def action_prev_tab(self) -> None:
        if self.focused and getattr(self.focused, "id", "") == "modal-search":
            return
        self._switch_tab("models" if self.active_tab == "settings" else "settings")

    def action_next_tab(self) -> None:
        if self.focused and getattr(self.focused, "id", "") == "modal-search":
            return
        self._switch_tab("settings" if self.active_tab == "models" else "models")

    def on_mount(self) -> None:
        self._sync_tab_visibility()
        self.rebuild()
        if self.active_tab == "models":
            self.query_one("#modal-search", Input).focus()
        else:
            self.query_one("#modal-list", OptionList).focus()

    @on(Input.Changed, "#modal-search")
    def _on_search_changed(self, event: Input.Changed) -> None:
        self._search_query = event.value.strip().lower()
        self.rebuild()

    @on(Input.Submitted, "#modal-search")
    def _on_search_submitted(self, event: Input.Submitted) -> None:
        self.action_select_item()

    def on_key(self, event: events.Key) -> None:
        if self.active_tab == "models" and self.focused and getattr(self.focused, "id", "") == "modal-search":
            if event.key in ("down", "up"):
                ol = self.query_one("#modal-list", OptionList)
                if event.key == "down":
                    ol.action_cursor_down()
                else:
                    ol.action_cursor_up()
                event.prevent_default()
                event.stop()

    def _voice_cfg(self) -> Dict[str, Any]:
        cfg = self.settings.config.setdefault("voice", {})
        if not isinstance(cfg, dict):
            cfg = {}
            self.settings.config["voice"] = cfg
        return cfg

    def rebuild(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        prev = ol.highlighted
        ol.clear_options()
        self._row_entries = []

        vcfg = self._voice_cfg()
        cur_prov = str(vcfg.get("provider", "local") or "local").lower()
        cur_mod = str(vcfg.get("model", "small") or "small")
        cur_lang = str(vcfg.get("language", "auto") or "auto")
        cur_mode = str(vcfg.get("mode", "auto") or "auto").lower()
        if cur_mode == "record":
            cur_mode = "recording"
        if cur_mode not in VOICE_CAPTURE_MODES:
            cur_mode = "auto"

        if self.active_tab == "settings":
            lang_row = Text(no_wrap=True, overflow="ellipsis")
            lang_row.append("  Language:              ", style="dim")
            lang_row.append(cur_lang, style="bold #58a6ff")
            ol.add_option(Option(lang_row, id="voice_set_lang"))
            self._row_entries.append({"kind": "language"})

            mode_row = Text(no_wrap=True, overflow="ellipsis")
            mode_row.append("  Capture Mode:          ", style="dim")
            mode_row.append(cur_mode, style="bold #e6edf3")
            ol.add_option(Option(mode_row, id="voice_set_mode"))
            self._row_entries.append({"kind": "mode"})

            ol.add_option(Option(self._render_deps_row(), id="voice_set_deps"))
            self._row_entries.append({"kind": "install_deps"})

            active_row = Text(no_wrap=True, overflow="ellipsis")
            active_row.append("  Active Model:          ", style="dim")
            active_row.append(f"{cur_prov}:{cur_mod}", style="#8b949e")
            ol.add_option(Option(active_row, id="voice_set_active"))
            self._row_entries.append({"kind": "info"})

            ol.highlighted = min(prev, len(self._row_entries) - 1) if (prev is not None and 0 <= prev < len(self._row_entries)) else 0
            return

        # Models tab — /models style: Providers -> Models in-place navigation
        q = self._search_query
        all_models = get_all_voice_models()
        custom_provs = get_custom_voice_providers()

        if self._selected_provider is not None:
            prov = self._selected_provider
            label = _PROVIDER_LABELS.get(prov, f"{prov} (Custom)")
            back_row = Text(no_wrap=True, overflow="ellipsis")
            back_row.append(f"  ← Back to Providers   ", style="#8b949e")
            back_row.append(label, style="bold #58a6ff")
            ol.add_option(Option(back_row, id="voice_back"))
            self._row_entries.append({"kind": "back"})

            prov_models = [m for m in all_models if m["provider"] == prov]
            for item in prov_models:
                if q and q not in f"{item['id']} {item['name']} {item.get('note', '')}".lower():
                    continue
                mid = item["id"]
                ol.add_option(
                    Option(self._render_model_row(item, cur_prov, cur_mod), id=f"voice_{prov}_{mid}")
                )
                self._row_entries.append({
                    "kind": "model",
                    "provider": prov,
                    "model": mid,
                    "custom": item.get("custom", ""),
                })

            ol.highlighted = 1 if len(self._row_entries) > 1 else 0
            return

        # Top level: Providers list (or direct model matches if searching)
        grouped: Dict[str, List[Dict[str, str]]] = {}
        for item in all_models:
            grouped.setdefault(item["provider"], []).append(item)
        for cpid in custom_provs:
            grouped.setdefault(cpid, [])

        provider_order = ["local", "groq", "openai", "ovh"] + [
            p for p in grouped.keys() if p not in ("local", "groq", "openai", "ovh")
        ]

        if q:
            # Show matching models directly when searching
            for item in all_models:
                hay = f"{item['provider']} {item['id']} {item['name']} {item.get('note', '')}".lower()
                if q in hay:
                    prov = item["provider"]
                    mid = item["id"]
                    ol.add_option(
                        Option(self._render_model_row(item, cur_prov, cur_mod), id=f"voice_{prov}_{mid}")
                    )
                    self._row_entries.append({
                        "kind": "model",
                        "provider": prov,
                        "model": mid,
                        "custom": item.get("custom", ""),
                    })
            if self._row_entries:
                ol.highlighted = 0
            return

        for prov in provider_order:
            if prov not in grouped:
                continue
            items = grouped[prov]
            label = _PROVIDER_LABELS.get(prov, f"{prov} (Custom)")
            is_active_prov = (prov == cur_prov)
            row = Text(no_wrap=True, overflow="ellipsis")
            row.append("  ⌬ " if is_active_prov else "    ", style="bold #58a6ff" if is_active_prov else "")
            row.append(f"{label:<28}", style="bold white" if is_active_prov else "white")
            row.append(f"  {len(items)} models", style="dim")
            if prov == "local":
                row.append("   offline", style="#3fb950")
            elif prov in custom_provs:
                row.append("   custom ✓", style="#3fb950")
            elif self.settings.get_api_key(prov):
                row.append("   connected ✓", style="#3fb950")
            else:
                row.append("   no key", style="#d29922")
            ol.add_option(Option(row, id=f"voice_prov_{prov}"))
            self._row_entries.append({"kind": "provider", "provider": prov})

        if prev is not None and 0 <= prev < len(self._row_entries):
            ol.highlighted = prev
        elif self._row_entries:
            ol.highlighted = 0

    def action_cancel(self) -> None:
        if self._installing:
            self.app.notify("Please wait for the voice model download to finish.", title="Voice", timeout=2.5)
            return
        if self.active_tab == "models" and self._selected_provider is not None:
            self._selected_provider = None
            self.rebuild()
            return
        self.dismiss(None)

    def action_cycle_language(self) -> None:
        if self._installing:
            return
        vcfg = self._voice_cfg()
        cur = str(vcfg.get("language", "auto") or "auto").lower()
        nxt = VOICE_LANGUAGES[(VOICE_LANGUAGES.index(cur) + 1) % len(VOICE_LANGUAGES)] if cur in VOICE_LANGUAGES else "auto"
        vcfg["language"] = nxt
        self.settings.save_config()
        self.rebuild()

    def _edit_language(self) -> None:
        vcfg = self._voice_cfg()
        cur = str(vcfg.get("language", "auto") or "auto").lower()

        def _on_saved(val: Optional[str]) -> None:
            if val:
                vcfg["language"] = val
                self.settings.save_config()
                self.rebuild()

        self.app.push_screen(VoiceLanguageModal(cur), _on_saved)

    def action_add_voice_model(self) -> None:
        if self._installing:
            return
        vcfg = self._voice_cfg()
        default_prov = self._selected_provider or str(vcfg.get("provider", "groq") or "groq").lower()

        def _on_added(data: Optional[Dict[str, str]]) -> None:
            if not data:
                return
            cmodels = vcfg.setdefault("custom_models", [])
            if not isinstance(cmodels, list):
                cmodels = []
                vcfg["custom_models"] = cmodels
            cmodels.append(data)
            self.settings.save_config()
            self.app.notify(f"Added voice model {data['provider']}:{data['id']}", title="Voice", timeout=2.5)
            self.rebuild()

        self.app.push_screen(AddVoiceModelModal(default_prov), _on_added)

    def action_add_voice_provider(self) -> None:
        if self._installing:
            return
        vcfg = self._voice_cfg()

        def _on_added(data: Optional[Dict[str, str]]) -> None:
            if not data:
                return
            cprovs = vcfg.setdefault("custom_providers", {})
            if not isinstance(cprovs, dict):
                cprovs = {}
                vcfg["custom_providers"] = cprovs
            pid = data["id"]
            cprovs[pid] = {
                "name": data["name"],
                "endpoint": data["endpoint"],
                "api_key": data.get("api_key", ""),
            }
            if data.get("default_model"):
                cmodels = vcfg.setdefault("custom_models", [])
                if not isinstance(cmodels, list):
                    cmodels = []
                    vcfg["custom_models"] = cmodels
                cmodels.append({
                    "provider": pid,
                    "id": data["default_model"],
                    "name": data["default_model"],
                    "note": "custom",
                })
            self.settings.save_config()
            self.app.notify(f"Added voice provider '{pid}'", title="Voice", timeout=2.5)
            self.rebuild()

        self.app.push_screen(AddVoiceProviderModal(), _on_added)

    def action_delete_custom_item(self) -> None:
        if self._installing or self.active_tab != "models":
            return
        if self.focused and getattr(self.focused, "id", "") == "modal-search":
            return
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None or not (0 <= idx < len(self._row_entries)):
            return
        entry = self._row_entries[idx]
        if entry.get("kind") != "model" or not entry.get("custom"):
            self.app.notify("Only custom voice models can be deleted here.", title="Voice", timeout=2.5)
            return
        vcfg = self._voice_cfg()
        cmodels = vcfg.get("custom_models", [])
        if isinstance(cmodels, list):
            vcfg["custom_models"] = [
                m for m in cmodels
                if not (
                    isinstance(m, dict)
                    and str(m.get("provider", "")).lower() == entry["provider"]
                    and str(m.get("id", "")) == entry["model"]
                )
            ]
            self.settings.save_config()
            self.app.notify(f"Deleted custom voice model {entry['model']}", title="Voice", timeout=2.5)
            self.rebuild()

    def action_configure_key(self) -> None:
        if self._installing:
            return
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        prov = self._selected_provider or ""
        if idx is not None and 0 <= idx < len(self._row_entries):
            prov = self._row_entries[idx].get("provider", "") or prov
        if not prov or prov == "local":
            self.app.notify("Local Whisper does not require an API key.", title="Voice", timeout=2.5)
            return

        from .api_key import ApiKeyModal

        def _on_saved(saved: Optional[bool]) -> None:
            if saved:
                self.rebuild()

        self.app.push_screen(ApiKeyModal(prov), _on_saved)

    def _install_voice_packages(self) -> None:
        if self._installing:
            return
        if self._pkg_installed("faster_whisper") and self._pkg_installed("sounddevice"):
            self.app.notify("Optional voice packages are already installed.", title="Voice", timeout=2.5)
            return
        self._installing = True
        self._installing_pkgs = True
        st = self.query_one("#voice-install-status", Static)
        st.styles.display = "block"
        st.update("[b #58a6ff]Installing[/] optional voice packages (faster-whisper, sounddevice)...")
        self.rebuild()
        self._start_install_spinner()

        def _worker() -> None:
            err = ""
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "faster-whisper", "sounddevice"],
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                if proc.returncode != 0:
                    err = (proc.stderr or proc.stdout or f"pip exited with {proc.returncode}").strip().splitlines()[-1]
            except Exception as exc:
                err = str(exc)
            self.app.call_from_thread(self._finish_pkg_install, err)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_pkg_install(self, err: str) -> None:
        self._installing = False
        self._installing_pkgs = False
        self._stop_install_spinner()
        st = self.query_one("#voice-install-status", Static)
        if err:
            st.update(f"[#f85149]Package install failed: {err}[/]")
            self.app.notify(err, title="Voice Install Failed", severity="error", timeout=5.0)
            self.rebuild()
            return
        st.update("[b #3fb950]Installed[/] faster-whisper and sounddevice.")
        self.app.notify("Voice packages installed!", title="Voice", timeout=3.0)
        self.rebuild()

    def _install_and_select_local(self, mid: str) -> None:
        self._installing = True
        self._installing_model = mid
        st = self.query_one("#voice-install-status", Static)
        st.styles.display = "block"
        st.update(
            f"[b #58a6ff]Downloading[/] local Whisper [b white]{mid}[/] into models/whisper/..."
        )
        self.rebuild()
        self._start_install_spinner()

        def _worker() -> None:
            err = ""
            try:
                install_local_whisper_model(mid)
            except Exception as exc:
                err = str(exc)
            self.app.call_from_thread(self._finish_local_install, mid, err)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_local_install(self, mid: str, err: str) -> None:
        self._installing = False
        self._installing_model = None
        self._stop_install_spinner()
        if err:
            self.query_one("#voice-install-status", Static).update(f"[#f85149]Install failed: {err}[/]")
            self.app.notify(err, title="Voice Install Failed", severity="error", timeout=5.0)
            self.rebuild()
            return

        vcfg = self._voice_cfg()
        vcfg["provider"] = "local"
        vcfg["model"] = mid
        self.settings.save_config()
        self.rebuild()
        self.query_one("#voice-install-status", Static).update(
            f"[b #3fb950]Installed[/] Whisper [b white]{mid}[/]."
        )
        self.dismiss({"provider": "local", "model": mid, "language": str(vcfg.get("language", "auto"))})

    def action_select_item(self) -> None:
        if self._installing:
            return
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None or not (0 <= idx < len(self._row_entries)):
            return
        entry = self._row_entries[idx]
        kind = entry.get("kind")
        if kind == "back":
            self._selected_provider = None
            self.rebuild()
            return
        if kind == "provider":
            self._selected_provider = entry["provider"]
            self.rebuild()
            return
        if kind == "language":
            self._edit_language()
            return
        if kind == "mode":
            vcfg = self._voice_cfg()
            cur_mode = str(vcfg.get("mode", "auto") or "auto").lower()
            if cur_mode == "record":
                cur_mode = "recording"
            nxt = VOICE_CAPTURE_MODES[(VOICE_CAPTURE_MODES.index(cur_mode) + 1) % len(VOICE_CAPTURE_MODES)] if cur_mode in VOICE_CAPTURE_MODES else "auto"
            vcfg["mode"] = nxt
            self.settings.save_config()
            self.rebuild()
            return
        if kind == "install_deps":
            self._install_voice_packages()
            return
        if kind == "info":
            self._switch_tab("models")
            return

        prov = entry["provider"]
        mid = entry["model"]
        custom_provs = get_custom_voice_providers()
        if prov == "local":
            if not is_local_whisper_installed(mid):
                self._install_and_select_local(mid)
                return
        elif prov not in custom_provs and not self.settings.get_api_key(prov):
            self.action_configure_key()
            return

        vcfg = self._voice_cfg()
        vcfg["provider"] = prov
        vcfg["model"] = mid
        self.settings.save_config()
        self.dismiss({"provider": prov, "model": mid, "language": str(vcfg.get("language", "auto"))})

    @on(OptionList.OptionSelected)
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_select_item()
