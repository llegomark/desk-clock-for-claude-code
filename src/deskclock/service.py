"""The clock service: every quarter second, work out what the clock should show and get it there quickly.

Switching to a picture already on the clock takes a fraction of a second; sending a new one takes about three. So:
- a picture with exactly the right content is switched to at once;
- otherwise a close one (same activity, numbers at most 2 points off) is switched to at once, and the exact one is
  sent only if the screen stays put for a while;
- after the numbers change, the alert pictures are sent ahead of time, so an alert needn't wait for an upload, but
  only while half the hour's budget is left: alerts are always sent, so this only saves seconds;
- uploads stay within an hourly budget, to spare the clock's flash. Past the target, a new activity word waits, but
  the usage numbers on the clock are never left more than 2 points behind, and a screen that would mislead (an
  alert, YOUR TURN, ERROR, LIMIT or OOPS) never stays up once it is over.
"""

from __future__ import annotations

import json
import logging
import os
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
MISLEADING = (*model.ALERTS, model.YOUR_TURN, model.ERROR, model.LIMIT, model.OOPS)  # wrong once they're over
MAX_BACKOFF = 60.0


def close_enough(a: model.Screen, b: model.Screen) -> bool:
    """Same activity, project, badge and team; each usage row within TOLERANCE points, with the same countdown."""
    same = (a.activity, a.project, a.waiting, a.team) == (b.activity, b.project, b.waiting, b.team)
    return same and numbers_close(a, b)


