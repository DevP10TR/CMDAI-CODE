"""The CMDAI CODE mark (two nested C's) drawn for a terminal.

Braille dots leave a gap between the lines, so the mark is made of block
characters, which touch. Each column is one bar whose ends are set to an eighth
of a line: the slopes step evenly, the sides fall on whole columns, and the
bottom mirrors the top. Two flat colours, no blending.

There is one drawing, 24 columns by 14 lines. The smaller ones are that drawing
scaled by sixths, because only then every side still falls on a (half) column
and the strokes keep their proportions.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Dict, List, Tuple

WHITE, BLUE = "#f4f4f5", "#3b82f6"

SIZES = {14: 6, 12: 5, 9: 4, 7: 3}  # lines -> sixths of the full width
HALF = 12  # columns from the centre to the side

# assets/logo.svg measured from its centre, in columns of the full drawing:
# colour, half height, half width, half of the opening.
SHAPES = ((WHITE, 14.0, 12, 4.748), (BLUE, 7.061, 6, 1.583))
SLOPE = 0.58
SIDE, EDGE = 3, 3.652  # stroke, measured across and down

LOWER = " ▁▂▃▄▅▆▇█"
FULL = 0xFF


def _glyphs(color: bool, halves: bool) -> Dict[Tuple[int, int], Tuple[str, bool]]:
    """Filled eighths (bit 0 on top) of the left and right half -> character, reversed."""
    out = {(0, 0): (" ", False), (0xF0, 0xF0): ("▄", False), (0x0F, 0x0F): ("▀", False), (FULL, FULL): ("█", False)}
    if color:  # reversing needs colour support
        for n in range(1, 8):
            top = (1 << 8 - n) - 1
            out[FULL & ~top, FULL & ~top] = (LOWER[n], False)
            out.setdefault((top, top), (LOWER[n], True))
    if halves:
        parts = (0, 0x0F, 0xF0, FULL)
        for left, chars in zip(parts, (" ▝▗▐", "▘▀▚▜", "▖▞▄▟", "▌▛▙█")):
            for right, char in zip(parts, chars):
                out.setdefault((left, right), (char, False))
    return out


def _bar(shape, offset: float, rows: int, row: int) -> int:
    """The filled eighths of line `row`, `offset` full-size columns right of the centre."""
    _, height, width, opening = shape
    away = abs(offset)
    if away >= width:
        return 0
    top = height - SLOPE * away
    bottom = top - EDGE
    if offset > 0:
        bottom = max(bottom, opening)
    elif away >= width - SIDE:
        bottom = 0.0
    mask = 0
    for n in range(8):
        y = abs((row + (n + 0.5) / 8) / rows * 2 - 1) * SHAPES[0][1]
        if bottom <= y <= top:
            mask |= 1 << n
    return mask


def fit(room: int) -> int:
    """The largest size for `room` lines, 0 if there is none."""
    return max((rows for rows in SIZES if rows <= room), default=0)


def _flip(mask: int) -> int:
    return int(f"{mask:08b}"[::-1], 2)


@lru_cache(maxsize=16)
def draw(rows: int, color: bool = True) -> str:
    """The mark as rich markup (or plain text without colour); `rows` is one of SIZES."""
    sixths = SIZES[rows]
    halves = sixths % 2 == 1  # sides fall on half columns
    glyphs = _glyphs(color, halves)
    half = HALF * sixths // 6
    lines: List[str] = []
    for row in range(rows):
        line = ""
        below = row * 2 >= rows  # picked from the line above the centre it mirrors
        for col in range(-half, half):
            spots = (col + 0.25, col + 0.75) if halves else (col + 0.5, col + 0.5)
            cells = []
            for shape in SHAPES:
                masks = tuple(_bar(shape, spot * 6 / sixths, rows, rows - 1 - row if below else row) for spot in spots)
                cells.append((sum(bin(mask).count("1") for mask in masks), masks, shape[0]))
            _, masks, ink = max(cells)
            best = min(glyphs, key=lambda known: sum(bin(a ^ b).count("1") for a, b in zip(known, masks)))
            char, swap = glyphs[tuple(map(_flip, best)) if below else best]
            line += char if char == " " or not color else f"[{'reverse ' if swap else ''}{ink}]{char}[/]"
        lines.append(line)
    return "\n".join(lines)
