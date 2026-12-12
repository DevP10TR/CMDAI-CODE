"""Small guards for the CLI-style editor chrome."""

from cmdai.editor.ui import search_pane, terminal, welcome
from cmdai.editor.ui.app import FullscreenCheckpointsModal, FullscreenGitModal


def test_terminal_uses_a_normal_prompt() -> None:
    assert terminal.EditorBottomTerminal._prompt_for(None, r"C:\proj") == "PS C:\\proj> "


def test_welcome_logo_is_white() -> None:
    assert welcome.EmptyEditorWelcome.GRADIENT == ["#ffffff"]


def test_search_tab_has_its_own_input() -> None:
    css = search_pane.SearchPane.DEFAULT_CSS
    assert "#project-search-input" in css
    assert "#search-results" in css


def test_git_and_checkpoints_fill_the_editor() -> None:
    assert FullscreenGitModal is not None
    assert FullscreenCheckpointsModal is not None
    assert "#git-dialog" in FullscreenGitModal.CSS
    assert "height: 100%;" in FullscreenGitModal.CSS
    assert "#checkpoints-dialog" in FullscreenCheckpointsModal.CSS
    assert "height: 100%;" in FullscreenCheckpointsModal.CSS