def numbers_close(a: model.Screen, b: model.Screen) -> bool:
    """Each usage row within TOLERANCE points, known and dimmed alike, with the same countdown."""
    for ra, rb in ((a.five_hour, b.five_hour), (a.seven_day, b.seven_day)):
        if (ra.used is None) != (rb.used is None) or ra.dim != rb.dim or ra.left != rb.left:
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

    def peek(self, screen: model.Screen) -> bytes | None:
        """The picture if it is in memory, without counting it as used (for scans over the known pictures)."""
        return self.cache.get(screen)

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

    def budget(self, screen: model.Screen, *, refresh: bool = False) -> bool:
        """May a picture for `screen` be sent now? Under the hourly target, yes. Past it: for an alert, for YOUR TURN,
        to leave a screen that would mislead once it is over, when one more session is waiting for the owner (the
        badge), or when the numbers on the clock have fallen behind. Past the cap: to raise an alert or to take one
        down. Refreshing a close picture of an alert already up is no alert."""
        sent = self.album.uploads_in_last_hour()
        shown = self.shown
        changes = shown is not None and screen.activity != shown.activity
        raising = screen.activity in model.ALERTS and not refresh
        lowering = changes and shown is not None and shown.activity in model.ALERTS
        if sent < self.config.uploads_per_hour or raising or lowering:
            return True
        if sent < self.config.max_uploads_per_hour:
            behind = shown is None or not numbers_close(shown, screen)
            more_waiting = shown is not None and screen.waiting > shown.waiting
            leaving = changes and shown is not None and shown.activity in MISLEADING
            return screen.activity == model.YOUR_TURN or more_waiting or behind or leaving
        return False

    def on_clock(self, screen: model.Screen) -> str | None:
        return self.album.on_clock(self.pictures.get(screen))

    def nearest_on_clock(self, screen: model.Screen) -> tuple[model.Screen, str] | None:
        for known in reversed(self.pictures.known()):
            if known != screen and close_enough(known, screen):
                name = self._on_clock_known(known)
                if name:
                    return known, name
        return None

    def fallback_on_clock(self, screen: model.Screen) -> tuple[model.Screen, str] | None:
        """Over budget: a picture on the clock with the right numbers, with the same activity and project (and, for
        the team, the same count) if there is one, else a working picture for the same project. One with older numbers
        is never brought back, OOPS never stands in, and a team picture never stands in for another count or for a
        single session; any working picture may stand in for the team."""
        working = (*model.WORKING_ACTIVITIES, model.AT_WORK)

        def same(s: model.Screen) -> bool:
            return (s.activity, s.team, s.project) == (screen.activity, screen.team, screen.project)

        def stand_in(s: model.Screen) -> bool:
            return (
                s.activity in model.WORKING_ACTIVITIES
                and s.activity != model.OOPS
                and screen.activity in working
                and (screen.activity == model.AT_WORK or s.project == screen.project)
            )

        for rule in (same, stand_in):
            for known in reversed(self.pictures.known()):
                if rule(known) and numbers_close(known, screen):
                    name = self._on_clock_known(known)
                    if name:
                        return known, name
        return None

    def _on_clock_known(self, known: model.Screen) -> str | None:
        data = self.pictures.peek(known)
        return None if data is None else self.album.on_clock(data)

    # ---- talking to the clock -------------------------------------------------------------------------------------

    def take_over(self) -> None:
        """Read the clock's settings, save them (unless settings saved by an earlier run are still to be put back),
        and only then switch the clock over: a switch that fails half-way can't spoil what was saved."""
        if self.taken_over:
            return
        current = self.clock.settings()
        if not self.original_path.exists():
            self.original_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write_private(self.original_path, json.dumps(current))
        self.clock.select_album(current)
        self.taken_over = True

    def restore(self) -> None:
        """Put the saved settings back, then forget them: the next take-over saves the clock's settings afresh."""
        try:
            saved = json.loads(self.original_path.read_text())
        except (OSError, ValueError):
            log.info("no saved clock settings to put back")
            return
        if not isinstance(saved, dict):
            saved = {}
        try:
            self.clock.restore(saved)
        except ValueError as error:
            log.warning("the saved clock settings are damaged (%s): set the clock's theme on the clock", error)
            return
        self.original_path.unlink(missing_ok=True)
        log.info("clock settings put back")

    def switch(self, screen: model.Screen, name: str, now: float) -> None:
        self.album.show(name)
        if screen != self.shown:
            self.shown_since = now
        self.shown = screen
        log.info(  # never the project: the journal is kept on disk, and others may read it
            "showing %s%s 5h=%s wk=%s",
            render.headline(screen),
            f" +{screen.waiting}" if screen.waiting else "",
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
        if 0 < self.retry_at - now <= MAX_BACKOFF:
            return  # further off than that, the clock has been set back: try now
        target = self.desired(now)
        try:
            self.take_over()
            self.apply(target, now)
            self.prewarm(target)
            self.backoff = 2.0
        except ClockError as error:
            log.warning("clock: %s (retrying in %.0fs)", error, self.backoff)
            self.retry_at = now + self.backoff
            self.backoff = min(MAX_BACKOFF, self.backoff * 2)
            self.taken_over = False
            self.shown = None  # the request may have reached the clock before it failed: show the next one again

    def apply(self, target: model.Screen, now: float) -> None:
        if target == self.shown:
            return
        exact = self.on_clock(target)
        if exact:
            self.switch(target, exact, now)
            return
        near = self.nearest_on_clock(target)
        if near and self.shown is not None and close_enough(self.shown, target):
            fresh = 0 <= now - self.shown_since < REFRESH_AFTER  # a clock set back doesn't make it wait
            if fresh or not self.budget(target, refresh=True):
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
        while no project is shown (the team screen, RESTING) if project names are on: the next alert's project isn't
        known. A close picture already on the clock is kept for the alert instead."""
        key = (shown.five_hour, shown.seven_day, shown.project)
        unknown_project = not shown.project and self.config.show_project
        if key == self.prewarmed or shown.activity in model.ALERTS or unknown_project:
            return
        for activity in PREWARM:
            screen = model.Screen(activity, shown.project, 0, shown.five_hour, shown.seven_day)
            if self.album.keep(self.pictures.get(screen)):
                continue
            near = self.nearest_on_clock(screen)
            if near:
                self.album.keep(self.pictures.get(near[0]))
                continue
            if self.album.uploads_in_last_hour() >= self.config.uploads_per_hour // 2:
                return
            before = self.album.uploads_total
            self.album.ensure(self.pictures.get(screen))
            if self.album.uploads_total > before:
                log.info("prepared %s ahead of time", activity)
                return  # one upload per step, so a real change is never kept waiting long
        self.prewarmed = key


def _write_private(path: Path, text: str) -> None:
    """Write a file only its owner can read, created that way (never readable by others, even for a moment)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(text)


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
