"""Clawd, drawn from scratch for this project: an orange block with two dark eyes, stubby arms and four short legs,
posed for whatever Claude Code is doing, with a prop for each activity.

Everything is built from small parts (body, eyes, arms, legs) and text-grid props, so every pose is readable in a
diff. The sprite is drawn on a coarse grid (one sprite pixel is 5 x 5 on the clock), lit with a rim along its top and
a shade along its bottom and right, outlined two clock pixels thick, and dropped onto the scene with a soft shadow.
Every motion repeats a whole number of times per LOOP frames, so pictures loop without a jump.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from PIL import Image, ImageDraw, ImageFilter

from .. import model
from .font import draw_text

Colour = tuple[int, int, int]
Pixels = dict[tuple[int, int], Colour]

LOOP = 120  # frames in one loop of the scene
GRAIN = 5  # clock pixels per sprite pixel
CANVAS_W, CANVAS_H = 34, 20  # sprite canvas, in sprite pixels
BOX_X, BOX_Y = 2, 9  # where Clawd's own 20 x 11 box sits on that canvas (feet on the canvas's last row)

BODY: Colour = (217, 119, 87)
EYE: Colour = (26, 14, 24)
OUTLINE: Colour = (34, 16, 30)
SHADOW = 0.55

PALETTE: dict[str, Colour] = {
    "k": (34, 16, 30),  # ink
    "w": (244, 236, 220),  # paper
    "l": (150, 140, 160),  # pencil line
    "r": (206, 58, 62),  # red
    "R": (255, 112, 100),  # bright red
    "y": (255, 208, 92),  # yellow
    "o": (240, 148, 58),  # orange
    "b": (112, 72, 46),  # wood
    "B": (198, 144, 92),  # cardboard
    "t": (150, 104, 66),  # tape
    "g": (98, 106, 126),  # metal
    "G": (164, 174, 192),  # light metal
    "s": (16, 22, 30),  # screen
    "n": (96, 222, 126),  # green
    "c": (110, 206, 236),  # glass
    "a": (255, 182, 64),  # amber
    "u": (60, 112, 210),  # ocean
}


def wave(f: int, cycles: int = 1, phase: float = 0.0) -> float:
    return math.sin(2 * math.pi * cycles * (f % LOOP) / LOOP + phase)


def grid(rows: tuple[str, ...]) -> Pixels:
    return {(x, y): PALETTE[ch] for y, row in enumerate(rows) for x, ch in enumerate(row) if ch != "."}


BOOK = grid(("wwwwbwwww", "wllwbwllw", "wwwlbwlww", "rrrrrrrrr"))
LAPTOP = grid((".gggggggg.", ".gggGgggg.", ".gggggggg.", ".gggggggg.", "GGGGGGGGGG"))
TERMINAL = grid(
    (
        "kkkkkkkkkk",
        "kssssssssk",
        "kssssssssk",
        "kssssssssk",
        "kssssssssk",
        "kssssssssk",
        "kkkkkkkkkk",
        "....gg....",
        "...gggg...",
    )
)
CLIPBOARD = grid(("..ggg..", "bbbbbbb", "bwwwwwb", "bwwlllb", "bwwwwwb", "bwwlllb", "bwwwwwb", "bwwlllb", "bbbbbbb"))
BOX = grid(("BBBttBBB", "tttttttt", "BBBBBBBB", "BBBBBBBB", "BBBBBBBB", "tBBBBBBt"))
STAMP = grid((".b.", ".b.", "rrr"))
SIGN_BANG = grid(
    ("rrrrrrr", "rrrwrrr", "rrrwrrr", "rrrwrrr", "rrrrrrr", "rrrwrrr", "rrrrrrr", "...b...", "...b...", "...b...")
)
SIGN_BANG_LIT = {p: (PALETTE["R"] if c == PALETTE["r"] else c) for p, c in SIGN_BANG.items()}
SIGN_ASK = grid(
    ("aaaaaaa", "aakkkaa", "aaaakaa", "aaakkaa", "aaakaaa", "aaaaaaa", "aaakaaa", "...b...", "...b...", "...b...")
)
MAGNIFIER = grid(("..ggg.", ".gcccg", ".gcwcg", ".gcccg", "..ggg.", ".b....", "b....."))
BROOM_A = grid(("b....", ".b...", "..b..", "...b.", "..yyy", ".yyyy"))
BROOM_B = grid(("..b..", "..b..", "..b..", "..b..", ".yyy.", "yyyyy"))
ROCKET_BOX = grid(("BBttBB", "tttttt", "BBBBBB", "BBBBBB", "tBBBBt"))


FOOT_Y = 160  # clock row Clawd stands on (the promenade)


@dataclass(frozen=True)
class Pose:
    """Clawd's own body: where it stands (in clock pixels), and how it holds itself."""

    x: int = 40  # left of Clawd's 20-wide box, in clock pixels
    ground: int = field(default=FOOT_Y, kw_only=True)  # clock row its feet stand on; by name only, never by place
    lift: int = 0  # clock pixels above the ground (a jump)
    eyes: str = "open"  # open, closed, blink
    look: int = 0  # -1 left, 0 ahead, 1 right
    look_up: bool = False
    left: str = "down"  # down, up, wave, forward, type, typed
    right: str = "down"
    legs: str = "stand"  # stand, walk_a, walk_b, tuck, sit
    flip: bool = False
    props: tuple[tuple[Pixels, int, int], ...] = ()  # (pixels, x, y) on the sprite canvas
    effects: tuple[Callable[[ImageDraw.ImageDraw, Anchor], None], ...] = field(default=())


