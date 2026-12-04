"""Manila Bay at sunset: the original animated backdrop the clock draws behind Clawd.

Clawd stands on the seawall promenade. Behind it the sun sets into the bay with a shimmering reflection, waves roll
in, a bangka bobs offshore, the city's windows light up, a palm sways, gulls circle and the first stars twinkle.
Drawn on a half-size stage (each pixel is 2 x 2 on the clock), every motion repeats a whole number of times per loop,
so the loop plays without a jump. Drawing is deterministic: the same frame always gives the same picture, so a picture
that is already on the clock is never sent again.
"""

from __future__ import annotations

import functools
import itertools
import math
import random

from PIL import Image, ImageDraw

Colour = tuple[int, int, int]

LOOP = 120  # scene frames in one loop
SKY = [
    (0, (14, 16, 38)),
    (14, (32, 26, 66)),
    (23, (76, 40, 88)),
    (30, (148, 62, 96)),
    (36, (212, 102, 92)),
    (40, (244, 158, 98)),
]  # (first row on a 42-row sky, colour): night at the top, fire at the horizon
SKY_ROWS = 42
SEA = [(0, (88, 52, 98)), (3, (52, 42, 92)), (8, (32, 36, 80)), (13, (18, 28, 60))]  # rows below the horizon
SUN = ((255, 222, 140), (255, 178, 96), (250, 128, 92))  # top to bottom
GLOW = (236, 132, 100)
CITY, CITY_FAR, WINDOW, WINDOW_OFF = (44, 28, 64), (70, 44, 92), (255, 206, 120), (60, 40, 80)
STAR = ((255, 244, 214), (150, 146, 170))
CLOUD_LIT, CLOUD = (238, 150, 140), (118, 62, 104)
SHINE, SHINE_DIM, CREST = (255, 196, 116), (238, 140, 104), (96, 98, 158)
SILHOUETTE, SAIL = (22, 18, 38), (232, 118, 88)
PALM, FROND, FROND_LIT = (34, 24, 40), (30, 34, 40), (70, 60, 70)
WALL_TOP, WALL_EDGE, WALK, TILE = (150, 118, 136), (98, 74, 104), (34, 28, 46), (50, 42, 64)


def wave(f: int, cycles: int = 1, phase: float = 0.0) -> float:
    """sin of the loop's position: `cycles` whole turns per loop, so frame LOOP looks like frame 0."""
    return math.sin(2 * math.pi * (cycles * (f % LOOP) / LOOP) + phase)


def dither_row(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, a: Colour, b: Colour) -> None:
    for i in range(w):
        draw.point((x + i, y), fill=a if i % 2 else b)


