"""The clock service: every quarter second, work out what the clock should show and get it there quickly.

Switching to a picture already on the clock takes a fraction of a second; sending a new one takes about three. So:
- a picture with exactly the right content is switched to at once;
- otherwise a close one (same activity, numbers at most 2 points off) is switched to at once, and the exact one is
  sent only if the screen stays put for a while;
- after the numbers change, the alert pictures are sent ahead of time, so an alert needn't wait for an upload, but
  only while half the hour's budget is left: alerts are always sent, so this only saves seconds;
- uploads stay within an hourly budget, to spare the clock's flash. Past the target, a new activity word waits, but
  the usage numbers on the clock are never left more than 2 points behind.
"""

from __future__ import annotations

import json
import logging
import signal
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import FrameType

from . import model, render, state
from .clock import Album, Clock, ClockError
from .config import Config, state_dir

log = logging.getLogger("deskclock")

POLL = 0.25
REFRESH_AFTER = 15.0  # seconds a close-enough picture may stay before the exact one is sent
TOLERANCE = 2  # percentage points a close-enough picture may be off
PREWARM = (model.NEEDS_YOU, model.QUESTION, model.YOUR_TURN)


def close_enough(a: model.Screen, b: model.Screen) -> bool:
    """Same activity, project, badge and team; each usage row within TOLERANCE points."""
    same = (a.activity, a.project, a.waiting, a.team) == (b.activity, b.project, b.waiting, b.team)
    return same and numbers_close(a, b)


def numbers_close(a: model.Screen, b: model.Screen) -> bool:
    """Each usage row within TOLERANCE points, known and dimmed alike."""
    for ra, rb in ((a.five_hour, b.five_hour), (a.seven_day, b.seven_day)):
        if (ra.used is None) != (rb.used is None) or ra.dim != rb.dim:
            return False
        if ra.used is not None and rb.used is not None and abs(ra.used - rb.used) > TOLERANCE:
            return False
    return True


class Pictures:
    """Rendered GIFs, kept in memory (a Screen always renders the same bytes)."""

    def __init__(self, renderer: Callable[[model.Screen], bytes] = render.render, size: int = 48) -> None:
        self.renderer = renderer
        self.size = size
        self.cache: OrderedDict[model.Screen, bytes] = OrderedDict()

    def get(self, screen: model.Screen) -> bytes:
        data = self.cache.pop(screen, None)
        if data is None:
            data = self.renderer(screen)
        self.cache[screen] = data
        while len(self.cache) > self.size:
            self.cache.popitem(last=False)
        return data

    def known(self) -> list[model.Screen]:
        return list(self.cache)


