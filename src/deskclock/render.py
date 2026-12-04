"""Turn a Screen into the animated GIF the clock plays: the bay, Clawd at work, the status at the top and the usage
limits at the bottom. The same Screen always renders to the same bytes."""

from __future__ import annotations

import functools
import io
import itertools
import math

from PIL import Image, ImageChops, ImageDraw

from . import model
from .art import clawd, manila_bay
from .art.font import draw_text, fit_scale, text_width

Colour = tuple[int, int, int]

SIZE = 240
STAGE_W, STAGE_H = 120, 86  # the bay, drawn at half size: 240 x 172 on the clock
PANEL_TOP = STAGE_H * 2
FRAMES = 60  # frames in the GIF: every second scene frame
STEP = clawd.LOOP // FRAMES
DURATIONS = (160, 170)  # milliseconds, alternating: a 9.9 s loop

PANEL: Colour = (11, 13, 19)
INK: Colour = (24, 12, 22)
WHITE: Colour = (250, 246, 238)
MUTED: Colour = (186, 176, 214)
DIM: Colour = (104, 100, 124)
TRACK: Colour = (38, 40, 54)
GREEN: Colour = (120, 222, 140)
AMBER: Colour = (255, 196, 90)
RED: Colour = (255, 96, 86)

BANNERS: dict[str, tuple[Colour, Colour, Colour]] = {  # activity: (banner, banner lit, text)
    model.NEEDS_YOU: ((150, 24, 34), (214, 44, 52), WHITE),
    model.QUESTION: ((196, 120, 20), (240, 164, 40), INK),
    model.YOUR_TURN: ((24, 104, 96), (34, 140, 124), WHITE),
    model.ERROR: ((96, 30, 60), (130, 40, 80), WHITE),
    model.LIMIT: ((70, 40, 110), (96, 56, 150), WHITE),
}


def level(used: int) -> Colour:
    return GREEN if used < 50 else AMBER if used < 80 else RED


def _row(draw: ImageDraw.ImageDraw, top: int, label: str, row: model.Row) -> None:
    draw_text(draw, 6, top + 7, label, 2, MUTED if not row.dim else DIM)
    number = "--" if row.used is None else f"{row.used}%"
    colour = DIM if row.dim or row.used is None else level(row.used)
    draw_text(draw, 132 - text_width(number, 4), top, number, 4, colour)
    bar_l, bar_r, bar_t = 140, 196, top + 9
    draw.rectangle((bar_l, bar_t, bar_r, bar_t + 9), fill=TRACK)
    if row.used:
        fill_r = bar_l + round((bar_r - bar_l) * min(100, row.used) / 100)
        draw.rectangle((bar_l, bar_t, fill_r, bar_t + 9), fill=colour)
        for x in range(bar_l + 1, fill_r, 3):  # a little shine along the top of the bar
            draw.point((x, bar_t + 1), fill=WHITE if not row.dim else MUTED)
    if row.left:
        draw_text(draw, 236 - text_width(row.left, 2), top + 7, row.left, 2, MUTED if not row.dim else DIM)


@functools.lru_cache(maxsize=8)
def _panel(five: model.Row, week: model.Row) -> Image.Image:
    image = Image.new("RGB", (SIZE, SIZE - PANEL_TOP), PANEL)
    draw = ImageDraw.Draw(image)
    draw.line((0, 0, SIZE - 1, 0), fill=(52, 44, 70))
    _row(draw, 6, "5H", five)
    _row(draw, 37, "WK", week)
    return image


def headline(screen: model.Screen) -> str:
    """The word at the top: the activity, or how many sessions are at work on the team screen."""
    return f"{screen.team} {model.AT_WORK}" if screen.activity == model.AT_WORK else screen.activity


