import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cmdai.tui.modals.checkpoints import CheckpointsModal
from cmdai.tui.modals.custom_commands import CustomCommandsModal
from cmdai.tui.modals.git_modal import GitBranchesModal
from cmdai.tui.modals.help import InfoModal
from cmdai.tui.modals.memory import MemoryAddModal
from cmdai.tui.modals.models import (
    ModelSelectModal,
    OrchestratorNameModal,
    _FocusableActionButton,
    _OPENCODE_MODAL_CSS,
)
from cmdai.tui.modals.sessions import RenameSessionModal


def test_models_save_button_is_focusable_and_ctrl_s_has_priority():
    assert _FocusableActionButton.can_focus is True
    ctrl_s = [b for b in ModelSelectModal.BINDINGS if b.key == "ctrl+s"]
    assert ctrl_s, "Expected ctrl+s binding on ModelSelectModal"
    assert ctrl_s[0].priority is True


def test_custom_commands_has_priority_ctrl_s():
    ctrl_s = [b for b in CustomCommandsModal.BINDINGS if b.key == "ctrl+s"]
    assert ctrl_s, "Expected ctrl+s binding on CustomCommandsModal"
    assert ctrl_s[0].priority is True


def test_save_and_action_modals_do_not_use_green_button_bg():
    css_sources = {
        "models_oc": _OPENCODE_MODAL_CSS,
        "orch_name": OrchestratorNameModal.DEFAULT_CSS,
        "memory_add": MemoryAddModal.DEFAULT_CSS,
        "rename_session": RenameSessionModal.DEFAULT_CSS,
        "checkpoints": CheckpointsModal.DEFAULT_CSS,
        "git_modal": GitBranchesModal.DEFAULT_CSS,
        "info_modal": InfoModal.DEFAULT_CSS,
    }
    for name, css in css_sources.items():
        assert "#1b3826" not in css, f"{name} still contains green #1b3826 button background"
        assert "#234730" not in css, f"{name} still contains green #234730 hover background"
