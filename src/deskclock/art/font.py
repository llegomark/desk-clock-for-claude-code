"""A small original 5x7 pixel font, drawn at whole-number scales so every glyph stays crisp on the clock."""

from __future__ import annotations

from PIL import ImageDraw

Colour = tuple[int, int, int]

_GLYPHS = {
    "A": ".###. #...# #...# ##### #...# #...# #...#",
    "B": "####. #...# #...# ####. #...# #...# ####.",
    "C": ".###. #...# #.... #.... #.... #...# .###.",
    "D": "####. #...# #...# #...# #...# #...# ####.",
    "E": "##### #.... #.... ####. #.... #.... #####",
    "F": "##### #.... #.... ####. #.... #.... #....",
    "G": ".###. #...# #.... #.### #...# #...# .####",
    "H": "#...# #...# #...# ##### #...# #...# #...#",
    "I": ".###. ..#.. ..#.. ..#.. ..#.. ..#.. .###.",
    "J": "..### ...#. ...#. ...#. ...#. #..#. .##..",
    "K": "#...# #..#. #.#.. ##... #.#.. #..#. #...#",
    "L": "#.... #.... #.... #.... #.... #.... #####",
    "M": "#...# ##.## #.#.# #.#.# #...# #...# #...#",
    "N": "#...# #...# ##..# #.#.# #..## #...# #...#",
    "O": ".###. #...# #...# #...# #...# #...# .###.",
    "P": "####. #...# #...# ####. #.... #.... #....",
    "Q": ".###. #...# #...# #...# #.#.# #..#. .##.#",
    "R": "####. #...# #...# ####. #.#.. #..#. #...#",
    "S": ".#### #.... #.... .###. ....# ....# ####.",
    "T": "##### ..#.. ..#.. ..#.. ..#.. ..#.. ..#..",
    "U": "#...# #...# #...# #...# #...# #...# .###.",
    "V": "#...# #...# #...# #...# #...# .#.#. ..#..",
    "W": "#...# #...# #...# #.#.# #.#.# #.#.# .#.#.",
    "X": "#...# #...# .#.#. ..#.. .#.#. #...# #...#",
    "Y": "#...# #...# .#.#. ..#.. ..#.. ..#.. ..#..",
    "Z": "##### ....# ...#. ..#.. .#... #.... #####",
    "0": ".###. #...# #..## #.#.# ##..# #...# .###.",
    "1": "..#.. .##.. ..#.. ..#.. ..#.. ..#.. .###.",
    "2": ".###. #...# ....# ...#. ..#.. .#... #####",
    "3": "####. ....# ....# .###. ....# ....# ####.",
    "4": "...#. ..##. .#.#. #..#. ##### ...#. ...#.",
    "5": "##### #.... ####. ....# ....# #...# .###.",
    "6": "..##. .#... #.... ####. #...# #...# .###.",
    "7": "##### ....# ...#. ..#.. .#... .#... .#...",
    "8": ".###. #...# #...# .###. #...# #...# .###.",
    "9": ".###. #...# #...# .#### ....# ...#. .##..",
    "%": "##... ##..# ...#. ..#.. .#... #..## ...##",
    "-": "..... ..... ..... ##### ..... ..... .....",
    ".": "..... ..... ..... ..... ..... .##.. .##..",
    "_": "..... ..... ..... ..... ..... ..... #####",
    ":": "..... .##.. .##.. ..... .##.. .##.. .....",
    "!": "..#.. ..#.. ..#.. ..#.. ..#.. ..... ..#..",
    "?": ".###. #...# ....# ...#. ..#.. ..... ..#..",
    "+": "..... ..#.. ..#.. ##### ..#.. ..#.. .....",
    "/": "....# ....# ...#. ..#.. .#... #.... #....",
    " ": "..... ..... ..... ..... ..... ..... .....",
}
GLYPHS: dict[str, tuple[str, ...]] = {ch: tuple(rows.split()) for ch, rows in _GLYPHS.items()}
WIDTH, HEIGHT = 5, 7


def text_width(text: str, scale: int, spacing: int = 1) -> int:
    """Width in pixels of `text` drawn at `scale`, with `spacing` font pixels between glyphs."""
    if not text:
        return 0
    return len(text) * (WIDTH + spacing) * scale - spacing * scale


def fit_scale(text: str, max_width: int, scales: tuple[int, ...] = (4, 3, 2, 1)) -> int:
    """The largest of `scales` at which `text` fits in `max_width`."""
    for scale in scales:
        if text_width(text, scale) <= max_width:
            return scale
    return scales[-1]


def draw_text(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    scale: int,
    fill: Colour,
    outline: Colour | None = None,
    spacing: int = 1,
) -> int:
    """Draw `text` (upper-cased; unknown characters become spaces) with its top-left at (x, y). An outline, when
    given, is a one-pixel border around every stroke. Returns the width drawn."""
    text = text.upper()
    cells = []
    for i, ch in enumerate(text):
        glyph = GLYPHS.get(ch, GLYPHS[" "])
        gx = x + i * (WIDTH + spacing) * scale
        for row, line in enumerate(glyph):
            for col, bit in enumerate(line):
                if bit == "#":
                    cells.append((gx + col * scale, y + row * scale))
    if outline is not None:
        for cx, cy in cells:
            draw.rectangle((cx - 1, cy - 1, cx + scale, cy + scale), fill=outline)
    for cx, cy in cells:
        draw.rectangle((cx, cy, cx + scale - 1, cy + scale - 1), fill=fill)
    return text_width(text, scale, spacing)