@functools.lru_cache(maxsize=4)
def still(w: int, h: int, horizon: int, ground_y: int) -> Image.Image:
    """What never moves: sky, sun, skyline, sea and promenade."""
    image = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(image)
    bands = [(round(top * horizon / SKY_ROWS), colour) for top, colour in SKY]  # the bands stretched to this sky
    for (top, colour), (next_top, next_colour) in zip(bands, [*bands[1:], (horizon, None)], strict=True):
        draw.rectangle((0, top, w - 1, next_top - 1), fill=colour)
        if next_colour is not None:  # a dithered seam between bands, the pixel-art way to blend
            dither_row(draw, 0, next_top, w, colour, next_colour)
    sx, sy, r = round(w * 0.52), horizon + 2, 11  # the sun, half in the sea
    for yy in range(-r - 2, 1):
        for xx in range(-r - 2, r + 3):
            d = math.hypot(xx, yy)
            y = sy + yy
            if y >= horizon:
                continue
            if d <= r:
                band = SUN[0] if yy < -r * 0.55 else SUN[1] if yy < -r * 0.2 else SUN[2]
                draw.point((sx + xx, y), fill=band)
            elif d <= r + 2 and (xx + yy) % 2 == 0:
                draw.point((sx + xx, y), fill=GLOW)
    rnd = random.Random(  # noqa: S311 (scenery layout, not security)
        7
    )
    x = round(w * 0.68)  # the skyline, right of the sun
    while x < w:
        bw, bh = rnd.choice((4, 5, 6, 7)), rnd.randint(5, 14)
        far = rnd.random() < 0.35
        draw.rectangle((x, horizon - bh, x + bw - 1, horizon - 1), fill=CITY_FAR if far else CITY)
        if bh > 11 and not far and rnd.random() < 0.5:  # a mast on the tall ones
            draw.line((x + bw // 2, horizon - bh - 3, x + bw // 2, horizon - bh - 1), fill=CITY)
        x += bw + (1 if rnd.random() < 0.3 else 0)
    sea: list[tuple[int, Colour | None]] = [*SEA, (ground_y - horizon, None)]
    for (top, maybe), (next_top, next_colour) in itertools.pairwise(sea):
        colour = maybe if maybe is not None else SEA[-1][1]
        draw.rectangle((0, horizon + top, w - 1, horizon + next_top - 1), fill=colour)
        if next_colour is not None:
            dither_row(draw, 0, horizon + next_top, w, colour, next_colour)
    draw.line((0, ground_y, w - 1, ground_y), fill=WALL_TOP)  # the seawall's cap, then the promenade
    draw.line((0, ground_y + 1, w - 1, ground_y + 1), fill=WALL_EDGE)
    draw.rectangle((0, ground_y + 2, w - 1, h - 1), fill=WALK)
    for y in range(ground_y + 3, h, 3):
        for x in range(((y - ground_y) // 3) % 2 * 3, w, 6):
            draw.point((x, y), fill=TILE)
    return image


@functools.lru_cache(maxsize=4)
def windows(w: int, horizon: int) -> list[tuple[int, int, int, float]]:
    """Lit windows of the skyline: (x, y, cycles, phase), each blinking on its own whole-number beat."""
    rnd = random.Random(  # noqa: S311 (scenery layout, not security)
        11
    )
    spots = []
    for _ in range(16):
        x = rnd.randrange(round(w * 0.68) + 1, w - 1)
        y = horizon - rnd.randint(2, 9)
        spots.append((x, y, rnd.choice((1, 2, 3)), rnd.random() * 6.28))
    return spots


@functools.lru_cache(maxsize=4)
def star_field(w: int) -> list[tuple[int, int, int, float]]:
    rnd = random.Random(  # noqa: S311 (scenery layout, not security)
        5
    )
    return [
        (rnd.randrange(2, w - 22), rnd.randrange(1, 16), rnd.choice((1, 2)), rnd.random() * 6.28) for _ in range(12)
    ]


def gull(draw: ImageDraw.ImageDraw, fx: float, fy: float, up: bool) -> None:
    x, y = round(fx), round(fy)
    if up:  # wings raised: a small v
        draw.point((x - 2, y - 1), fill=SILHOUETTE)
        draw.point((x - 1, y), fill=SILHOUETTE)
        draw.point((x, y + 1), fill=SILHOUETTE)
        draw.point((x + 1, y), fill=SILHOUETTE)
        draw.point((x + 2, y - 1), fill=SILHOUETTE)
    else:  # wings down: a flat glide
        draw.line((x - 2, y, x + 2, y), fill=SILHOUETTE)
        draw.point((x, y + 1), fill=SILHOUETTE)


def bangka(draw: ImageDraw.ImageDraw, fx: float, fy: float, tilt: int) -> None:
    """An outrigger boat: a dark hull with upturned ends, bamboo floats either side, a small sail catching the sun."""
    x, y = round(fx), round(fy)
    draw.line((x - 5, y, x + 5, y), fill=SILHOUETTE)
    draw.line((x - 4, y + 1, x + 4, y + 1), fill=SILHOUETTE)
    draw.point((x - 6, y - 1 + tilt), fill=SILHOUETTE)
    draw.point((x + 6, y - 1 - tilt), fill=SILHOUETTE)
    draw.line((x - 9, y + 2, x + 9, y + 2), fill=(40, 34, 60))  # the outriggers, low on the water
    draw.line((x, y - 1, x, y - 7), fill=SILHOUETTE)  # mast and sail
    for k in range(5):
        draw.line((x + 1, y - 7 + k, x + 1 + k, y - 7 + k), fill=SAIL)


def palm(draw: ImageDraw.ImageDraw, base_x: int, ground_y: int, f: int) -> None:
    """A palm leaning out over the wall, its fronds swaying."""
    top_x, top_y = base_x + 5, ground_y - 30
    for k in range(31):  # a gently curved trunk
        t = k / 30
        x = round(base_x + (top_x - base_x) * t * t)
        draw.point((x, ground_y - k), fill=PALM)
        if k % 4 == 0:
            draw.point((x + 1, ground_y - k), fill=FROND_LIT)
    sway = wave(f, 1) * 1.5
    for angle, length in ((-160, 11), (-120, 9), (-60, 10), (-20, 12), (20, 10), (160, 9), (100, 7)):
        a = math.radians(angle + sway * 6)
        for k in range(1, length):
            droop = (k / length) ** 2 * 4
            px = round(top_x + math.cos(a) * k)
            py = round(top_y + math.sin(a) * k * 0.55 + droop)
            draw.point((px, py), fill=FROND_LIT if k < 3 else FROND)
            if k % 2 == 0:
                draw.point((px, py + 1), fill=FROND)


def ground_row(h: int) -> int:
    """The row of the seawall's cap on a stage `h` rows tall."""
    return h - max(10, h // 6)


def bay(f: int, w: int, h: int) -> Image.Image:
    """Frame `f` of the bay on a `w` x `h` half-size stage. Clawd stands on the promenade below `ground_row(h)`."""
    ground_y = ground_row(h)
    horizon = round(ground_y * 0.7)
    frame = still(w, h, horizon, ground_y).copy()
    draw = ImageDraw.Draw(frame)

    for sx, sy, cycles, phase in star_field(w):  # stars, fading in and out
        level = wave(f, cycles, phase)
        if level > -0.2:
            draw.point((sx, sy), fill=STAR[0] if level > 0.5 else STAR[1])

    for cx, cy, cloud_w, cycles in ((24, 27, 18, 1), (88, 31, 14, 1), (52, 22, 10, 2)):  # thin clouds, drifting
        cy = round(cy * horizon / SKY_ROWS)
        dx = round(wave(f, cycles, cx) * 2)
        draw.line((cx + dx, cy, cx + dx + cloud_w, cy), fill=CLOUD_LIT)
        draw.line((cx + dx + 3, cy + 1, cx + dx + cloud_w + 4, cy + 1), fill=CLOUD)

    for k, (cx, cy) in enumerate(((78, 21), (70, 18))):  # two gulls circling, flapping out of step
        t = 2 * math.pi * (f % LOOP) / LOOP + k * 2.4
        cy = round(cy * horizon / SKY_ROWS)
        gull(draw, cx + 11 * math.cos(t), cy + 3 * math.sin(t), (f // 6 + k * 3) % 4 < 2)

    for wx, wy, cycles, phase in windows(w, horizon):  # the city switching its lights on and off
        draw.point((wx, wy), fill=WINDOW if wave(f, cycles, phase) > -0.3 else WINDOW_OFF)

    sun_x = round(w * 0.52)
    for row in range(1, ground_y - horizon, 2):  # the sun's road on the water: thin glints, wider nearer
        y = horizon + row
        half = 2 + row // 3
        shift = round(wave(f, 2, row * 0.9) * 1.5)
        for k, seg in enumerate(range(-half, half + 1, 5)):
            if wave(f, 1 + (k + row) % 2, row * 1.3 + k) < -0.2:  # each glint flickers on its own beat
                continue
            length = 3 if row < 5 else 2
            colour = SHINE if row < 5 else SHINE_DIM if row < 11 else (176, 96, 110)
            draw.line((sun_x + seg + shift, y, sun_x + seg + shift + length - 1, y), fill=colour)

    for row, period, cycles in ((3, 24, 1), (7, 30, 1), (11, 36, 2), (14, 40, 2), (18, 44, 2)):  # crests rolling
        y = horizon + row
        if y >= ground_y:
            continue
        offset = (f % LOOP) / LOOP * period * cycles
        for base in range(-period, w + period, period):
            cx = round(base + offset + row * 5) % (w + period) - period // 2
            if abs(cx - sun_x) > 3 + row // 2 + 2:
                draw.line((cx, y, cx + 2 + row // 5, y), fill=CREST)

    bob = wave(f, 2)
    bangka(draw, w * 0.82, horizon + 8 + round(bob), 1 if wave(f, 2, 1.2) > 0.4 else 0)

    for k, wx in enumerate(range(4, w, 22)):  # spray where the waves meet the wall
        if wave(f, 2, k * 1.7) > 0.75:
            draw.point((wx, ground_y - 1), fill=(200, 196, 230))
            draw.point((wx + 1, ground_y - 2), fill=(160, 150, 200))

    palm(draw, 4, ground_y, f)
    return frame