@dataclass(frozen=True)
class Anchor:
    """Where things landed on the clock, so effects can be drawn around Clawd."""

    head_x: int  # centre of Clawd's head, clock pixels
    head_y: int  # top of the body
    right_x: int  # just right of the body
    foot_y: int  # the ground under Clawd


def _arm(px: Pixels, side: str, how: str, f: int) -> None:
    """One arm on Clawd's 20 x 11 box, drawn for the left side and mirrored for the right."""
    cells: list[tuple[int, int]]
    if how == "up":
        cells = [(2, y) for y in range(1, 6)] + [(3, y) for y in range(1, 6)]
    elif how == "wave":
        if (f // 10) % 2:
            cells = [(1, 1), (2, 1), (1, 2), (2, 2), (2, 3), (3, 3), (2, 4), (3, 4), (3, 5)]
        else:
            cells = [(2, y) for y in range(1, 6)] + [(3, y) for y in range(1, 6)]
    elif how == "forward":
        cells = [(1, 5), (2, 5), (3, 5), (1, 6), (2, 6), (3, 6)]
    elif how == "type":
        cells = [(2, 6), (3, 6), (2, 7), (3, 7)]
    elif how == "typed":
        cells = [(2, 7), (3, 7), (2, 8), (3, 8)]
    else:  # down
        cells = [(2, 5), (3, 5), (2, 6), (3, 6)]
    for x, y in cells:
        px[(x if side == "left" else 19 - x, y)] = BODY


def clawd_pixels(pose: Pose, f: int) -> Pixels:
    """Clawd's own pixels on its 20 x 11 box (feet on row 10)."""
    px: Pixels = {}
    sit = pose.legs == "sit"
    top, bottom = (4, 10) if sit else (2, 8)
    for y in range(top, bottom + 1):
        for x in range(4, 16):
            px[(x, y)] = BODY
    if pose.legs == "stand":
        legs = [(x, y) for x in (5, 7, 12, 14) for y in (9, 10)]
    elif pose.legs in ("walk_a", "walk_b"):
        down, up = ((5, 12), (7, 14)) if pose.legs == "walk_a" else ((7, 14), (5, 12))
        legs = [(x, y) for x in down for y in (9, 10)] + [(x, 9) for x in up]
    elif pose.legs == "tuck":
        legs = [(x, 9) for x in (5, 7, 12, 14)]
    else:
        legs = []
    for p in legs:
        px[p] = BODY
    shift = 2 if sit else 0
    _arm(px, "left", pose.left, f)
    _arm(px, "right", pose.right, f + 4)
    if sit:  # the arms come down with the body
        px = {((x, y + shift) if x < 4 or x > 15 else (x, y)): c for (x, y), c in px.items()}
    eye_top = (3 if pose.look_up else 4) + shift
    blink = pose.eyes == "blink" or (pose.eyes == "open" and f % 40 in (17, 18))
    for ex in (6 + pose.look, 13 + pose.look):
        if pose.eyes == "closed" or blink:
            px[(ex, eye_top + 1)] = EYE
        else:
            px[(ex, eye_top)] = EYE
            px[(ex, eye_top + 1)] = EYE
    if pose.flip:
        px = {(19 - x, y): c for (x, y), c in px.items()}
    return px


def _lit(colour: Colour, k: float) -> Colour:
    return (
        min(255, round(colour[0] * k + (255 - colour[0]) * (k - 1) * 0.5)),
        min(255, round(colour[1] * k + (255 - colour[1]) * (k - 1) * 0.5)),
        min(255, round(colour[2] * k + (255 - colour[2]) * (k - 1) * 0.5)),
    )


def _shade(colour: Colour, k: float) -> Colour:
    return (round(colour[0] * k), round(colour[1] * k), round(colour[2] * k))


def sprite(pose: Pose, f: int, grain: int = GRAIN) -> Image.Image:
    """The whole actor (Clawd and its props) as an RGBA image at clock size, `grain` clock pixels per sprite pixel,
    lit, shaded and outlined."""
    canvas: Pixels = {}
    for (x, y), c in clawd_pixels(pose, f).items():
        canvas[(x + BOX_X, y + BOX_Y)] = c
    for pixels, ox, oy in pose.props:
        for (x, y), c in pixels.items():
            canvas[(x + ox, y + oy)] = c
    image = Image.new("RGBA", (CANVAS_W, CANVAS_H))
    for (x, y), c in canvas.items():
        if 0 <= x < CANVAS_W and 0 <= y < CANVAS_H:
            if c == BODY:  # rim light where the sky is above, shade where the body ends below or to the right
                if (x, y - 1) not in canvas:
                    c = _lit(BODY, 1.18)
                elif (x, y + 1) not in canvas or (x + 1, y) not in canvas:
                    c = _shade(BODY, 0.76)
            image.putpixel((x, y), (*c, 255))
    big = image.resize((CANVAS_W * grain, CANVAS_H * grain), Image.Resampling.NEAREST)
    ring = big.getchannel("A").filter(ImageFilter.MaxFilter(5))  # two clock pixels all round
    outlined = Image.new("RGBA", big.size, (*OUTLINE, 0))
    outlined.putalpha(ring)
    outlined.alpha_composite(big)
    return outlined


def place(frame: Image.Image, pose: Pose, f: int, grain: int = GRAIN) -> Anchor:
    """Draw the actor on the frame: a soft shadow on the ground, then Clawd and its props, then its effects."""
    left = pose.x - BOX_X * grain
    top = pose.ground - CANVAS_H * grain - pose.lift
    centre = pose.x + 10 * grain
    half_w = max(2 * grain, round(26 * grain / GRAIN) - pose.lift // 2)
    px = frame.load()
    assert px is not None
    for dx in range(-half_w, half_w + 1):
        for dy in range(4):
            x, y = centre + dx, pose.ground + dy - 2
            edge = abs(dx) > half_w - 6 or dy in (0, 3)
            if 0 <= x < frame.width and 0 <= y < frame.height:
                k = (1 + SHADOW) / 2 if edge else SHADOW
                old = px[x, y]
                assert isinstance(old, tuple)
                px[x, y] = (round(old[0] * k), round(old[1] * k), round(old[2] * k))
    image = sprite(pose, f, grain)
    frame.paste(image, (left, top), image)
    sitting = 2 * grain if pose.legs == "sit" else 0
    anchor = Anchor(centre, pose.ground - pose.lift - 9 * grain + sitting, pose.x + 16 * grain, pose.ground)
    draw = ImageDraw.Draw(frame)
    for effect in pose.effects:
        effect(draw, anchor)
    return anchor


# ---- effects drawn around Clawd, in clock pixels ----------------------------------------------------------------


def _blob(draw: ImageDraw.ImageDraw, x: int, y: int, r: int, fill: Colour) -> None:
    draw.ellipse((x - r - 2, y - r - 2, x + r + 2, y + r + 2), fill=OUTLINE)
    draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def thought(f: int) -> Callable[[ImageDraw.ImageDraw, Anchor], None]:
    def draw_it(draw: ImageDraw.ImageDraw, a: Anchor) -> None:
        t = f % 40
        for i, (dx, dy, r) in enumerate(((22, -8, 2), (32, -18, 4), (46, -30, 7))):
            if t >= i * 9:
                _blob(draw, a.head_x + dx, a.head_y + dy, r, (232, 232, 246))
        if t >= 27:
            for k in range(3):
                draw.rectangle((a.head_x + 40 + k * 5, a.head_y - 31, a.head_x + 41 + k * 5, a.head_y - 30), fill=EYE)

    return draw_it


def sleepy(f: int) -> Callable[[ImageDraw.ImageDraw, Anchor], None]:
    def draw_it(draw: ImageDraw.ImageDraw, a: Anchor) -> None:
        for k in range(3):
            t = (f + k * 20) % 60 / 60
            x = a.head_x + 20 + round(t * 18) + k * 2
            y = a.head_y - 6 - round(t * 34)
            draw_text(draw, x, y, "z", 1 + (k == 2), (220, 226, 255), outline=OUTLINE)

    return draw_it


def dizzy(f: int) -> Callable[[ImageDraw.ImageDraw, Anchor], None]:
    def draw_it(draw: ImageDraw.ImageDraw, a: Anchor) -> None:
        for k in range(3):
            t = 2 * math.pi * ((f % 40) / 40 + k / 3)
            x, y = a.head_x + round(22 * math.cos(t)), a.head_y - 10 + round(5 * math.sin(t))
            draw.rectangle((x - 2, y - 2, x + 2, y + 2), fill=OUTLINE)
            draw.rectangle((x - 1, y - 1, x + 1, y + 1), fill=PALETTE["y"])

    return draw_it


def glyphs(f: int, colours: tuple[Colour, ...], symbols: str) -> Callable[[ImageDraw.ImageDraw, Anchor], None]:
    """Little symbols floating up from the work (code while typing)."""

    def draw_it(draw: ImageDraw.ImageDraw, a: Anchor) -> None:
        for k in range(4):
            t = (f + k * 15) % 60 / 60
            x = a.head_x - 18 + k * 12 + round(wave(f, 2, k) * 2)
            y = a.foot_y - 34 - round(t * 46)
            if t < 0.85:
                draw_text(draw, x, y, symbols[k % len(symbols)], 1, colours[k % len(colours)], outline=OUTLINE)

    return draw_it


def rocket(f: int) -> Callable[[ImageDraw.ImageDraw, Anchor], None]:
    """A sealed box flying up and away, a new one every loop."""

    def draw_it(draw: ImageDraw.ImageDraw, a: Anchor) -> None:
        t = (f % LOOP) / LOOP
        x = a.right_x + 34
        y = a.foot_y - 20 - round((t**1.6) * 190)
        for px, py in ROCKET_BOX:
            draw.rectangle((x + px * 4 - 1, y + py * 4 - 1, x + px * 4 + 4, y + py * 4 + 4), fill=OUTLINE)
        for (px, py), c in ROCKET_BOX.items():
            draw.rectangle((x + px * 4, y + py * 4, x + px * 4 + 3, y + py * 4 + 3), fill=c)
        flame = PALETTE["y"] if (f // 3) % 2 else PALETTE["o"]
        draw.rectangle((x + 6, y + 20, x + 17, y + 23), fill=flame)
        draw.rectangle((x + 9, y + 24, x + 14, y + 29 + (f % 2) * 3), fill=PALETTE["o"])
        if t < 0.12:  # a puff of smoke on lift-off
            for k in range(3):
                draw.ellipse((x - 6 + k * 10, a.foot_y - 6, x + 2 + k * 10, a.foot_y + 2), fill=(170, 160, 190))

    return draw_it


def helpers(f: int) -> Callable[[ImageDraw.ImageDraw, Anchor], None]:
    """Two little helper Clawds trotting back and forth: work handed off."""

    def draw_it(draw: ImageDraw.ImageDraw, a: Anchor) -> None:
        for k in range(2):
            t = ((f + k * 60) % LOOP) / LOOP
            span = 70
            pos = t * 2 * span if t < 0.5 else (1 - t) * 2 * span
            x = a.right_x + 18 + round(pos)
            y = a.foot_y - 14 - (2 if (f // 4 + k) % 2 else 0)
            draw.rectangle((x - 2, y - 2, x + 17, y + 11), fill=OUTLINE)
            draw.rectangle((x, y, x + 15, y + 7), fill=BODY)
            look = 2 if t < 0.5 else 0
            draw.rectangle((x + 3 + look, y + 2, x + 4 + look, y + 4), fill=EYE)
            draw.rectangle((x + 10 + look, y + 2, x + 11 + look, y + 4), fill=EYE)
            step = (f // 4 + k) % 2
            for lx in (1, 5, 9, 13):
                draw.rectangle((x + lx, y + 8, x + lx + 1, y + 9 + ((lx // 4 + step) % 2)), fill=BODY)

    return draw_it


def dust(f: int) -> Callable[[ImageDraw.ImageDraw, Anchor], None]:
    def draw_it(draw: ImageDraw.ImageDraw, a: Anchor) -> None:
        for k in range(5):
            t = (f + k * 7) % 24 / 24
            x = a.right_x + 26 + k * 6 + round(t * 10)
            y = a.foot_y - 4 - round(t * 12) - k % 2 * 3
            draw.rectangle((x, y, x + 1, y + 1), fill=(200, 186, 170))

    return draw_it


# ---- poses for each activity ------------------------------------------------------------------------------------


def _screen_lines(f: int, colours: tuple[Colour, ...]) -> Pixels:
    """Text scrolling on the terminal's screen (inside its frame), one line every 8 frames, cursor blinking."""
    lengths = (6, 4, 7, 3, 5, 8, 2, 6, 5, 7, 4, 6, 3, 7, 5)  # 15 lines: 120 / 8, so the scroll loops
    px: Pixels = {}
    start = (f // 8) % len(lengths)
    for row in range(5):
        n = lengths[(start + row) % len(lengths)]
        colour = colours[(start + row) % len(colours)]
        if row == 4:
            n = min(n, 5)
        for x in range(n):
            px[(1 + x, 1 + row)] = colour
    if (f // 6) % 2:
        px[(8, 5)] = PALETTE["w"]
    return px


def _ticks(f: int, colour: Colour) -> Pixels:
    px: Pixels = {}
    for i, row in enumerate((3, 5, 7)):
        if f % LOOP >= 18 + i * 28:
            px[(1, row)] = colour
            px[(2, row)] = colour
    return px


def _globe(f: int) -> Pixels:
    px: Pixels = {}
    land = ("..##....###..#.", ".###...####.##.", "..#....###...#.", "......##.....##", "...##..#......#")
    for y in range(7):
        for x in range(7):
            if (x - 3) ** 2 + (y - 3) ** 2 <= 10:
                row = land[min(4, max(0, y - 1))]
                px[(x, y)] = PALETTE["n"] if row[(x + f // 8) % len(row)] == "#" else PALETTE["u"]
    for x, y in ((3, 7), (2, 8), (3, 8), (4, 8)):
        px[(x, y)] = PALETTE["g"]
    return px


def pose_for(activity: str, f: int) -> Pose:
    """How Clawd shows each activity in frame `f`."""
    base_x = 40
    right_of = BOX_X + 18  # sprite-canvas column just right of Clawd's right arm
    breathe = 1 if (f // 20) % 2 else 0
    if activity == model.READING:
        look = round(wave(f, 3))
        return Pose(base_x, eyes="open", look=look, props=((BOOK, BOX_X + 6, BOX_Y + 6),))
    if activity in (model.WRITING, model.EDITING, model.WORKING):
        typing = (f // 3) % 2
        colours: tuple[Colour, ...] = (
            ((96, 222, 126), (255, 208, 92)) if activity == model.WRITING else ((110, 206, 236), (255, 160, 200))
        )
        symbols = "{}+;" if activity == model.WRITING else "/-+:"
        return Pose(
            base_x,
            look=0,
            left="type" if typing else "typed",
            right="typed" if typing else "type",
            props=((LAPTOP, BOX_X + 5, BOX_Y + 6),),
            effects=(glyphs(f, colours, symbols),),
        )
    if activity in (model.RUNNING, model.BUILDING, model.INSTALLING, model.REVIEWING):
        colours = {
            # three colours each: the 15-line scroll then repeats exactly once per loop
            model.RUNNING: (PALETTE["n"], (60, 150, 90), PALETTE["n"]),
            model.BUILDING: (PALETTE["a"], (180, 120, 50), PALETTE["a"]),
            model.INSTALLING: ((120, 170, 255), (70, 100, 170), (120, 170, 255)),
            model.REVIEWING: ((255, 110, 110), (110, 230, 130), (150, 150, 170)),
        }[activity]
        typing = (f // 3) % 2
        screen = _screen_lines(f, colours)
        return Pose(
            base_x,
            look=1,
            right="type" if typing else "typed",
            props=((TERMINAL, right_of + 1, BOX_Y + 2), (screen, right_of + 1, BOX_Y + 2)),
        )
    if activity in (model.TESTING, model.CHECKING, model.PLANNING):
        colour = PALETTE["n"] if activity == model.TESTING else PALETTE["c"]
        ticks = _ticks(f, colour) if activity != model.PLANNING else {}
        return Pose(
            base_x,
            look=1,
            right="forward",
            props=((CLIPBOARD, right_of, BOX_Y - 1), (ticks, right_of, BOX_Y - 1)),
        )
    if activity == model.COMMITTING:
        t = f % 40
        down = 26 <= t < 34
        stamp_y = BOX_Y + 2 if down else BOX_Y - 2 + (0 if t < 20 else (t - 20) // 2)
        props: list[tuple[Pixels, int, int]] = [
            (BOX, right_of, BOX_Y + 5),
            (STAMP, right_of + 2, min(stamp_y, BOX_Y + 2)),
        ]
        if t >= 26:
            props.append(
                (
                    {(0, 0): PALETTE["r"], (1, 0): PALETTE["r"], (0, 1): PALETTE["r"], (1, 1): PALETTE["r"]},
                    right_of + 3,
                    BOX_Y + 8,
                )
            )
        return Pose(base_x, look=1, right="forward" if down else "up", props=tuple(props))
    if activity == model.PUSHING:
        return Pose(base_x, look=1, look_up=True, left="wave", right="wave", effects=(rocket(f),))
    if activity == model.SEARCHING:
        sweep = round(wave(f, 2) * 3)
        return Pose(
            base_x,
            look=1 if sweep >= 0 else 0,
            right="forward",
            props=((MAGNIFIER, right_of - 1 + sweep, BOX_Y + 1),),
        )
    if activity == model.BROWSING:
        return Pose(base_x, look=1, right="forward", props=((_globe(f), right_of + 1, BOX_Y + 2),))
    if activity == model.DELEGATING:
        return Pose(base_x, look=1, right="forward", effects=(helpers(f),))
    if activity == model.TIDYING:
        broom = BROOM_A if (f // 10) % 2 else BROOM_B
        return Pose(base_x, look=1, right="forward", props=((broom, right_of, BOX_Y + 5),), effects=(dust(f),))
    if activity == model.THINKING:
        return Pose(base_x, look=1, look_up=True, lift=breathe * 2, effects=(thought(f),))
    if activity == model.NEEDS_YOU:
        hop = abs(math.sin(math.pi * (f % 30) / 30))
        sign = SIGN_BANG_LIT if (f // 10) % 2 else SIGN_BANG
        return Pose(
            base_x,
            lift=round(hop * 14),
            look=0,
            right="up",
            legs="tuck" if hop > 0.3 else "stand",
            props=((sign, BOX_X + 14, BOX_Y - 9),),
        )
    if activity == model.QUESTION:
        tilt = 1 if wave(f, 2) > 0 else 0
        return Pose(
            base_x + tilt * 4, look=tilt, look_up=True, right="up", props=((SIGN_ASK, BOX_X + 14, BOX_Y - 9 + breathe),)
        )
    if activity == model.YOUR_TURN:
        return Pose(base_x, legs="sit", right="wave", look=0)
    if activity in (model.ERROR, model.OOPS):
        return Pose(base_x + (4 if (f // 10) % 2 else 0), eyes="closed", effects=(dizzy(f),))
    if activity == model.LIMIT:
        return Pose(base_x, legs="sit", eyes="closed", effects=(sleepy(f),))
    if activity == model.READY:
        return Pose(base_x, lift=breathe * 2, left="wave" if f % LOOP < 40 else "down")
    # RESTING, and anything unknown: a stroll along the seawall and back
    walk = (f % LOOP) / LOOP
    span = 120
    x = 20 + round((walk * 2 if walk < 0.5 else (1 - walk) * 2) * span)
    step = "walk_a" if (f // 5) % 2 else "walk_b"
    return Pose(x, legs=step, flip=walk >= 0.5, look=-1 if walk >= 0.5 else 1, lift=(f // 5) % 2 * 2)


# ---- the team: several sessions at work -------------------------------------------------------------------------

TEAM_GRAIN = 3  # smaller than the single Clawd, so a team fits on the seawall
TEAM_DRAWN = 5  # Clawds drawn at most; the word gives the real count
TEAM_TASKS = ("type", "read", "think", "type", "read")  # one steady task per slot, not the sessions' real activities
TEAM_PHASE = 23  # frames between one slot's motions and the next, so the team doesn't move in step


def team_poses(n: int, f: int) -> list[Pose]:
    """The team's Clawds (at most TEAM_DRAWN) in frame `f`, in drawing order: up to four in a row along the
    seawall; five as a back row of two a little further off, then a front row of three."""
    spots = _team_spots(max(0, min(n, TEAM_DRAWN)))
    return [_team_pose(TEAM_TASKS[i], x, ground, f + i * TEAM_PHASE) for i, (x, ground) in enumerate(spots)]


def _team_spots(drawn: int) -> list[tuple[int, int]]:
    """(x, ground) of each Clawd, back row first."""
    box = 20 * TEAM_GRAIN
    if drawn <= 4:
        spacing = 75 if drawn <= 3 else 57
        start = (240 - ((drawn - 1) * spacing + box)) // 2
        return [(start + i * spacing, FOOT_Y) for i in range(drawn)]
    return [(52 + i * 75, FOOT_Y - 12) for i in range(2)] + [(15 + i * 75, FOOT_Y) for i in range(3)]


def place_team(frame: Image.Image, n: int, f: int) -> None:
    for i, pose in enumerate(team_poses(n, f)):
        place(frame, pose, f + i * TEAM_PHASE, TEAM_GRAIN)


def _team_pose(task: str, x: int, ground: int, f: int) -> Pose:
    breathe = 1 if (f // 20) % 2 else 0
    if task == "type":
        typing = (f // 3) % 2
        return Pose(
            x,
            ground=ground,
            left="type" if typing else "typed",
            right="typed" if typing else "type",
            props=((LAPTOP, BOX_X + 5, BOX_Y + 6),),
        )
    if task == "read":
        return Pose(x, ground=ground, look=round(wave(f, 3)), props=((BOOK, BOX_X + 6, BOX_Y + 6),))
    return Pose(x, ground=ground, look=1, look_up=True, lift=breathe * 2)
