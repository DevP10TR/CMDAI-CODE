"""Wspolna paleta edytora - port 1:1 z CLI (`src/cmdai/tui/styles.py`).

CLI jest zrodlem prawdy dla wygladu: czarne tlo aplikacji, `#161b22` na
paskach, `#0d1117` na arkuszach (modal / kod), `#21262d` na separatorach
i akcenty `#58a6ff` / `#3fb950` / `#f85149`. Motyw `TextArea` odwzorowuje
Pygments "github-dark", ktorego CLI uzywa do kodu (`cards.py`:
`Syntax(..., theme="github-dark")`), zeby skladnia w edytorze miala te
same kolory co bloki kodu w CLI.

Ten modul jest jedynym miejscem, gdzie trzymamy hex-y wspolne dla
widgetow. CSS w widgetach nadal ma literaly (Textual parsuje je raz),
ale kazdy nowy kolor powinien isc przez te stale.
"""
from __future__ import annotations

from rich.style import Style
from textual.widgets.text_area import TextAreaTheme

# --- Powierzchnie -----------------------------------------------------------
BG_APP = "#000000"          # ekran, taby, explorer, status, welcome
BG_SURFACE = "#0d1117"      # edytor kodu, arkusz diffa, panel, modale
BG_BAR = "#161b22"          # top bar, aktywny tab, panel tabs, find bar
BG_HOVER = "#21262d"        # hover / aktywny wiersz
BORDER = "#21262d"          # separatory, obramowania
BORDER_STRONG = "#30363d"   # scrollbary, tooltipy

# --- Tekst ------------------------------------------------------------------
TEXT_PRIMARY = "#e6edf3"
TEXT_BODY = "#c9d1d9"
TEXT_SECONDARY = "#8b949e"
TEXT_MUTED = "#6e7681"
TEXT_FAINT = "#484f58"

# --- Akcenty ----------------------------------------------------------------
BLUE = "#58a6ff"
BLUE_STRONG = "#1f6feb"
PURPLE = "#bc8cff"
YELLOW = "#d29922"
GREEN = "#3fb950"
GREEN_BRIGHT = "#7ee787"
GREEN_BG = "#1b3826"
GREEN_BG_HOVER = "#234730"
RED = "#f85149"
RED_BG = "#3a1d20"
RED_BG_HOVER = "#4d2529"

# --- Diff (kolory z `agent/render.py: render_edit_diff_opencode`) -----------
DIFF_ADD_BG = "#133a1b"
DIFF_ADD_GUTTER = "#236e37"
DIFF_DEL_BG = "#3d1418"
DIFF_DEL_GUTTER = "#8c3238"

# --- Zaznaczenie / wyszukiwanie --------------------------------------------
SELECTION_BG = "#253449"
SEARCH_BG = "#3a2d0d"
SEARCH_CURRENT_BG = "#4d3a0e"

TEXTAREA_THEME_NAME = "cmdai_cli"


def _s(spec: str) -> Style:
    return Style.parse(spec)


# Mapowanie nazw z tree-sitter na palete Pygments "github-dark".
_SYNTAX = {
    "comment": TEXT_SECONDARY,
    "string": "#a5d6ff",
    "string.documentation": "#a5d6ff",
    "inline_code": "#a5d6ff",
    "info_string": "#a5d6ff",
    "keyword": "#ff7b72",
    "keyword.function": "#ff7b72",
    "keyword.return": "#ff7b72",
    "keyword.operator": "#ff7b72",
    "conditional": "#ff7b72",
    "repeat": "#ff7b72",
    "exception": "#ff7b72",
    "include": "#ff7b72",
    "operator": "#c9d1d9",
    "number": "#79c0ff",
    "float": "#79c0ff",
    "constant.builtin": "#79c0ff",
    "boolean": "#79c0ff",
    "json.null": "#79c0ff",
    "function": "#d2a8ff",
    "function.call": "#d2a8ff",
    "method": "#d2a8ff",
    "method.call": "#d2a8ff",
    "constructor": "#d2a8ff",
    "class": "#ffa657",
    "type": "#ffa657",
    "type.class": "#ffa657",
    "type.builtin": "#ffa657",
    "tag": "#7ee787",
    "yaml.field": "#79c0ff",
    "json.label": "#79c0ff",
    "toml.type": "#79c0ff",
    "toml.datetime": "#d2a8ff",
    "css.property": "#79c0ff",
    "heading": "#79c0ff",
    "heading.marker": TEXT_MUTED,
    "list.marker": TEXT_MUTED,
    "link.uri": "#a5d6ff",
    "link.label": "#79c0ff",
    "punctuation.bracket": TEXT_BODY,
    "punctuation.delimiter": TEXT_BODY,
    "punctuation.special": TEXT_BODY,
}

TEXTAREA_THEME = TextAreaTheme(
    name=TEXTAREA_THEME_NAME,
    base_style=_s(f"{TEXT_BODY} on {BG_SURFACE}"),
    gutter_style=_s(f"{TEXT_FAINT} on {BG_SURFACE}"),
    cursor_style=_s(f"{BG_SURFACE} on {TEXT_BODY}"),
    cursor_line_style=_s(f"on {BG_BAR}"),
    cursor_line_gutter_style=_s(f"{TEXT_BODY} on {BG_BAR}"),
    bracket_matching_style=_s(f"bold on {BG_HOVER}"),
    selection_style=_s(f"on {SELECTION_BG}"),
    syntax_styles={name: _s(color) for name, color in _SYNTAX.items()},
)
