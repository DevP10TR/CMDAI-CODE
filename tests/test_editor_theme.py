"""Strażnik palety edytora: wszystko ma iść z motywu CLI."""

from pathlib import Path

from cmdai.editor.ui import theme
from cmdai.editor.ui.diff_view import DIFF_VIEW_CSS

_UI_DIR = Path(theme.__file__).resolve().parent

# Kolory, które zostały zastąpione paletą CLI. Jeśli któryś wróci do
# widgetu, edytor znowu odjedzie od reszty aplikacji.
_BANNED = {
    "#090d13",  # stare tło treści
    "#1f1f1f",  # tło motywu vscode_dark
    "#121721",  # stary nagłówek diffa
    "#0f291e",  # stary tint dodanych linii
    "#2d1216",  # stary tint usuniętych linii
    "#111b27",  # stary nagłówek hunk
    "#aff5b4",
    "#ffdcd7",
    "#1f2937",
    "#1f3b57",  # stare zaznaczenie
    "#2b5c8a",  # stare bieżące trafienie
    "#332a10",  # stare tło warning
    "#3a1418",  # stare tło error
}


def _hex(color) -> str:
    return color.get_truecolor().hex


def test_textarea_theme_matches_cli_palette() -> None:
    text_area_theme = theme.TEXTAREA_THEME
    assert text_area_theme.name == theme.TEXTAREA_THEME_NAME
    assert _hex(text_area_theme.base_style.bgcolor) == theme.BG_SURFACE
    assert _hex(text_area_theme.base_style.color) == theme.TEXT_BODY
    assert _hex(text_area_theme.gutter_style.color) == theme.TEXT_FAINT
    assert _hex(text_area_theme.selection_style.bgcolor) == theme.SELECTION_BG
    assert _hex(text_area_theme.cursor_line_style.bgcolor) == theme.BG_BAR
    assert _hex(text_area_theme.syntax_styles["keyword"].color) == "#ff7b72"
    assert _hex(text_area_theme.syntax_styles["string"].color) == "#a5d6ff"
    assert _hex(text_area_theme.syntax_styles["function"].color) == "#d2a8ff"


def test_diff_uses_cli_tints() -> None:
    assert theme.DIFF_ADD_BG == "#133a1b"
    assert theme.DIFF_ADD_GUTTER == "#236e37"
    assert theme.DIFF_DEL_BG == "#3d1418"
    assert theme.DIFF_DEL_GUTTER == "#8c3238"
    assert theme.SELECTION_BG in DIFF_VIEW_CSS
    assert theme.GREEN_BG in DIFF_VIEW_CSS
    assert theme.RED_BG in DIFF_VIEW_CSS


def test_no_legacy_editor_colors() -> None:
    offenders = []
    for path in _UI_DIR.glob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        for color in _BANNED:
            if color in text:
                offenders.append(f"{path.name}: {color}")
    assert not offenders, "Legacy colors returned: " + ", ".join(offenders)
