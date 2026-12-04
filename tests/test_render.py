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


# The team screen.


@pytest.mark.parametrize("team", [3, 4, 5, 7])
def test_team_screens_render_small_looping_gifs(team: int) -> None:
    screen = model.Screen(model.AT_WORK, "", 1, *ROWS, team=team)
    data = render.render(screen)
    image = Image.open(io.BytesIO(data))
    assert (image.size, image.n_frames) == ((240, 240), render.FRAMES)
    assert len(data) <= 150_000, f"team {team}: {len(data)} bytes"
    assert ImageChops.difference(render.frame(screen, 0), render.frame(screen, clawd.LOOP)).getbbox() is None


def test_the_team_word_is_the_real_count_and_fits_beside_a_badge() -> None:
    word = render.headline(model.Screen(model.AT_WORK, "", 3, team=12))
    assert word == "12 AT WORK"
    assert text_width(word, fit_scale(word, 196, (3, 2))) <= 196


@pytest.mark.parametrize("team", [3, 4, 5, 7])
def test_the_team_is_at_most_five_clawds_all_on_the_screen(team: int) -> None:
    for f in (0, 37, 90):
        poses = clawd.team_poses(team, f)
        assert len(poses) == min(team, 5)
        for pose in poses:  # Clawd's own 20-wide box; the sprite canvas around it is transparent
            assert pose.x >= 0 and pose.x + 20 * clawd.TEAM_GRAIN <= 240


def test_seven_at_work_differs_from_five_only_in_the_word() -> None:
    seven, five = (render.frame(model.Screen(model.AT_WORK, team=n), 11) for n in (7, 5))
    assert ImageChops.difference(seven, five).getbbox()[3] <= 40  # type: ignore[index]


def test_one_more_session_adds_a_clawd_on_the_seawall() -> None:
    three, four = (render.frame(model.Screen(model.AT_WORK, team=n), 11) for n in (3, 4))
    assert ImageChops.difference(three, four).getbbox()[3] > 120  # type: ignore[index]


@pytest.mark.parametrize("team", [3, 4, 5, 7])
def test_every_team_clawd_is_drawn_inside_the_scene(team: int) -> None:
    for f in range(0, clawd.LOOP, 5):
        bare = Image.new("RGB", (240, 240))
        drawn = bare.copy()
        clawd.place_team(drawn, team, f)
        box = ImageChops.difference(bare, drawn).getbbox()
        assert box is not None
        left, top, right, bottom = box
        assert left > 0 and right < 240, f"frame {f}: {box} touches a side"
        assert top > 40 and bottom <= render.PANEL_TOP, f"frame {f}: {box} reaches the header or the panel"


@pytest.mark.parametrize(("team", "waiting"), [(12, 3), (99, 12)])
def test_the_team_word_stays_clear_of_the_badge(team: int, waiting: int) -> None:
    with_badge = render.frame(model.Screen(model.AT_WORK, "", waiting, team=team), 0)
    without = render.frame(model.Screen(model.AT_WORK, "", 0, team=team), 0)
    badge = ImageChops.difference(with_badge, without).getbbox()
    assert badge is not None and badge[3] <= 40
    short = render.frame(model.Screen(model.AT_WORK, "", 0, team=3), 0)  # "3 AT WORK" ends well left of it
    assert ImageChops.difference(without.crop(badge), short.crop(badge)).getbbox() is None


@pytest.mark.parametrize(
    ("project", "drawn"),
    [("desk-clock-for-claud", "desk-clock-for-clau"), ("abcdefghij-klmnopq.r", "abcdefghij-klmnopq")],
)
def test_a_20_character_project_is_cut_to_19_at_full_size_not_drawn_tiny(project: str, drawn: str) -> None:
    long, cut = (render.frame(model.Screen(model.READING, name, 0, *ROWS), 0) for name in (project, drawn))
    assert ImageChops.difference(long, cut).getbbox() is None
