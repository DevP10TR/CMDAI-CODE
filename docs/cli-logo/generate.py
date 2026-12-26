"""Draws the CMDAI CODE mark (two nested C's) as terminal text.

    python docs/cli-logo/generate.py                 show every example
    python docs/cli-logo/generate.py --style half --rows 10
    python docs/cli-logo/generate.py --style braille --rows 8 --color 16
    python docs/cli-logo/generate.py --animate       the "agent is working" idea
    python docs/cli-logo/generate.py --save          write examples/*.ans and *.txt

Only a proposal: nothing in src/cmdai uses this file. Standard library only.
The shape is the one in assets/logo.svg, so both stay the same mark.
"""

import argparse
import math
import sys
import time
from pathlib import Path

OUTER = [(20.6, 7), (12, 2), (3.4, 7), (3.4, 17), (12, 22), (20.6, 17)]
INNER = [(16, 10), (12, 7.7), (8.2, 9.9), (8.2, 14.1), (12, 16.3), (16, 14)]
# On a coarse grid the ends of the blue C would touch; shorter ones keep it open.
INNER_SMALL = [(13.4, 7.7), (12, 7.2), (7.9, 9.7), (7.9, 14.3), (12, 16.8), (13.4, 16.3)]
WHITE, BLUE = (244, 244, 245), (59, 130, 246)
# Pixels per character cell (across, down).
CELLS = {"half": (1, 2), "quadrant": (2, 2), "braille": (2, 4), "ascii": (1, 1)}
QUADRANTS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"
RESET = "\x1b[0m"

# Too small for a generator: every cell is placed by hand.
MINI = [
    (["▟▀▀▘", "▌▐▀ ", "▙▄▄▖"], ["1111", "1220", "1111"]),
    (["╭──╴", "│╭─╴", "│╰─╴", "╰──╴"], ["1111", "1222", "1222", "1111"]),
]


def distance(px, py, path):
    best = math.inf
    for (ax, ay), (bx, by) in zip(path, path[1:]):
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        best = min(best, math.hypot(px - ax - t * dx, py - ay - t * dy))
    return best


def cut(path, part):
    """The first `part` (0..1) of a path, for the drawing animation."""
    if part >= 1:
        return path
    left = part * sum(math.dist(a, b) for a, b in zip(path, path[1:]))
    out = [path[0]]
    for a, b in zip(path, path[1:]):
        size = math.dist(a, b)
        if left <= size:
            k = left / size
            return out + [(a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k)]
        out.append(b)
        left -= size
    return out


def pixels(rows, style, outer=1.0, inner=1.0):
    """0 = empty, 1 = outer C, 2 = inner C. A cell is twice as tall as it is wide."""
    across, down = CELLS[style]
    height, cols = rows * down, round(rows * 2 * 0.92)
    width = cols * across
    unit_y, unit_x = 23.2 / height, 23.2 / (rows * 2 * across)
    left = 12 - width * unit_x / 2
    # A stroke thinner than a pixel would break up.
    stroke = max(1.3, 0.62 * max(unit_x, unit_y))
    paths = [(cut(OUTER, outer), 1, outer), (cut(INNER if height > 16 else INNER_SMALL, inner), 2, inner)]
    grid = []
    for y in range(height):
        row = []
        for x in range(width):
            px, py = left + (x + 0.5) * unit_x, 0.4 + (y + 0.5) * unit_y
            hits = [(distance(px, py, path), ink) for path, ink, part in paths if part > 0]
            near = min(hits, default=(math.inf, 0))
            row.append(near[1] if near[0] <= stroke else 0)
        grid.append(row)
    return grid


def paint(ink, color, back=False):
    if color == "none" or not ink:
        return ""
    if color == "16":
        return {1: "\x1b[107m" if back else "\x1b[97m", 2: "\x1b[104m" if back else "\x1b[94m"}[ink]
    r, g, b = WHITE if ink == 1 else BLUE
    if color == "256":
        return f"\x1b[{48 if back else 38};5;{255 if ink == 1 else 69}m"
    return f"\x1b[{48 if back else 38};2;{r};{g};{b}m"


