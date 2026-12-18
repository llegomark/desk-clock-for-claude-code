"""The clock service: every quarter second, work out what the clock should show and get it there quickly.

Switching to a picture already on the clock takes a fraction of a second; sending a new one takes about three. So:
- a picture with exactly the right content is switched to at once;
- otherwise a close one (same activity, numbers at most 2 points off, any countdown) is switched to at once, and the
  exact one is sent only if the screen stays put for a while;
- after the numbers change, the alert pictures are sent ahead of time, so an alert needn't wait for an upload, but
  only while half the hour's budget is left: alerts are always sent, so this only saves seconds;
- uploads stay within an hourly budget, to spare the clock's flash. Past the target, a new activity word waits, but
  the usage numbers and countdowns on the clock are never left behind for long, and a screen that would mislead (an
  alert, YOUR TURN, ERROR, LIMIT or OOPS) never stays up once it is over.
"""

from __future__ import annotations

import contextlib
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
from .clock import Album, Clock, ClockError, Settings, checked_settings, find_clock
from .config import Config, state_dir
from .config import write as write_config

log = logging.getLogger("deskclock")

POLL = 0.25
REFRESH_AFTER = 15.0  # seconds a close-enough picture (or one with an older countdown) may stay before the exact one
TOLERANCE = 2  # percentage points a close-enough picture may be off
PREWARM = (model.NEEDS_YOU, model.QUESTION, model.YOUR_TURN)
MISLEADING = (*model.ALERTS, model.YOUR_TURN, model.ERROR, model.LIMIT, model.OOPS)  # wrong once they're over
MAX_BACKOFF = 60.0
SCAN_EVERY = 300.0  # seconds between looks for a clock that doesn't answer


def close_enough(a: model.Screen, b: model.Screen) -> bool:
    """Same activity, project, badge and team; each usage row within TOLERANCE points, whatever the countdown."""
    same = (a.activity, a.project, a.waiting, a.team) == (b.activity, b.project, b.waiting, b.team)
    return same and numbers_close(a, b)


def numbers_close(a: model.Screen, b: model.Screen) -> bool:
    """Each usage row within TOLERANCE points, known and dimmed alike (the countdown may differ)."""
    for ra, rb in ((a.five_hour, b.five_hour), (a.seven_day, b.seven_day)):
        if (ra.used is None) != (rb.used is None) or ra.dim != rb.dim:
            return False
        if ra.used is not None and rb.used is not None and abs(ra.used - rb.used) > TOLERANCE:
            return False
    return True