class Service:
    def __init__(
        self,
        config: Config,
        album: Album,
        clock: Clock,
        runtime: Path | None = None,
        pictures: Pictures | None = None,
        now: Callable[[], float] = time.time,
        original_path: Path | None = None,
    ) -> None:
        self.config = config
        self.album = album
        self.clock = clock
        self.runtime = runtime or model.runtime_dir()
        self.pictures = pictures or Pictures()
        self.now = now
        self.original_path = original_path or state_dir() / "original.json"
        self.steady = state.Steady()
        self.shown: model.Screen | None = None  # what the clock is showing
        self.shown_since = 0.0
        self.taken_over = False
        self.prewarmed: tuple[model.Row, model.Row, str] | None = None
        self.retry_at = 0.0
        self.backoff = 2.0

    # ---- what to show -------------------------------------------------------------------------------------------

    def desired(self, now: float) -> model.Screen:
        sessions, usage = state.load(self.runtime, now)
        screen = state.decide(sessions, usage, now)
        if not self.config.show_project:
            screen = replace(screen, project="")
        return self.steady.pick(screen, now)

    def budget(self, screen: model.Screen) -> bool:
        """May a picture for `screen` be sent now? Under the hourly target, yes. Past it, for an alert, for YOUR TURN,
        when one more session is waiting for the owner (the badge), or when the numbers on the clock have fallen
        behind. Past the cap, for an alert only."""
        sent = self.album.uploads_in_last_hour()
        if sent < self.config.uploads_per_hour or screen.activity in model.ALERTS:
            return True
        if sent < self.config.max_uploads_per_hour:
            behind = self.shown is None or not numbers_close(self.shown, screen)
            more_waiting = self.shown is not None and screen.waiting > self.shown.waiting
            return screen.activity == model.YOUR_TURN or more_waiting or behind
        return False

    def on_clock(self, screen: model.Screen) -> str | None:
        return self.album.on_clock(self.pictures.get(screen))

    def nearest_on_clock(self, screen: model.Screen) -> tuple[model.Screen, str] | None:
        for known in reversed(self.pictures.known()):
            if known != screen and close_enough(known, screen):
                name = self.album.on_clock(self.pictures.get(known))
                if name:
                    return known, name
        return None

    def fallback_on_clock(self, screen: model.Screen) -> tuple[model.Screen, str] | None:
        """Over budget: a picture on the clock with the right numbers, with the same activity (and, for the team, the
        same count) if there is one, else a single working picture. One with older numbers is never brought back, and
        a team picture never stands in for another count or for a single session."""
        working = (*model.WORKING_ACTIVITIES, model.AT_WORK)
        for rule in (
            lambda s: s.activity == screen.activity and s.team == screen.team,
            lambda s: s.activity in model.WORKING_ACTIVITIES and screen.activity in working,
        ):
            for known in reversed(self.pictures.known()):
                if rule(known) and numbers_close(known, screen):
                    name = self.album.on_clock(self.pictures.get(known))
                    if name:
                        return known, name
        return None

    # ---- talking to the clock -------------------------------------------------------------------------------------

    def take_over(self) -> None:
        if self.taken_over:
            return
        saved = self.clock.take_over()
        if not self.original_path.exists():
            self.original_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.original_path.write_text(json.dumps(saved))
            self.original_path.chmod(0o600)
        self.taken_over = True

    def restore(self) -> None:
        try:
            saved = json.loads(self.original_path.read_text())
        except (OSError, ValueError):
            log.info("no saved clock settings to put back")
            return
        self.clock.restore(saved)
        log.info("clock settings put back")

    def switch(self, screen: model.Screen, name: str, now: float) -> None:
        self.album.show(name)
        if screen != self.shown:
            self.shown_since = now
        self.shown = screen
        log.info(
            "showing %s%s %s 5h=%s wk=%s",
            render.headline(screen),
            f" +{screen.waiting}" if screen.waiting else "",
            screen.project or "-",
            screen.five_hour.used,
            screen.seven_day.used,
        )

    def send_and_show(self, screen: model.Screen, now: float) -> None:
        """Send the picture unless it turns out to be on the clock already (as after a restart, before the first
        listing), then show it."""
        started = time.monotonic()
        before = self.album.uploads_total
        name = self.album.ensure(self.pictures.get(screen))
        self.switch(screen, name, now)
        if self.album.uploads_total > before:
            log.info(
                "sent %s in %.1fs (%d sent this hour)",
                name,
                time.monotonic() - started,
                self.album.uploads_in_last_hour(),
            )

    def step(self) -> None:
        now = self.now()
        if now < self.retry_at:
            return
        target = self.desired(now)
        try:
            self.take_over()
            self.apply(target, now)
            self.prewarm(target)
            self.backoff = 2.0
        except ClockError as error:
            log.warning("clock: %s (retrying in %.0fs)", error, self.backoff)
            self.retry_at = now + self.backoff
            self.backoff = min(60.0, self.backoff * 2)
            self.taken_over = False

    def apply(self, target: model.Screen, now: float) -> None:
        if target == self.shown:
            return
        exact = self.on_clock(target)
        if exact:
            self.switch(target, exact, now)
            return
        near = self.nearest_on_clock(target)
        if near and self.shown is not None and close_enough(self.shown, target):
            if now - self.shown_since < REFRESH_AFTER or not self.budget(target):
                return  # what is up is close enough for now
        elif near:
            self.switch(near[0], near[1], now)
            return
        if self.budget(target):
            self.send_and_show(target, now)
            return
        fallback = self.fallback_on_clock(target)
        if fallback and fallback[0] != self.shown:
            self.switch(fallback[0], fallback[1], now)

    def prewarm(self, shown: model.Screen) -> None:
        """Send the alert pictures for the current numbers ahead of time, while half the hour's budget is left. Not
        for the team screen when project names are shown: the next alert's project isn't known."""
        key = (shown.five_hour, shown.seven_day, shown.project)
        team_with_names = shown.activity == model.AT_WORK and self.config.show_project
        if key == self.prewarmed or shown.activity in model.ALERTS or team_with_names:
            return
        for activity in PREWARM:
            screen = model.Screen(activity, shown.project, 0, shown.five_hour, shown.seven_day)
            if self.album.keep(self.pictures.get(screen)) or self.nearest_on_clock(screen):
                continue
            if self.album.uploads_in_last_hour() >= self.config.uploads_per_hour // 2:
                return
            before = self.album.uploads_total
            self.album.ensure(self.pictures.get(screen))
            if self.album.uploads_total > before:
                log.info("prepared %s ahead of time", activity)
                return  # one upload per step, so a real change is never kept waiting long
        self.prewarmed = key


def run(config: Config) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    clock = Clock(config.clock)
    album = Album(clock)
    service = Service(config, album, clock)
    stopping = False

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("deskclock: driving %s", config.clock)
    while not stopping:
        service.step()
        time.sleep(POLL)
    try:
        service.restore()
    except ClockError as error:
        log.warning("could not put the clock's settings back: %s", error)
    return 0
