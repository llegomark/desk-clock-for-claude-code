"""State: from the reporter's files to the Screen the clock should show.

``load`` reads the runtime folder and tidies stale session files, ``decide`` turns what was read into one Screen, and
``Steady`` keeps a burst of working activities from thrashing the clock. Standard library only, no network, no
threads and no real time: everything that depends on time takes ``now`` (unix seconds).

Aging, by the time since a session's last event:

- NEEDS YOU and QUESTION stay alerts for 30 min, are YOUR TURN until 2 h, then RESTING.
- OOPS shows for 3 s, then the activity before it (THINKING if there is none, or if it was OOPS or an alert, which
  the OOPS event cleared), aged like a working activity.
- Everything else rests after 30 min.
- A session whose event is more than 10 min in the future rests: this clock has been set back, or its was ahead.

Choosing: sessions whose status line has never run (unwatched runs) don't count. An alert wins, NEEDS YOU before
QUESTION, newest first; otherwise, when TEAM_FROM (3) or more sessions are working, the team screen (AT WORK, no
project, ``team`` = how many); otherwise the newest session that isn't resting; otherwise RESTING. ``waiting`` counts
the other sessions that want the owner (YOUR TURN, ERROR, LIMIT or an alert); on the team screen, all of them.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from deskclock.model import (
    ALERTS,
    ALL_ACTIVITIES,
    AT_WORK,
    ERROR,
    LIMIT,
    NEEDS_YOU,
    OOPS,
    QUESTION,
    RESTING,
    SCHEMA,
    TEAM_FROM,
    THINKING,
    WORKING_ACTIVITIES,
    YOUR_TURN,
    Row,
    Screen,
    coarse_left,
)

OOPS_FOR = 3.0  # seconds OOPS shows before the activity before it returns
ALERT_FOR = 30 * 60.0  # an alert stays an alert this long, then becomes YOUR TURN...
YOUR_TURN_UNTIL = 2 * 3600.0  # ...until it is this old, then RESTING
QUIET_AFTER = 30 * 60.0  # every other activity rests after this long without an event
STALE_AFTER = 24 * 3600.0  # session files older than this (or this far in the future) are deleted
ENDED_FOR = 5 * 60.0  # an ended session (the reporter rests it at SessionEnd) is deleted after this long
TEMP_FOR = 3600.0  # a reporter's temporary file this old was left by a killed hook, and is deleted
FUTURE_SLACK = 10 * 60.0  # an event further in the future than this can't be trusted
USAGE_OLD_AFTER = 6 * 3600.0  # usage data older than this is dimmed
MAX_FILE_BYTES = 64 * 1024  # the reporter's files are a few hundred bytes

_PROJECT = re.compile(r"[A-Za-z0-9._-]{0,20}")
_WINDOWS = ("five_hour", "seven_day")
_WANTS_OWNER = (YOUR_TURN, NEEDS_YOU, QUESTION, ERROR, LIMIT)  # sessions waiting for the owner, for the badge
_WORKING_SCREENS = (*WORKING_ACTIVITIES, AT_WORK)  # changes among these wait for Steady's dwell
# O_NOFOLLOW refuses symlinks; O_NONBLOCK keeps a pipe from blocking the open (fstat then rejects it).
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@dataclass(frozen=True)
class Session:
    """One session file as read: its key (the file stem) and the fields the reporter wrote."""

    key: str
    activity: str
    project: str
    at: float  # when the event that set the activity happened
    prev: str | None  # the activity before OOPS
    seen: float | None  # the session's last status-line run; None: never (an unwatched run)


def load(runtime: Path, now: float) -> tuple[list[Session], dict[str, object] | None]:
    """Read the session files (sorted by key) and ``usage.json`` in ``runtime``, and tidy up.

    Malformed files, other schema versions, symlinks and anything that isn't a regular file are skipped, and a
    symlinked sessions folder isn't read. Deleted: session files whose event (or mtime, when they can't be read) is
    more than 24 h before or after ``now``, sessions ended more than ENDED_FOR ago, and temporary files a killed hook
    or status line left (older than TEMP_FOR), here and in ``sessions``; symlinks and non-regular files never are.
    Session files are deleted only while no hook holds the lock, else next time. The usage comes back as
    ``{"v", "at", "five_hour"?, "seven_day"?}`` with only well-formed windows, each ``{"used", "resets_at"}``.
    """
    _sweep_temporaries(runtime, now)
    return _load_sessions(runtime / "sessions", now), _load_usage(runtime / "usage.json")


def decide(sessions: Iterable[Session], usage: Mapping[str, object] | None, now: float) -> Screen:
    """The Screen the clock should show at ``now`` (see the module docstring for the rules)."""
    counted = [(s, _effective(s, now)) for s in sessions if s.seen is not None]
    counted.sort(key=lambda pair: (pair[0].at, pair[0].key), reverse=True)  # newest first, ties broken by key
    five_hour, seven_day = (_row(usage, name, now) for name in _WINDOWS)
    chosen = _choose([activity for _, activity in counted])
    if chosen is None:
        return Screen(RESTING, five_hour=five_hour, seven_day=seven_day)
    session, activity = counted[chosen]
    working = sum(1 for _, other in counted if other in WORKING_ACTIVITIES)
    if activity not in ALERTS and working >= TEAM_FROM:
        waiting = sum(1 for _, other in counted if other in _WANTS_OWNER)
        return Screen(AT_WORK, "", waiting, five_hour, seven_day, team=working)
    waiting = sum(1 for i, (_, other) in enumerate(counted) if i != chosen and other in _WANTS_OWNER)
    return Screen(activity, session.project, waiting, five_hour, seven_day)


class Steady:
    """Decides when the clock may move on from the Screen it shows.

    Call ``pick`` with the desired Screen on every poll; it returns the Screen to show. A working activity, or the
    team screen (AT WORK), replaces another of them only once the shown one has been up for ``min_dwell`` seconds,
    and until then the shown Screen stays exactly as it is. Every other change shows at once: to or from an alert,
    YOUR TURN, ERROR, LIMIT, READY or RESTING, and any change that keeps the activity (usage rows, waiting, project,
    the team's count). ``now`` may come from any clock that moves forward; if it goes back, the wait ends rather than
    growing.
    """

    def __init__(self, min_dwell: float = 3.0) -> None:
        self.min_dwell = min_dwell
        self._shown: Screen | None = None
        self._since = 0.0  # when the shown activity went up

    def pick(self, desired: Screen, now: float) -> Screen:
        shown = self._shown
        if shown is None or desired.activity != shown.activity:
            if shown is not None and self._holds(shown.activity, desired.activity, now):
                return shown
            self._since = now
        self._shown = desired
        return desired

    def _holds(self, shown: str, desired: str, now: float) -> bool:
        both_working = shown in _WORKING_SCREENS and desired in _WORKING_SCREENS
        return both_working and 0 <= now - self._since < self.min_dwell


def _effective(session: Session, now: float) -> str:
    """What ``session`` is doing at ``now``, after aging."""
    age = now - session.at
    activity = session.activity
    if age < -FUTURE_SLACK:
        return RESTING
    if activity in ALERTS:
        if age < ALERT_FOR:
            return activity
        return YOUR_TURN if age < YOUR_TURN_UNTIL else RESTING
    if activity == OOPS:
        if age < OOPS_FOR:
            return OOPS
        prev = session.prev
        activity = THINKING if prev is None or prev == OOPS or prev in ALERTS else prev
    return activity if age < QUIET_AFTER else RESTING


def _choose(activities: list[str]) -> int | None:
    """Index of the activity to show in a newest-first list, or None when everything rests."""
    for alert in ALERTS:
        if alert in activities:
            return activities.index(alert)
    return next((i for i, activity in enumerate(activities) if activity != RESTING), None)


def _row(usage: Mapping[str, object] | None, name: str, now: float) -> Row:
    window = None if usage is None else _window(usage, name)
    if usage is None or window is None:
        return Row(None, "")
    used, resets_at = window
    if resets_at <= now:
        return Row(0, "", dim=True)
    at = _number(usage.get("at"))
    old = at is None or now - at > USAGE_OLD_AFTER
    return Row(min(100, max(0, round(used))), coarse_left(resets_at - now), dim=old)


def _window(usage: Mapping[str, object], name: str) -> tuple[float, float] | None:
    """(% used, resets_at) of a well-formed window, else None."""
    window = usage.get(name)
    if not isinstance(window, Mapping):
        return None
    used, resets_at = _number(window.get("used")), _number(window.get("resets_at"))
    if used is None or resets_at is None:
        return None
    return used, resets_at


def _load_sessions(folder: Path, now: float) -> list[Session]:
    try:
        dir_fd = os.open(folder, _DIR_FLAGS)
    except OSError:
        return []
    sessions: list[Session] = []
    doomed: list[str] = []
    try:
        with os.scandir(dir_fd) as entries:
            for entry in entries:
                name = entry.name
                if _is_temporary(name):
                    if _old_temporary(name, dir_fd, now):
                        doomed.append(name)
                    continue
                if name.startswith(".") or not name.endswith(".json"):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue  # symlinks, folders, pipes: not the reporter's, never read or deleted
                session = _parse_session(name.removesuffix(".json"), _read(name, dir_fd))
                if _expired(session, info.st_mtime, now):
                    doomed.append(name)
                elif session is not None:
                    sessions.append(session)
        if doomed:
            _delete(dir_fd, doomed, now)
    finally:
        os.close(dir_fd)
    return sorted(sessions, key=lambda s: s.key)


def _expired(session: Session | None, mtime: float, now: float) -> bool:
    """A file to delete: its event (or mtime, when it can't be read) is over a day old or a day ahead, or its
    session has ended."""
    if session is None:
        return abs(now - mtime) > STALE_AFTER
    age = now - session.at
    return age < -STALE_AFTER or age > (ENDED_FOR if session.activity == RESTING else STALE_AFTER)


def _is_temporary(name: str) -> bool:
    return name.startswith(".") and name.endswith(".tmp")  # how the reporter names a file it is writing


def _old_temporary(name: str, dir_fd: int, now: float) -> bool:
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and now - info.st_mtime > TEMP_FOR


def _sweep_temporaries(folder: Path, now: float) -> None:
    """Delete the temporary files a killed status line left beside usage.json."""
    try:
        dir_fd = os.open(folder, _DIR_FLAGS)
    except OSError:
        return
    try:
        with os.scandir(dir_fd) as entries:
            old = [e.name for e in entries if _is_temporary(e.name) and _old_temporary(e.name, dir_fd, now)]
        for name in old:
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)


def _delete(dir_fd: int, names: list[str], now: float) -> None:
    """Delete files judged stale, holding the reporter's lock and judging each again: a hook may have written a new
    event since it was read. While a hook holds the lock, nothing is deleted: the screen mustn't wait for it."""
    try:
        fcntl.flock(dir_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return  # next time
    for name in names:
        if _is_temporary(name):
            still = _old_temporary(name, dir_fd, now)
        else:
            try:
                info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except OSError:
                continue
            session = _parse_session(name.removesuffix(".json"), _read(name, dir_fd))
            still = stat.S_ISREG(info.st_mode) and _expired(session, info.st_mtime, now)
        if still:
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=dir_fd)


def _load_usage(path: Path) -> dict[str, object] | None:
    data = _parse(_read(path))
    at = None if data is None else _number(data.get("at"))
    if data is None or at is None:
        return None
    usage: dict[str, object] = {"v": SCHEMA, "at": at}
    for name in _WINDOWS:
        window = _window(data, name)
        if window is not None:
            usage[name] = {"used": window[0], "resets_at": window[1]}
    return usage


def _read(path: str | Path, dir_fd: int | None = None) -> bytes | None:
    """The bytes of a regular file, or None: missing, a symlink, not a regular file, unreadable or too big."""
    try:
        fd = os.open(path, _READ_FLAGS, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            data = file.read(MAX_FILE_BYTES + 1)
    except OSError:
        return None
    return data if len(data) <= MAX_FILE_BYTES else None


def _parse(raw: bytes | None) -> dict[str, object] | None:
    """The JSON object in ``raw`` if it is one with this schema's ``v``."""
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    version = data.get("v")
    if type(version) is not int or version != SCHEMA:
        return None
    return data


def _parse_session(key: str, raw: bytes | None) -> Session | None:
    data = _parse(raw)
    if data is None:
        return None
    project, raw_prev, raw_seen = data.get("project"), data.get("prev"), data.get("seen")
    activity, prev = _activity(data.get("activity")), _activity(raw_prev)
    at, seen = _number(data.get("at")), _number(raw_seen)
    if (
        activity is None
        or not isinstance(project, str)
        or not _PROJECT.fullmatch(project)
        or at is None
        or (raw_prev is not None and prev is None)
        or (raw_seen is not None and seen is None)
    ):
        return None
    return Session(key, activity, project, at, prev, seen)


def _activity(value: object) -> str | None:
    """``value`` if it names an activity, else None."""
    return value if isinstance(value, str) and value in ALL_ACTIVITIES else None


def _number(value: object) -> float | None:
    """A finite JSON number as a float; None for anything else, booleans included."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None
