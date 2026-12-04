"""The pictures: every activity renders, loops without a jump, stays small, and the same Screen gives the same bytes."""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageChops

from deskclock import model, render
from deskclock.art import clawd
from deskclock.art.font import fit_scale, text_width

ROWS = (model.Row(43, "2H"), model.Row(15, "5D"))


@pytest.mark.parametrize("activity", model.ALL_ACTIVITIES)
def test_every_activity_renders_a_small_looping_gif(activity: str) -> None:
    data = render.render(model.Screen(activity, "my-project", 0, *ROWS))
    image = Image.open(io.BytesIO(data))
    assert image.size == (240, 240)
    assert image.n_frames == render.FRAMES
    assert image.info.get("loop") == 0
    assert len(data) <= 150_000, f"{activity}: {len(data)} bytes"


@pytest.mark.parametrize("activity", model.ALL_ACTIVITIES)
def test_the_loop_has_no_jump(activity: str) -> None:
    screen = model.Screen(activity, "p", 0, *ROWS)
    first, after_last = render.frame(screen, 0), render.frame(screen, clawd.LOOP)
    assert ImageChops.difference(first, after_last).getbbox() is None


def test_same_screen_same_bytes_and_numbers_matter() -> None:
    screen = model.Screen(model.READING, "p", 0, *ROWS)
    assert render.render(screen) == render.render(screen)
    other = model.Screen(model.READING, "p", 0, model.Row(44, "2H"), ROWS[1])
    assert render.render(other) != render.render(screen)


def test_gif_frames_decode_to_full_pictures() -> None:
    """Later frames carry only what changed; decoded, every frame must equal the frame that was drawn."""
    screen = model.Screen(model.EDITING, "p", 0, *ROWS)
    image = Image.open(io.BytesIO(render.render(screen)))
    for k in (1, 17, render.FRAMES - 1):
        image.seek(k)
        drawn = render.frame(screen, k * render.STEP)
        diff = ImageChops.difference(image.convert("RGB"), drawn)
        # quantising to one palette may shift a colour a little, never the picture
        assert max(band[1] for band in diff.getextrema()) < 60


def test_a_gif_of_several_screens_keeps_each_screens_colours() -> None:
    """The README's tour strings screens together at twice the size: sampling each screen for the palette keeps the
    colours of all of them."""
    activities = (model.READING, model.YOUR_TURN, model.LIMIT, model.NEEDS_YOU)
    screens = [model.Screen(activity, "p", 0, *ROWS) for activity in activities]
    frames = [render.frame(s, f).resize((480, 480), Image.Resampling.NEAREST) for s in screens for f in (0, 20, 40)]
    image = Image.open(io.BytesIO(render.encode(frames, samples=len(screens))))
    assert (image.size, image.n_frames) == ((480, 480), len(frames))
    for k, drawn in enumerate(frames):
        image.seek(k)
        diff = ImageChops.difference(image.convert("RGB"), drawn)
        assert max(band[1] for band in diff.getextrema()) <= 20


@pytest.mark.parametrize("activity", model.ALL_ACTIVITIES)
def test_every_word_fits_the_top(activity: str) -> None:
    scale = fit_scale(activity, 196, (3, 2))
    assert text_width(activity, scale) <= 196


def test_unknown_and_missing_numbers_render() -> None:
    screen = model.Screen(model.RESTING, "", 3, model.Row(None, ""), model.Row(0, "", dim=True))
    assert render.render(screen)
