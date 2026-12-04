"""Render the pictures in the README into docs/screens/.

Each gallery picture is exactly the GIF the clock is sent for that screen. The numbers and the project name are
examples. The tour strings a few screens together, the way they follow one another during a session.

    uv run python scripts/screens.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from deskclock import model, render
from deskclock.model import Row, Screen

OUT = Path(__file__).resolve().parent.parent / "docs" / "screens"
PROJECT = "my-project"


def screen(activity: str, five: int, five_left: str, week: int, week_left: str, waiting: int = 0) -> Screen:
    return Screen(activity, PROJECT, waiting, Row(five, five_left), Row(week, week_left))


# The 5-hour number climbs through the gallery, so it shows the green, amber and red levels.
GALLERY: dict[str, Screen] = {
    "thinking": screen(model.THINKING, 8, "4H", 3, "6D"),
    "reading": screen(model.READING, 12, "4H", 4, "6D"),
    "searching": screen(model.SEARCHING, 17, "4H", 5, "6D"),
    "editing": screen(model.EDITING, 26, "3H", 7, "6D"),
    "running": screen(model.RUNNING, 34, "3H", 9, "6D"),
    "testing": screen(model.TESTING, 43, "3H", 11, "6D"),
    "committing": screen(model.COMMITTING, 52, "2H", 13, "6D"),
    "pushing": screen(model.PUSHING, 55, "2H", 14, "6D"),
    "browsing": screen(model.BROWSING, 61, "2H", 16, "6D"),
    "delegating": screen(model.DELEGATING, 68, "2H", 18, "6D"),
    "planning": screen(model.PLANNING, 72, "1H", 19, "6D"),
    "tidying": screen(model.TIDYING, 76, "1H", 20, "6D"),
    "needs-you": screen(model.NEEDS_YOU, 81, "1H", 22, "6D", waiting=1),
    "question": screen(model.QUESTION, 84, "59M", 23, "6D"),
    "your-turn": screen(model.YOUR_TURN, 88, "45M", 24, "6D"),
    "oops": screen(model.OOPS, 93, "30M", 25, "6D"),
    "limit": screen(model.LIMIT, 100, "22M", 27, "6D"),
    "resting": screen(model.RESTING, 2, "5H", 27, "5D"),
    "team": Screen(model.AT_WORK, "", 1, Row(64, "2H"), Row(31, "4D"), team=5),
}

TOUR = (
    (model.THINKING, 41),
    (model.READING, 41),
    (model.EDITING, 42),
    (model.TESTING, 43),
    (model.NEEDS_YOU, 44),
    (model.COMMITTING, 45),
    (model.PUSHING, 45),
    (model.YOUR_TURN, 46),
)
TOUR_FRAMES = 20  # GIF frames per screen: about 3.3 s
TOUR_SCALE = 2  # drawn twice the clock's size, pixel for pixel, so it stays sharp at the top of the README


def tour() -> bytes:
    frames: list[Image.Image] = []
    for activity, used in TOUR:
        shown = screen(activity, used, "2H", 15, "5D")
        for f in range(0, TOUR_FRAMES * render.STEP, render.STEP):
            picture = render.frame(shown, f)
            frames.append(picture.resize((render.SIZE * TOUR_SCALE,) * 2, Image.Resampling.NEAREST))
    return render.encode(frames, samples=len(TOUR))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, shown in GALLERY.items():
        (OUT / f"{name}.gif").write_bytes(render.render(shown))
    (OUT / "tour.gif").write_bytes(tour())
    for path in sorted(OUT.glob("*.gif")):
        print(f"{path.stat().st_size // 1024:5d} KB  {path.relative_to(OUT.parent.parent)}")


if __name__ == "__main__":
    main()
