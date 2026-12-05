"""Shared vocabulary: the activities, the files the reporter writes, and the Screen the clock shows.

The reporter (``report.py``) must stay standard-library only and must not import this module's users; it imports only
this module, which itself imports only the standard library.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

SCHEMA = 1

# Working activities: what Claude is doing right now.
THINKING = "THINKING"
READING = "READING"
SEARCHING = "SEARCHING"
WRITING = "WRITING"
EDITING = "EDITING"
RUNNING = "RUNNING"
TESTING = "TESTING"
CHECKING = "CHECKING"
BUILDING = "BUILDING"
INSTALLING = "INSTALLING"
REVIEWING = "REVIEWING"
COMMITTING = "COMMITTING"
PUSHING = "PUSHING"
BROWSING = "BROWSING"
DELEGATING = "DELEGATING"
PLANNING = "PLANNING"
WORKING = "WORKING"
TIDYING = "TIDYING"
OOPS = "OOPS"

# Moments that want the owner, most urgent first.
NEEDS_YOU = "NEEDS YOU"
QUESTION = "QUESTION"
YOUR_TURN = "YOUR TURN"
ERROR = "ERROR"
LIMIT = "LIMIT"

# Quiet states.
READY = "READY"
RESTING = "RESTING"

WORKING_ACTIVITIES = (
    THINKING,
    READING,
    SEARCHING,
    WRITING,
    EDITING,
    RUNNING,
    TESTING,
    CHECKING,
    BUILDING,
    INSTALLING,
    REVIEWING,
    COMMITTING,
    PUSHING,
    BROWSING,
    DELEGATING,
    PLANNING,
    WORKING,
    TIDYING,
    OOPS,
)
ALERTS = (NEEDS_YOU, QUESTION)
ALL_ACTIVITIES = (*WORKING_ACTIVITIES, NEEDS_YOU, QUESTION, YOUR_TURN, ERROR, LIMIT, READY, RESTING)

# The team screen: shown instead of one session when this many sessions are working at once. It is a screen of its
# own, not an activity: the reporter never writes it, so it is not in ALL_ACTIVITIES.
AT_WORK = "AT WORK"
TEAM_FROM = 3


RUN_USER = Path("/run/user")


def runtime_dir() -> Path:
    """Where the reporter and the service meet: $DESKCLOCK_RUNTIME_DIR, else $XDG_RUNTIME_DIR/deskclock, else
    /run/user/<uid>/deskclock (where systemd puts $XDG_RUNTIME_DIR: Claude Code may run without it, as over some ssh
    logins, while the service has it), else ~/.cache/deskclock/run. The directory is owner-only (0700)."""
    explicit = os.environ.get("DESKCLOCK_RUNTIME_DIR")
    if explicit:
        return Path(explicit)
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg) / "deskclock"
    mine = RUN_USER / str(os.getuid())
    if mine.is_dir() and mine.stat().st_uid == os.getuid():
        return mine / "deskclock"
    return Path.home() / ".cache" / "deskclock" / "run"


def sessions_dir() -> Path:
    return runtime_dir() / "sessions"


def usage_path() -> Path:
    return runtime_dir() / "usage.json"


# File formats (JSON, written atomically by the reporter, mode 0600):
#
# sessions/<sha256(session_id)[:16]>.json
#   {"v": 1,
#    "activity": one of ALL_ACTIVITIES,
#    "project": "<cwd basename, [A-Za-z0-9._-], at most 20 chars>",
#    "at": <unix seconds float: time of the event that set this activity>,
#    "prev": <activity before OOPS (or to resume after an automatic compaction), or null>,
#    "seen": <unix seconds float of the last status-line run for this session, or null>,
#    "alert_by": <while an alert is up: "" when the session raised it, else a 16-hex key for the helper agent>,
#    "alert_call": <while an alert is up: the tool call it waits on, or null>,
#    "done_call": <the tool call that finished last, or null>,
#    "usage_key": <16-hex key for the usage windows its status line last reported, or null>,
#    "reply_key": <16-hex key for the reply they came with, or null>}
#   A tool call is [<16-hex key for agent and tool>, <16-hex key for agent, tool and input>,
#   <16-hex key for its tool_use_id, or null>].
#   The keys are hashes keyed by the session id, which is never written. SessionEnd rests the session (RESTING)
#   and the service deletes it a few minutes later.
#
# usage.json
#   {"v": 1, "at": <unix seconds float>,
#    "five_hour": {"used": <float 0-100>, "resets_at": <int unix seconds>}   (key absent when unknown)
#    "seven_day": {"used": <float 0-100>, "resets_at": <int unix seconds>}}  (key absent when unknown)


@dataclass(frozen=True)
class Row:
    """One usage limit as drawn: whole-number % used, the coarse countdown ("50M", "4H", "5D"), and how it looks."""

    used: int | None  # None: never seen ("--")
    left: str  # "" when unknown
    dim: bool = False  # the data is old, or the reset time has passed


@dataclass(frozen=True)
class Screen:
    """Everything one picture on the clock depends on. Two equal Screens render to the same bytes."""

    activity: str
    project: str = ""
    waiting: int = 0  # other interactive sessions waiting for the owner: YOUR TURN, ERROR, LIMIT or an alert
    five_hour: Row = Row(None, "")
    seven_day: Row = Row(None, "")
    team: int = 0  # on the team screen: how many sessions are working; 0 on every other screen


def coarse_left(seconds: float) -> str:
    """Time until a reset, rounded down to a coarse step: days, hours under two days, and under an hour 50M, 40M, ...
    10M, 5M, 1M. Each step is a new picture to send, so there are only a few of them in the last hour."""
    if seconds <= 0:
        return "0M"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes // 10 * 10}M" if minutes >= 10 else ("5M" if minutes >= 5 else "1M")
    hours = int(seconds // 3600)
    if hours < 48:
        return f"{hours}H"
    return f"{int(seconds // 86400)}D"
