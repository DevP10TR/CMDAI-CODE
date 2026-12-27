"""Modal for /oauth: connect, browse, and remove OAuth accounts (SessionsModal parity)."""

from __future__ import annotations

from typing import Optional

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.oauth import OAUTH_PROVIDER_SPECS, get_oauth_manager, oauth_providers


class _OAuthSearchInput(Input):
    """Search input that forwards up/down/enter navigation to OAuthModal."""

    def _on_key(self, event: events.Key) -> None:
        modal = self.screen
        if not isinstance(modal, OAuthModal):
            return
        if event.key in ("down", "up"):
            ol = modal.query_one("#modal-list", OptionList)
            if event.key == "down":
                ol.action_cursor_down()
            else:
                ol.action_cursor_up()
            event.prevent_default()
            event.stop()
        elif event.key == "enter":
            modal.action_select_item()
            event.prevent_default()
            event.stop()


class OAuthModal(ModalScreen[Optional[str]]):
    """Manage OAuth-connected provider accounts (exposed in /models)."""

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True),
        Binding("enter", "select_item", "Connect"),
        Binding("delete", "remove_selected", "Remove"),
    ]

    DEFAULT_CSS = """
    #oauth-status {
        color: #8b949e;
        height: auto;
        margin: 0 0 1 0;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="sessions-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("OAuth Accounts", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")

            yield _OAuthSearchInput(placeholder="Filter accounts or providers...", id="modal-search")
            yield Static("", id="oauth-status")
            yield OptionList(id="modal-list")

            with Horizontal(id="modal-footer"):
                yield Static(
                    "[#8b949e]Enter[/] [#6e7681]Connect[/]   [#8b949e]Del[/] [#6e7681]Remove[/]   [#6e7681]Connected accounts appear in /models[/]",
                    id="oauth-footer-text",
                )

    def on_mount(self) -> None:
        self._reload_list()
        self.query_one("#modal-search", _OAuthSearchInput).focus()

    @on(Input.Changed, "#modal-search")
    def _on_search_changed(self) -> None:
        self._reload_list()

    def _set_status(self, text: str) -> None:
        self.query_one("#oauth-status", Static).update(text)

    def _reload_list(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        ol.clear_options()
        q = self.query_one("#modal-search", _OAuthSearchInput).value.strip().lower()
        mgr = get_oauth_manager()

        accounts = mgr.list_accounts()
        if accounts:
            ol.add_option(Option("[bold #8b949e]Connected Accounts[/]", id="__hdr_conn__", disabled=True))
            for acc in accounts:
                label = f"{acc.label} ({acc.id})"
                if q and q not in label.lower() and q not in acc.provider.lower():
                    continue
                badge = "[#f85149]expired[/]" if acc.is_expired() else "[#3fb950]connected[/]"
                ol.add_option(Option(f"  {acc.label}  [dim]{acc.id}[/]  {badge}", id=f"acc:{acc.id}"))

        ol.add_option(Option("[bold #8b949e]Connect New Provider[/]", id="__hdr_new__", disabled=True))
        for prov_id, spec in oauth_providers().items():
            name = str(spec.get("name", prov_id))
            if q and q not in name.lower() and q not in prov_id.lower():
                continue
            flow = str(spec.get("flow", "oauth")).upper()
            ol.add_option(Option(f"  + {name}  [dim]({flow})[/]", id=f"login:{prov_id}"))

    def _selected_id(self) -> Optional[str]:
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None:
            return None
        opt = ol.get_option_at_index(idx)
        return str(opt.id) if opt and opt.id else None

    @on(OptionList.OptionSelected, "#modal-list")
    def _on_option_selected(self) -> None:
        self.action_select_item()

    def action_select_item(self) -> None:
        sel = self._selected_id()
        if not sel or sel.startswith("__hdr"):
            return
        if sel.startswith("acc:"):
            acc_id = sel[4:]
            self._set_status(f"Account [#58a6ff]{acc_id}[/] is active in /models (press Del to remove).")
            return
        if sel.startswith("login:"):
            prov = sel[6:]
            mgr = get_oauth_manager()
            if prov == "openrouter_oauth":
                self._set_status("Opening browser for OpenRouter OAuth...")
                acc, err = mgr.start_openrouter_pkce_flow()
                if acc:
                    self._set_status(f"[#3fb950]Connected:[/] {acc.label} ({acc.id}) — now in /models")
                    self._reload_list()
                else:
                    self._set_status(f"[#f85149]{err or 'OpenRouter login failed'}[/]")
            elif prov == "github_copilot":
                data, err = mgr.start_github_copilot_device_flow()
                if data:
                    code = data.get("user_code", "")
                    uri = data.get("verification_uri", "")
                    self._set_status(f"Enter code [bold #e6edf3]{code}[/] at [#58a6ff]{uri}[/]")
                else:
                    self._set_status(f"[#f85149]{err or 'GitHub Copilot login failed'}[/]")
            elif prov == "opencode_oauth":
                import webbrowser
                url = str(OAUTH_PROVIDER_SPECS["opencode_oauth"]["auth_url"])
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
                self._set_status(f"Opened [#58a6ff]{url}[/] — sign in to OpenCode Zen.")
            else:
                self._set_status(f"OAuth flow for {prov} requires client credentials in env.")

    def action_remove_selected(self) -> None:
        sel = self._selected_id()
        if not sel or not sel.startswith("acc:"):
            self._set_status("Select a connected account to remove.")
            return
        acc_id = sel[4:]
        if get_oauth_manager().remove_account(acc_id):
            self._set_status(f"Removed account [#8b949e]{acc_id}[/].")
            self._reload_list()

    def action_close(self) -> None:
        self.dismiss(None)