def countdowns(screen: model.Screen) -> tuple[str, str]:
    return screen.five_hour.left, screen.seven_day.left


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
        finder: Callable[[str], list[str]] = find_clock,
        connect: Callable[[str], tuple[Clock, Album]] | None = None,
        save: Callable[[Config], object] = write_config,
    ) -> None:
        self.config = config
        self.album = album
        self.clock = clock
        self.runtime = runtime or model.runtime_dir()
        self.pictures = pictures or Pictures()
        self.now = now
        self.original_path = original_path or state_dir() / "original.json"
        self.steady = state.Steady()
        self.shown: model.Screen | None = None  # what the clock is showing; None after a failed try
        self.last_shown: model.Screen | None = None  # what was last shown for sure: after a failed try, maybe still up
        self.shown_since = 0.0
        self.taken_over = False
        self.prewarmed: tuple[object, ...] | None = None
        self.retry_at = 0.0
        self.backoff = 2.0
        self.finder = finder
        self.connect = connect or connect_to
        self.save = save
        self.last_scan: float | None = None

    # ---- what to show -------------------------------------------------------------------------------------------

    def desired(self, now: float) -> model.Screen:
        sessions, usage = state.load(self.runtime, now)
        screen = state.decide(sessions, usage, now)
        if not self.config.show_project:
            screen = replace(screen, project="")
        return self.steady.pick(screen, now)

    def budget(self, screen: model.Screen) -> bool:
        """May a picture for `screen` be sent now? Under the hourly target, yes. Past it: for YOUR TURN, to leave a
        screen that would mislead once it is over, when one more session is waiting for the owner (the badge), or
        when the numbers or countdowns on the clock have fallen behind. Past the cap too: to raise an alert that
        isn't up (an alert up with other numbers is no new alert), or to take one down.

        What is up is what was shown last; after a failed try, what was last shown for sure (an alert, say, that the
        failed try was to take down)."""
        sent = self.album.uploads_in_last_hour()
        up = self.shown or self.last_shown
        changes = up is None or (screen.activity, screen.project) != (up.activity, up.project)
        raising = screen.activity in model.ALERTS and changes
        lowering = changes and up is not None and up.activity in model.ALERTS
        if sent < self.config.uploads_per_hour or raising or lowering:
            return True
        if sent < self.config.max_uploads_per_hour:
            behind = up is None or not numbers_close(up, screen) or countdowns(up) != countdowns(screen)
            more_waiting = up is not None and screen.waiting > up.waiting
            leaving = changes and up is not None and up.activity in MISLEADING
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
        if self.saved_settings() is None:
            self.original_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write_private(self.original_path, json.dumps(current))
        self.clock.select_album(current)
        self.taken_over = True

    def saved_settings(self) -> Settings | None:
        """The settings an earlier take-over saved, or None. Damaged ones are reported and forgotten."""
        try:
            text = self.original_path.read_text()
        except FileNotFoundError:
            return None
        try:
            return checked_settings(json.loads(text))
        except (ValueError, RecursionError) as error:
            log.warning("the saved clock settings are damaged (%s): forgot them", error)
            self.original_path.unlink(missing_ok=True)
            return None

    def restore(self) -> None:
        """Put the saved settings back, then forget them: the next take-over saves the clock's settings afresh."""
        saved = self.saved_settings()
        if saved is None:
            log.info("no saved clock settings to put back: if the clock still shows our pictures, pick a theme on it")
            return
        self.clock.restore(saved)
        self.original_path.unlink(missing_ok=True)
        log.info("clock settings put back")

    def switch(self, screen: model.Screen, name: str, now: float) -> None:
        self.album.show(name)
        if screen != self.shown:
            self.shown_since = now
        self.shown = self.last_shown = screen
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
            self.look_for_clock(now)

    def look_for_clock(self, now: float) -> None:
        """With `scan` on, and the clock not answering: look for it on the local network (no more than every
        SCAN_EVERY seconds). Only exactly one clock found is used, and saved in the config as the clock's address."""
        if not self.config.scan or (self.last_scan is not None and now - self.last_scan < SCAN_EVERY):
            return
        self.last_scan = now
        found = self.finder(self.config.clock)
        if not found:
            log.info("scan: no clock found on the local network")
            return
        if len(found) > 1:
            log.warning("scan: several clocks found (%s), using none", ", ".join(found))
            return
        address = found[0]
        log.info("scan: the clock is now at %s (it was %s)", address, self.config.clock)
        self.clock, self.album = self.connect(address)
        self.config = replace(self.config, clock=address)
        self.taken_over = False
        self.shown = None
        self.prewarmed = None
        self.retry_at = 0.0
        self.backoff = 2.0
        try:
            self.save(self.config)
        except OSError as error:
            log.warning("scan: couldn't save the new address in the config: %s", error)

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
            if fresh or not self.budget(target):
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
        known. A close picture already on the clock is kept for the alert instead. A new countdown alone sends none:
        a picture with the old one stands in until the exact one is sent."""
        rows = (shown.five_hour, shown.seven_day)
        key = (*(replace(row, left="") for row in rows), shown.project)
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
    """Replace a file with one only its owner can read (never readable by others, even for a moment), atomically: a
    crash part-way leaves the old file or none, never half of one."""
    temp = path.with_name(f".{path.name}.{os.getpid()}-{os.urandom(4).hex()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(text.encode())
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def connect_to(address: str) -> tuple[Clock, Album]:
    clock = Clock(address)
    return clock, Album(clock)


def run(config: Config) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    clock, album = connect_to(config.clock)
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
