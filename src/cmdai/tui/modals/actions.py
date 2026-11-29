from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option


class ActionMenuModal(ModalScreen[str]):

    BINDINGS = [
        Binding("escape", "cancel", "Close"),
        Binding("enter", "select_action", "Execute"),
        Binding("1", "pick_1", "Copy", show=False),
        Binding("2", "pick_2", "Revert", show=False),
        Binding("3", "pick_3", "Delete", show=False),
    ]

    ACTIONS = [
        ("copy", "Copy user message"),
        ("revert", "Revert turn & restore prompt to input (undo)"),
        ("delete", "Delete entire turn (user + response)"),
    ]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Message Actions", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield OptionList(
                Option("  Copy user message"),
                Option("  Revert turn & restore prompt to input (undo)"),
                Option("  Delete entire turn (user + response)"),
                id="modal-list",
            )

    def action_cancel(self) -> None:
        self.dismiss("")

    def action_pick_1(self) -> None:
        self.dismiss("copy")

    def action_pick_2(self) -> None:
        self.dismiss("revert")

    def action_pick_3(self) -> None:
        self.dismiss("delete")

    def action_select_action(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        if ol.highlighted is not None and ol.highlighted < len(self.ACTIONS):
            self.dismiss(self.ACTIONS[ol.highlighted][0])

    @on(OptionList.OptionSelected)
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_select_action()