def _header(draw: ImageDraw.ImageDraw, screen: model.Screen, f: int) -> None:
    word = headline(screen)
    scale = fit_scale(word, 196 if screen.waiting else 226, (3, 2))
    banner = BANNERS.get(word)
    text_colour = WHITE
    if banner:
        lit = math.sin(2 * math.pi * f / 30) > 0 if word in model.ALERTS else False
        colour = banner[1] if lit else banner[0]
        width = text_width(word, scale) + 16
        draw.rectangle((2, 3, 2 + width, 3 + 7 * scale + 9), fill=clawd.OUTLINE)
        draw.rectangle((4, 5, width, 1 + 7 * scale + 9), fill=colour)
        text_colour = banner[2]
        draw_text(draw, 10, 9, word, scale, text_colour)
    else:
        draw_text(draw, 8, 8, word, scale, WHITE if word != model.RESTING else MUTED, outline=INK)
    if screen.project:
        project = screen.project if len(screen.project) <= 19 else screen.project[:19].rstrip("-._")  # 20 don't fit
        draw_text(draw, 8, 9 + 7 * scale + 10, project, 2, MUTED, outline=INK)
    if screen.waiting:
        badge = f"+{screen.waiting}"
        w = text_width(badge, 2)
        draw.rectangle((234 - w - 8, 5, 236, 27), fill=clawd.OUTLINE)
        draw.rectangle((234 - w - 6, 7, 234, 25), fill=(34, 140, 124))
        draw_text(draw, 234 - w - 2, 9, badge, 2, WHITE)


def _alert_border(draw: ImageDraw.ImageDraw, activity: str, f: int) -> None:
    if activity not in model.ALERTS:
        return
    colour = BANNERS[activity][1] if math.sin(2 * math.pi * f / 30) > 0 else BANNERS[activity][0]
    draw.rectangle((0, 0, SIZE - 1, PANEL_TOP - 1), outline=colour, width=3)


def frame(screen: model.Screen, f: int) -> Image.Image:
    """Scene frame `f` (0 to clawd.LOOP - 1) of the picture for `screen`."""
    stage = manila_bay.bay(f, STAGE_W, STAGE_H).resize((SIZE, PANEL_TOP), Image.Resampling.NEAREST)
    image = Image.new("RGB", (SIZE, SIZE), PANEL)
    image.paste(stage, (0, 0))
    if screen.activity == model.AT_WORK:
        clawd.place_team(image, screen.team, f)
    else:
        clawd.place(image, clawd.pose_for(screen.activity, f), f)
    draw = ImageDraw.Draw(image)
    _alert_border(draw, screen.activity, f)
    _header(draw, screen, f)
    image.paste(_panel(screen.five_hour, screen.seven_day), (0, PANEL_TOP))
    return image


TRANSPARENT = 255  # palette index kept free for "same as the frame before"


def encode(frames: list[Image.Image], samples: int = 4) -> bytes:
    """A looping GIF of `frames`, sharing one palette made from `samples` frames spread evenly through them. Every
    frame after the first leaves the pixels that didn't change transparent, so the clock gets a file a fraction of the
    size."""
    width, height = frames[0].size
    sample = Image.new("RGB", (width, height * samples))
    for k in range(samples):
        sample.paste(frames[k * len(frames) // samples], (0, height * k))
    palette = sample.quantize(colors=200, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    indexed = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    raw_palette = palette.getpalette() or []
    raw_palette = (raw_palette + [0] * 768)[:768]
    out_frames = [indexed[0]]
    for prev, cur in itertools.pairwise(indexed):
        changed = ImageChops.difference(_plane(prev), _plane(cur)).point(lambda v: 255 if v else 0)
        delta = Image.new("P", cur.size, TRANSPARENT)
        delta.putpalette(raw_palette)
        delta.paste(cur, (0, 0), changed)
        out_frames.append(delta)
    out = io.BytesIO()
    out_frames[0].save(
        out,
        format="GIF",
        save_all=True,
        append_images=out_frames[1:],
        loop=0,
        optimize=False,
        duration=[DURATIONS[k % 2] for k in range(len(out_frames))],
        disposal=1,
        transparency=TRANSPARENT,
    )
    return out.getvalue()


def _plane(image: Image.Image) -> Image.Image:
    """The palette indexes of an indexed image, as a greyscale image (for comparing frames)."""
    return Image.frombytes("L", image.size, image.tobytes())


def render(screen: model.Screen) -> bytes:
    """The looping GIF for `screen`."""
    return encode([frame(screen, f) for f in range(0, clawd.LOOP, STEP)])