def draw(rows=10, style="half", color="true", outer=1.0, inner=1.0):
    across, down = CELLS[style]
    grid = pixels(rows, style, outer, inner)
    lines = []
    for top in range(0, len(grid), down):
        line = ""
        for x in range(0, len(grid[0]), across):
            cell = [grid[top + dy][x + dx] for dy in range(down) for dx in range(across)]
            inks = [i for i in cell if i]
            if not inks:
                line += " "
                continue
            if style == "half":
                up, low = cell
                if up and low and up != low and color != "none":
                    line += paint(up, color) + paint(low, color, back=True) + "▀" + RESET
                    continue
                char = "█" if up and low else "▀" if up else "▄"
            elif style == "quadrant":
                char = QUADRANTS[sum(1 << i for i, v in enumerate(cell) if v)]
            elif style == "braille":
                bits = (0x01, 0x08, 0x02, 0x10, 0x04, 0x20, 0x40, 0x80)
                char = chr(0x2800 + sum(b for b, v in zip(bits, cell) if v))
            else:
                char = "#" if inks[0] == 1 else "o"
            ink = max(set(inks), key=inks.count)
            on = paint(ink, color)
            line += f"{on}{char}{RESET}" if on else char
        lines.append(line)
    return lines


def mini(which=0, color="true"):
    chars, inks = MINI[which]
    return ["".join(f"{paint(int(i), color)}{c}{RESET}" if color != "none" and i != "0" else c
                    for c, i in zip(row, ink)) for row, ink in zip(chars, inks)]


def beside(mark, text):
    """The mark with lines of text next to it, centred."""
    top = max(0, (len(mark) - len(text)) // 2)
    return [m + "   " + (text[i - top] if 0 <= i - top < len(text) else "") for i, m in enumerate(mark)]


def examples(color="true"):
    bold, grey = ("\x1b[1m", "\x1b[90m") if color != "none" else ("", "")
    end = RESET if color != "none" else ""
    name = f"{bold}CMDAI CODE{end}"
    info = [name, f"{grey}Deepseek v4.1 Flash · plan{end}", f"{grey}E:/CMDAI CODE{end}"]
    return {
        "1-large-half": ("Start screen, wide terminal", draw(12, "half", color)),
        "2-large-quadrant": ("Start screen, finer edges", draw(10, "quadrant", color)),
        "3-braille": ("Thin line look", draw(8, "braille", color)),
        "4-with-text": ("Start screen with project info", beside(draw(7, "braille", color), info)),
        "5-mini-blocks": ("3 lines, for a narrow window", beside(mini(0, color), info)),
        "6-mini-lines": ("4 lines, safest characters", beside(mini(1, color), info)),
        "7-ascii": ("Old consoles and log files", draw(11, "ascii", color)),
    }


def frames(rows=6, style="quadrant", color="true", count=18):
    """The outer C draws itself, then the blue one."""
    for i in range(count + 1):
        t = i / count
        yield draw(rows, style, color, outer=min(1, t / 0.6), inner=max(0, (t - 0.55) / 0.45))


def animate(color, loops=3):
    print("\x1b[?25l", end="")
    try:
        for n in range(loops):
            for i, frame in enumerate(frames(color=color)):
                if n or i:
                    print(f"\x1b[{len(frame)}A", end="")
                print("\n".join(line + "\x1b[K" for line in frame), flush=True)
                time.sleep(0.06)
            time.sleep(0.8)
    finally:
        print("\x1b[?25h", end="")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--style", choices=list(CELLS))
    ap.add_argument("--rows", type=int, default=10)
    ap.add_argument("--color", choices=("true", "256", "16", "none"), default="true")
    ap.add_argument("--animate", action="store_true")
    ap.add_argument("--save", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.rows < 5:
        ap.error("--rows must be 5 or more; smaller marks are drawn by hand")
    if args.animate:
        return animate(args.color)
    if args.save:
        folder = Path(__file__).with_name("examples")
        folder.mkdir(exist_ok=True)
        for ending, color in ((".ans", "true"), (".txt", "none")):
            for name, (_, lines) in examples(color).items():
                (folder / (name + ending)).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        return print(f"Saved to {folder}")
    if args.style:
        return print("\n".join(draw(args.rows, args.style, args.color)))
    for name, (about, lines) in examples(args.color).items():
        print(f"\n{name}  ({about})\n\n" + "\n".join("  " + line for line in lines))


if __name__ == "__main__":
    main()
