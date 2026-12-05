"""State: what the clock should show, from the reporter's files. Driven by a fake clock and fake files."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from deskclock.model import (
    ALERTS,
    AT_WORK,
    EDITING,
    ERROR,
    LIMIT,
    NEEDS_YOU,
    OOPS,
    QUESTION,
    READING,
    READY,
    RESTING,
    SEARCHING,
    THINKING,
    WORKING_ACTIVITIES,
    WRITING,
    YOUR_TURN,
    Row,
    Screen,
)
from deskclock.state import Session, Steady, decide, load

NOW = 1_800_000_000.0
MIN = 60.0
HOUR = 60 * MIN
DAY = 24 * HOUR
EPS = 0.1  # "just under" and "just over" a threshold

NO_ROW = Row(None, "")
STEADY_WORKING = tuple(a for a in WORKING_ACTIVITIES if a != OOPS)
NOT_WORKING = (*ALERTS, YOUR_TURN, ERROR, LIMIT, READY, RESTING)


def session(
    key: str = "a",
    activity: str = READING,
    *,
    age: float = 0.0,
    project: str = "proj",
    prev: str | None = None,
    seen: float | None = NOW,
) -> Session:
    return Session(key=key, activity=activity, project=project, at=NOW - age, prev=prev, seen=seen)


def decide_now(*sessions: Session, usage: dict[str, Any] | None = None) -> Screen:
    return decide(list(sessions), usage, NOW)


def usage_data(*, age: float = 0.0, **windows: tuple[float, float]) -> dict[str, Any]:
    """usage.json written ``age`` seconds ago; each window is (% used, seconds until it resets)."""
    data: dict[str, Any] = {"v": 1, "at": NOW - age}
    for name, (used, left) in windows.items():
        data[name] = {"used": used, "resets_at": NOW + left}
    return data


# Aging: what a session is doing at a given time.


@pytest.mark.parametrize("alert", ALERTS)
@pytest.mark.parametrize(
    ("age", "expected"),
    [
        (0.0, None),  # None: the alert itself
        (30 * MIN - EPS, None),
        (30 * MIN, YOUR_TURN),
        (30 * MIN + EPS, YOUR_TURN),
        (2 * HOUR - EPS, YOUR_TURN),
        (2 * HOUR, RESTING),
        (2 * HOUR + EPS, RESTING),
    ],
)
def test_an_alert_becomes_your_turn_after_30_minutes_and_rests_after_2_hours(
    alert: str, age: float, expected: str | None
) -> None:
    assert decide_now(session(activity=alert, age=age)).activity == (expected or alert)


@pytest.mark.parametrize(
    ("age", "expected"),
    [
        (0.0, OOPS),
        (3 - EPS, OOPS),
        (3.0, WRITING),
        (3 + EPS, WRITING),
        (30 * MIN - EPS, WRITING),
        (30 * MIN, RESTING),
        (30 * MIN + EPS, RESTING),
    ],
)
def test_oops_shows_for_3_seconds_then_the_activity_before_it(age: float, expected: str) -> None:
    assert decide_now(session(activity=OOPS, prev=WRITING, age=age)).activity == expected


@pytest.mark.parametrize("prev", [YOUR_TURN, READY, ERROR, LIMIT])
def test_oops_returns_to_a_quiet_activity_before_it(prev: str) -> None:
    assert decide_now(session(activity=OOPS, prev=prev, age=3 + EPS)).activity == prev


@pytest.mark.parametrize("prev", [None, OOPS, *ALERTS])
def test_oops_falls_back_to_thinking_without_an_activity_to_return_to(prev: str | None) -> None:
    # An alert before OOPS was cleared by the OOPS event (the spec's "alerts clear on the next event"), so it must
    # not come back for half an hour after a tool the owner approved has failed.
    assert decide_now(session(activity=OOPS, prev=prev, age=3 + EPS)).activity == THINKING


@pytest.mark.parametrize("prev", [None, OOPS])
def test_the_thinking_after_oops_rests_after_30_minutes(prev: str | None) -> None:
    assert decide_now(session(activity=OOPS, prev=prev, age=30 * MIN - EPS)).activity == THINKING
    assert decide_now(session(activity=OOPS, prev=prev, age=30 * MIN + EPS)).activity == RESTING


@pytest.mark.parametrize("activity", [*STEADY_WORKING, YOUR_TURN, READY, ERROR, LIMIT])
@pytest.mark.parametrize(
    ("age", "rests"), [(0.0, False), (30 * MIN - EPS, False), (30 * MIN, True), (30 * MIN + EPS, True)]
)
def test_every_other_activity_rests_after_30_minutes(activity: str, age: float, rests: bool) -> None:
    assert decide_now(session(activity=activity, age=age)).activity == (RESTING if rests else activity)


def test_a_resting_session_stays_resting() -> None:
    assert decide_now(session(activity=RESTING)).activity == RESTING


def test_an_event_from_the_future_counts_as_fresh() -> None:
    assert decide_now(session(activity=NEEDS_YOU, age=-5 * MIN)).activity == NEEDS_YOU


# Choosing the session to show.


def test_one_session_is_shown_with_its_project() -> None:
    assert decide_now(session(activity=WRITING, project="blog")) == Screen(WRITING, "blog", 0, NO_ROW, NO_ROW)


@pytest.mark.parametrize("alert", ALERTS)
def test_an_alert_beats_a_newer_working_session(alert: str) -> None:
    screen = decide_now(session("a", READING, age=1, project="busy"), session("b", alert, age=10 * MIN, project="asks"))
    assert (screen.activity, screen.project, screen.waiting) == (alert, "asks", 0)


def test_needs_you_beats_a_newer_question() -> None:
    screen = decide_now(
        session("a", QUESTION, age=1, project="ask"),
        session("b", NEEDS_YOU, age=5 * MIN, project="perm"),
    )
    assert (screen.activity, screen.project, screen.waiting) == (NEEDS_YOU, "perm", 1)


@pytest.mark.parametrize("alert", ALERTS)
def test_the_newest_alert_is_shown_first(alert: str) -> None:
    screen = decide_now(
        session("a", alert, age=5 * MIN, project="old"),
        session("b", alert, age=1 * MIN, project="new"),
        session("c", alert, age=3 * MIN, project="mid"),
    )
    assert (screen.activity, screen.project, screen.waiting) == (alert, "new", 2)


def test_an_alert_older_than_30_minutes_no_longer_wins() -> None:
    screen = decide_now(
        session("a", NEEDS_YOU, age=31 * MIN, project="old"),
        session("b", READING, age=20 * MIN, project="busy"),
    )
    assert (screen.activity, screen.project, screen.waiting) == (READING, "busy", 1)


def test_otherwise_the_session_with_the_newest_event_is_shown() -> None:
    screen = decide_now(
        session("a", READING, age=10, project="one"),
        session("b", WRITING, age=5, project="two"),
        session("c", YOUR_TURN, age=20, project="three"),
    )
    assert (screen.activity, screen.project, screen.waiting) == (WRITING, "two", 1)


def test_the_newest_session_that_is_not_resting_is_shown() -> None:
    # b's event is newer, but b has been silent for 31 min; a's alert is 1 h old, which is YOUR TURN until 2 h.
    screen = decide_now(
        session("a", QUESTION, age=1 * HOUR, project="asked"),
        session("b", READING, age=31 * MIN, project="idle"),
    )
    assert (screen.activity, screen.project) == (YOUR_TURN, "asked")


def test_resting_with_an_empty_project_when_every_session_rests() -> None:
    screen = decide_now(session("a", READING, age=31 * MIN), session("b", NEEDS_YOU, age=3 * HOUR))
    assert screen == Screen(RESTING, "", 0, NO_ROW, NO_ROW)


def test_resting_without_sessions() -> None:
    assert decide([], None, NOW) == Screen(RESTING, "", 0, NO_ROW, NO_ROW)


def test_sessions_with_the_same_time_give_the_same_screen_in_any_order() -> None:
    one, two = session("a", READING, age=5, project="one"), session("b", WRITING, age=5, project="two")
    assert decide([one, two], None, NOW) == decide([two, one], None, NOW)


# Unwatched runs: only sessions whose status line has run count.


def test_an_unseen_session_is_ignored() -> None:
    screen = decide_now(
        session("a", READING, age=1, project="headless", seen=None),
        session("b", WRITING, age=10, project="window"),
    )
    assert (screen.activity, screen.project) == (WRITING, "window")


def test_an_unseen_alert_does_not_win() -> None:
    screen = decide_now(
        session("a", NEEDS_YOU, age=1, project="headless", seen=None),
        session("b", READING, age=10, project="window"),
    )
    assert (screen.activity, screen.project, screen.waiting) == (READING, "window", 0)


def test_only_unseen_sessions_show_resting() -> None:
    assert decide_now(session("a", NEEDS_YOU, seen=None), session("b", WRITING, seen=None)) == Screen(RESTING)


# The waiting badge.


def test_waiting_counts_the_other_sessions_that_want_the_owner() -> None:
    screen = decide_now(
        session("shown", READING, age=1, project="busy"),
        session("turn", YOUR_TURN, age=5 * MIN),
        session("aged", QUESTION, age=45 * MIN),  # YOUR TURN by now
        session("work", WRITING, age=2 * MIN),
        session("rest", YOUR_TURN, age=31 * MIN),  # RESTING by now
        session("ghost", YOUR_TURN, age=1 * MIN, seen=None),  # unwatched
    )
    assert (screen.project, screen.waiting) == ("busy", 2)


def test_waiting_counts_other_alerts_too() -> None:
    screen = decide_now(
        session("a", NEEDS_YOU, age=1, project="perm"),
        session("b", QUESTION, age=2),
        session("c", NEEDS_YOU, age=3),
        session("d", YOUR_TURN, age=4),
    )
    assert (screen.project, screen.waiting) == ("perm", 3)


def test_the_shown_session_is_not_counted_as_waiting() -> None:
    assert decide_now(session("a", YOUR_TURN)).waiting == 0


# Many sessions at once: the team screen.


def test_three_working_sessions_make_the_team_screen() -> None:
    screen = decide_now(
        session("a", READING, age=1, project="one"),
        session("b", EDITING, age=2, project="two"),
        session("c", THINKING, age=3, project="three"),
        session("d", YOUR_TURN, age=4, project="four"),
    )
    assert screen == Screen(AT_WORK, "", 1, NO_ROW, NO_ROW, team=3)


def test_the_team_screen_carries_the_usage_rows() -> None:
    usage = usage_data(five_hour=(96, 2 * HOUR + 30), seven_day=(50, 5 * DAY + 30))
    screen = decide_now(*(session(k, READING, age=i) for i, k in enumerate("abcde")), usage=usage)
    assert (screen.activity, screen.team, screen.five_hour, screen.seven_day) == (
        AT_WORK,
        5,
        Row(96, "2H"),
        Row(50, "5D"),
    )


def test_two_working_sessions_show_the_newest() -> None:
    screen = decide_now(session("a", READING, age=1, project="one"), session("b", EDITING, age=2, project="two"))
    assert (screen.activity, screen.project, screen.team) == (READING, "one", 0)


@pytest.mark.parametrize("alert", ALERTS)
def test_an_alert_beats_the_team(alert: str) -> None:
    screen = decide_now(
        *(session(k, READING, age=i) for i, k in enumerate("abc")),
        session("x", alert, age=10, project="asks"),
    )
    assert (screen.activity, screen.project, screen.team) == (alert, "asks", 0)


@pytest.mark.parametrize("stopped", [ERROR, LIMIT])
def test_a_stopped_session_shows_in_the_team_badge(stopped: str) -> None:
    screen = decide_now(
        *(session(k, READING, age=(4 + i) * MIN) for i, k in enumerate("abc")),
        session("x", stopped, age=1, project="broke"),
    )
    assert (screen.activity, screen.team, screen.waiting) == (AT_WORK, 3, 1)


@pytest.mark.parametrize("stopped", [ERROR, LIMIT])
def test_a_stopped_session_counts_as_waiting_beside_one_session(stopped: str) -> None:
    screen = decide_now(session("a", READING, age=1, project="one"), session("x", stopped, age=5 * MIN))
    assert (screen.activity, screen.project, screen.waiting) == (READING, "one", 1)


@pytest.mark.parametrize("age", [1.0, 5.0])  # OOPS itself, then the activity before it
def test_a_session_that_just_failed_a_tool_call_stays_in_the_team(age: float) -> None:
    screen = decide_now(
        session("a", READING, age=1),
        session("b", EDITING, age=2),
        session("c", OOPS, age=age, prev=WRITING),
    )
    assert (screen.activity, screen.team) == (AT_WORK, 3)


def test_unwatched_sessions_do_not_join_the_team() -> None:
    screen = decide_now(
        session("a", READING, age=1, project="one"),
        session("b", EDITING, age=2),
        session("c", WRITING, age=3, seen=None),
    )
    assert (screen.activity, screen.project) == (READING, "one")


def test_resting_sessions_do_not_join_the_team() -> None:
    screen = decide_now(
        session("a", READING, age=1, project="one"),
        session("b", EDITING, age=2),
        session("c", WRITING, age=31 * MIN),
    )
    assert (screen.activity, screen.project) == (READING, "one")


# Usage rows.


def test_no_usage_shows_dashes() -> None:
    screen = decide_now(session())
    assert (screen.five_hour, screen.seven_day) == (NO_ROW, NO_ROW)


def test_usage_rows_show_whole_percents_and_coarse_countdowns() -> None:
    usage = usage_data(age=10 * MIN, five_hour=(42.6, 2 * HOUR + 10 * MIN), seven_day=(15.2, 5 * DAY + HOUR))
    screen = decide_now(session(), usage=usage)
    assert (screen.five_hour, screen.seven_day) == (Row(43, "2H"), Row(15, "5D"))


@pytest.mark.parametrize(("used", "shown"), [(-3.0, 0), (0.4, 0), (99.6, 100), (104.2, 100)])
def test_used_is_clamped_to_0_to_100(used: float, shown: int) -> None:
    assert decide_now(session(), usage=usage_data(five_hour=(used, HOUR))).five_hour.used == shown


@pytest.mark.parametrize("left", [0.0, -EPS, -3 * HOUR])
def test_a_reset_that_has_passed_shows_0_dimmed(left: float) -> None:
    assert decide_now(session(), usage=usage_data(five_hour=(87.0, left))).five_hour == Row(0, "", dim=True)


@pytest.mark.parametrize(("age", "dim"), [(6 * HOUR - EPS, False), (6 * HOUR, False), (6 * HOUR + EPS, True)])
def test_usage_older_than_6_hours_is_dimmed(age: float, dim: bool) -> None:
    usage = usage_data(age=age, five_hour=(43.0, 30 * MIN), seven_day=(15.0, 3 * DAY))
    screen = decide_now(session(), usage=usage)
    assert (screen.five_hour, screen.seven_day) == (Row(43, "30M", dim), Row(15, "3D", dim))


def test_a_missing_window_shows_dashes() -> None:
    screen = decide_now(session(), usage=usage_data(five_hour=(43.0, HOUR)))
    assert (screen.five_hour, screen.seven_day) == (Row(43, "1H"), NO_ROW)
    screen = decide_now(session(), usage=usage_data(seven_day=(15.0, 2 * DAY)))
    assert (screen.five_hour, screen.seven_day) == (NO_ROW, Row(15, "2D"))


@pytest.mark.parametrize("window", ["43%", None, [], {"used": "lots", "resets_at": NOW + HOUR}, {"used": 43.0}])
def test_a_malformed_window_shows_dashes(window: object) -> None:
    usage = usage_data(seven_day=(15.0, 2 * DAY))
    usage["five_hour"] = window
    screen = decide_now(session(), usage=usage)
    assert (screen.five_hour, screen.seven_day) == (NO_ROW, Row(15, "2D"))


def test_usage_rows_show_while_resting_too() -> None:
    screen = decide([], usage_data(five_hour=(43.0, HOUR)), NOW)
    assert (screen.activity, screen.five_hour) == (RESTING, Row(43, "1H"))


# Loading the reporter's files.


def write(path: Path, content: str | bytes, *, mtime_age: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    os.utime(path, (NOW - mtime_age, NOW - mtime_age))
    return path


def session_json(**fields: Any) -> str:
    data: dict[str, Any] = {"v": 1, "activity": READING, "project": "blog", "at": NOW - 10, "prev": None, "seen": NOW}
    data.update(fields)
    return json.dumps(data)


def session_file(runtime: Path, key: str = "abc", *, mtime_age: float = 0.0, **fields: Any) -> Path:
    return write(runtime / "sessions" / f"{key}.json", session_json(**fields), mtime_age=mtime_age)


def keys(sessions: list[Session]) -> list[str]:
    return [s.key for s in sessions]


@pytest.fixture
def runtime(tmp_path: Path) -> Path:
    folder = tmp_path / "run"
    folder.mkdir()
    return folder


def without(key: str) -> str:
    data = json.loads(session_json())
    del data[key]
    return json.dumps(data)


MALFORMED_SESSIONS = {
    "empty": "",
    "not json": "{not json",
    "binary": b"\xff\xfe\x00\x81",
    "a list": "[]",
    "too deep": "[" * 100_000,
    "too big": session_json() + " " * 70_000,
    "v 2": session_json(v=2),
    "v true": session_json(v=True),
    "v 1.0": session_json(v=1.0),
    "v string": session_json(v="1"),
    "no v": without("v"),
    "no activity": without("activity"),
    "unknown activity": session_json(activity="DANCING"),
    "activity not a string": session_json(activity=3),
    "no project": without("project"),
    "project too long": session_json(project="a" * 21),
    "project with a space": session_json(project="my project"),
    "project with a slash": session_json(project="../etc"),
    "project not a string": session_json(project=None),
    "no at": without("at"),
    "at a string": session_json(at=str(NOW)),
    "at a boolean": session_json(at=True),
    "at NaN": session_json(at=float("nan")),
    "at infinite": session_json(at=float("inf")),
    "at too big for a float": session_json(at=10**400),
    "seen a string": session_json(seen="yes"),
    "seen NaN": session_json(seen=float("nan")),
    "prev unknown": session_json(prev="DANCING"),
    "prev a number": session_json(prev=1),
}


def test_load_with_nothing_there(tmp_path: Path, runtime: Path) -> None:
    assert load(tmp_path / "missing", NOW) == ([], None)
    assert load(runtime, NOW) == ([], None)
    (runtime / "sessions").mkdir()
    assert load(runtime, NOW) == ([], None)


def test_load_reads_session_files_sorted_by_key(runtime: Path) -> None:
    session_file(runtime, "b2", activity=OOPS, prev=WRITING, project="", at=NOW - 2, seen=None)
    session_file(runtime, "a1", activity=NEEDS_YOU, project="blog.v2_x-y", at=int(NOW - 30), seen=NOW - 20)
    sessions, usage = load(runtime, NOW)
    assert sessions == [
        Session(key="a1", activity=NEEDS_YOU, project="blog.v2_x-y", at=NOW - 30, prev=None, seen=NOW - 20),
        Session(key="b2", activity=OOPS, project="", at=NOW - 2, prev=WRITING, seen=None),
    ]
    assert usage is None


def test_load_treats_missing_prev_and_seen_as_null(runtime: Path) -> None:
    write(runtime / "sessions" / "a.json", json.dumps({"v": 1, "activity": READY, "project": "p", "at": NOW}))
    assert load(runtime, NOW)[0] == [Session("a", READY, "p", NOW, None, None)]


def test_load_reads_only_json_files_that_are_not_hidden(runtime: Path) -> None:
    session_file(runtime, "abc")
    write(runtime / "sessions" / "notes.txt", session_json())
    write(runtime / "sessions" / ".abc.json", session_json())
    write(runtime / "sessions" / "abc.json.tmp", session_json())
    assert keys(load(runtime, NOW)[0]) == ["abc"]


@pytest.mark.parametrize("content", MALFORMED_SESSIONS.values(), ids=MALFORMED_SESSIONS.keys())
def test_a_malformed_session_file_is_skipped_and_kept_while_fresh(runtime: Path, content: str | bytes) -> None:
    bad = write(runtime / "sessions" / "bad.json", content)
    session_file(runtime, "good")
    assert keys(load(runtime, NOW)[0]) == ["good"]
    assert bad.exists()


@pytest.mark.parametrize(("age", "kept"), [(DAY - 1, True), (DAY + 1, False)])
def test_a_session_file_whose_event_is_older_than_a_day_is_deleted(runtime: Path, age: float, kept: bool) -> None:
    path = session_file(runtime, "old", at=NOW - age)
    session_file(runtime, "new")
    assert keys(load(runtime, NOW)[0]) == (["new", "old"] if kept else ["new"])
    assert path.exists() is kept


def test_the_event_time_not_the_mtime_decides_for_a_readable_file(runtime: Path) -> None:
    fresh_event = session_file(runtime, "fresh", at=NOW - 60, mtime_age=3 * DAY)
    old_event = session_file(runtime, "old", at=NOW - 2 * DAY, mtime_age=0)
    assert keys(load(runtime, NOW)[0]) == ["fresh"]
    assert fresh_event.exists()
    assert not old_event.exists()


@pytest.mark.parametrize(("mtime_age", "kept"), [(DAY - 1, True), (DAY + 1, False)])
@pytest.mark.parametrize("content", ["{not json", session_json(v=2, at=NOW)], ids=["not json", "v 2 with a fresh at"])
def test_an_unreadable_session_file_is_deleted_by_its_mtime(
    runtime: Path, content: str, mtime_age: float, kept: bool
) -> None:
    path = write(runtime / "sessions" / "bad.json", content, mtime_age=mtime_age)
    assert load(runtime, NOW)[0] == []
    assert path.exists() is kept


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_a_session_file_that_cannot_be_opened_is_skipped_then_deleted_by_its_mtime(runtime: Path) -> None:
    fresh = session_file(runtime, "fresh")
    old = session_file(runtime, "old", mtime_age=DAY + 1)
    for path in (fresh, old):
        path.chmod(0)
    assert load(runtime, NOW)[0] == []
    assert fresh.exists()
    assert not old.exists()


def test_symlinked_session_files_are_skipped_and_never_deleted(tmp_path: Path, runtime: Path) -> None:
    fresh_target = write(tmp_path / "elsewhere" / "fresh.json", session_json())
    stale_target = write(tmp_path / "elsewhere" / "stale.json", session_json(at=NOW - 2 * DAY), mtime_age=2 * DAY)
    (runtime / "sessions").mkdir()
    fresh_link = runtime / "sessions" / "fresh.json"
    stale_link = runtime / "sessions" / "stale.json"
    fresh_link.symlink_to(fresh_target)
    stale_link.symlink_to(stale_target)
    os.utime(stale_link, (NOW - 2 * DAY, NOW - 2 * DAY), follow_symlinks=False)
    assert load(runtime, NOW)[0] == []
    assert fresh_link.is_symlink()
    assert stale_link.is_symlink()
    assert stale_target.exists()


def test_a_symlinked_sessions_folder_is_not_read(tmp_path: Path, runtime: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    session_file(elsewhere, "fresh")
    stale = session_file(elsewhere, "stale", at=NOW - 2 * DAY, mtime_age=2 * DAY)
    (runtime / "sessions").symlink_to(elsewhere / "sessions")
    assert load(runtime, NOW)[0] == []
    assert stale.exists()


def test_folders_and_pipes_named_like_session_files_are_skipped(runtime: Path) -> None:
    folder = runtime / "sessions" / "folder.json"
    folder.mkdir(parents=True)
    pipe = runtime / "sessions" / "pipe.json"
    os.mkfifo(pipe)  # opening a pipe for reading would block: load must not hang
    for path in (folder, pipe):
        os.utime(path, (NOW - 2 * DAY, NOW - 2 * DAY))
    session_file(runtime, "good")
    assert keys(load(runtime, NOW)[0]) == ["good"]
    assert folder.is_dir()
    assert pipe.exists()


def test_load_reads_usage(runtime: Path) -> None:
    data = usage_data(age=MIN, five_hour=(43.4, 2 * HOUR + 5), seven_day=(15.0, 4 * DAY + 5))
    data["five_hour"]["resets_at"] = int(data["five_hour"]["resets_at"])
    write(runtime / "usage.json", json.dumps(data))
    _, usage = load(runtime, NOW)
    assert usage is not None
    screen = decide([], usage, NOW)
    assert (screen.five_hour, screen.seven_day) == (Row(43, "2H"), Row(15, "4D"))


def test_load_drops_a_malformed_window_and_keeps_the_other(runtime: Path) -> None:
    data = usage_data(five_hour=(43.0, HOUR))
    data["seven_day"] = {"used": "lots", "resets_at": NOW + DAY}
    write(runtime / "usage.json", json.dumps(data))
    _, usage = load(runtime, NOW)
    assert usage is not None
    assert "seven_day" not in usage
    screen = decide([], usage, NOW)
    assert (screen.five_hour, screen.seven_day) == (Row(43, "1H"), NO_ROW)


def usage_without(key: str) -> str:
    data = usage_data(five_hour=(43.0, HOUR))
    del data[key]
    return json.dumps(data)


MALFORMED_USAGE = {
    "empty": "",
    "not json": "{",
    "a list": "[1]",
    "v 2": json.dumps({**usage_data(five_hour=(43.0, HOUR)), "v": 2}),
    "no v": usage_without("v"),
    "no at": usage_without("at"),
    "at a string": json.dumps({**usage_data(five_hour=(43.0, HOUR)), "at": "now"}),
    "at NaN": json.dumps({**usage_data(five_hour=(43.0, HOUR)), "at": float("nan")}),
    "too big": json.dumps(usage_data(five_hour=(43.0, HOUR))) + " " * 70_000,
}


@pytest.mark.parametrize("content", MALFORMED_USAGE.values(), ids=MALFORMED_USAGE.keys())
def test_malformed_usage_is_ignored(runtime: Path, content: str) -> None:
    write(runtime / "usage.json", content)
    assert load(runtime, NOW)[1] is None


def test_symlinked_usage_is_ignored(tmp_path: Path, runtime: Path) -> None:
    target = write(tmp_path / "elsewhere" / "usage.json", json.dumps(usage_data(five_hour=(43.0, HOUR))))
    (runtime / "usage.json").symlink_to(target)
    assert load(runtime, NOW)[1] is None


@pytest.mark.parametrize("kind", ["folder", "pipe"])
def test_usage_that_is_not_a_regular_file_is_ignored(runtime: Path, kind: str) -> None:
    path = runtime / "usage.json"
    if kind == "folder":
        path.mkdir()
    else:
        os.mkfifo(path)
    assert load(runtime, NOW)[1] is None


def test_load_then_decide(runtime: Path) -> None:
    session_file(runtime, "cli", activity=NEEDS_YOU, project="script", at=NOW - 1, seen=None)
    session_file(runtime, "win", activity=WRITING, project="blog", at=NOW - 20, seen=NOW - 15)
    session_file(runtime, "two", activity=YOUR_TURN, project="other", at=NOW - 5 * MIN, seen=NOW - 5 * MIN)
    write(runtime / "usage.json", json.dumps(usage_data(age=MIN, five_hour=(42.6, HOUR + 1), seven_day=(15.0, DAY))))
    assert decide(*load(runtime, NOW), NOW) == Screen(WRITING, "blog", 1, Row(43, "1H"), Row(15, "24H"))


# Steadiness.


T = 1000.0  # any clock that moves forward


def test_the_first_screen_shows_at_once() -> None:
    assert Steady().pick(Screen(READING, "blog"), T) == Screen(READING, "blog")


def test_a_working_activity_waits_until_the_shown_one_has_been_up_3_seconds() -> None:
    steady = Steady()
    steady.pick(Screen(READING), T)
    assert steady.pick(Screen(SEARCHING), T + 1).activity == READING
    assert steady.pick(Screen(SEARCHING), T + 3 - EPS).activity == READING
    assert steady.pick(Screen(SEARCHING), T + 3).activity == SEARCHING


def test_a_burst_of_reads_and_searches_within_a_second_keeps_reading_on_screen() -> None:
    steady = Steady()
    burst = [(READING, 0.0), (SEARCHING, 0.3), (READING, 0.6), (SEARCHING, 0.8), (READING, 0.95)]
    assert [steady.pick(Screen(activity), T + dt).activity for activity, dt in burst] == [READING] * len(burst)
    assert steady.pick(Screen(READING), T + 2).activity == READING
    assert steady.pick(Screen(SEARCHING), T + 3).activity == SEARCHING


def test_a_held_screen_is_the_one_already_shown() -> None:
    steady = Steady()
    steady.pick(Screen(READING, "one"), T)
    assert steady.pick(Screen(SEARCHING, "two", 1, Row(5, "4H")), T + 1) == Screen(READING, "one")


def test_the_wait_restarts_when_the_activity_changes() -> None:
    steady = Steady()
    steady.pick(Screen(READING), T)
    assert steady.pick(Screen(SEARCHING), T + 3).activity == SEARCHING
    assert steady.pick(Screen(READING), T + 6 - EPS).activity == SEARCHING
    assert steady.pick(Screen(READING), T + 6).activity == READING


def test_a_change_with_the_same_activity_shows_at_once_and_keeps_the_wait_running() -> None:
    steady = Steady()
    steady.pick(Screen(READING, "one"), T)
    newer = Screen(READING, "two", 2, Row(43, "2H"), Row(15, "5D", dim=True))
    assert steady.pick(newer, T + 1) == newer
    assert steady.pick(Screen(SEARCHING), T + 3).activity == SEARCHING  # up since T, not since T + 1


@pytest.mark.parametrize("other", NOT_WORKING)
def test_a_change_to_a_non_working_activity_shows_at_once(other: str) -> None:
    steady = Steady()
    steady.pick(Screen(READING), T)
    assert steady.pick(Screen(other, "x"), T + EPS) == Screen(other, "x")


@pytest.mark.parametrize("other", NOT_WORKING)
def test_a_change_from_a_non_working_activity_shows_at_once_and_then_stays(other: str) -> None:
    steady = Steady()
    steady.pick(Screen(other), T)
    assert steady.pick(Screen(READING), T + EPS).activity == READING
    assert steady.pick(Screen(SEARCHING), T + 2 * EPS).activity == READING


def test_oops_waits_like_any_working_activity() -> None:
    steady = Steady()
    steady.pick(Screen(READING), T)
    assert steady.pick(Screen(OOPS), T + 1).activity == READING
    assert steady.pick(Screen(OOPS), T + 3).activity == OOPS
    assert steady.pick(Screen(READING), T + 5).activity == OOPS


def test_the_wait_can_be_changed() -> None:
    steady = Steady(min_dwell=1.0)
    steady.pick(Screen(READING), T)
    assert steady.pick(Screen(SEARCHING), T + 1 - EPS).activity == READING
    assert steady.pick(Screen(SEARCHING), T + 1).activity == SEARCHING
    eager = Steady(min_dwell=0.0)
    eager.pick(Screen(READING), T)
    assert eager.pick(Screen(SEARCHING), T).activity == SEARCHING


def test_a_clock_that_goes_back_does_not_freeze_the_screen() -> None:
    steady = Steady()
    steady.pick(Screen(READING), T)
    assert steady.pick(Screen(SEARCHING), T - HOUR).activity == SEARCHING


def test_moving_between_the_team_and_one_session_waits_like_working_changes() -> None:
    steady = Steady()
    steady.pick(Screen(AT_WORK, team=3), T)
    assert steady.pick(Screen(READING, "one"), T + 1).activity == AT_WORK
    assert steady.pick(Screen(READING, "one"), T + 3) == Screen(READING, "one")
    assert steady.pick(Screen(AT_WORK, team=3), T + 4).activity == READING


@pytest.mark.parametrize("field", ["activity", "prev"])
def test_load_never_accepts_the_team_screen_from_a_file(runtime: Path, field: str) -> None:
    session_file(runtime, "a1", **{field: AT_WORK})
    assert load(runtime, NOW)[0] == []  # the file is skipped, as for any unknown activity


# Tidying: ended sessions, leftovers, and the clock being set back.


@pytest.mark.parametrize(("age", "kept"), [(4 * MIN, True), (6 * MIN, False)])
def test_an_ended_session_is_tidied_away_after_a_few_minutes(runtime: Path, age: float, kept: bool) -> None:
    path = session_file(runtime, "ended", activity=RESTING, at=NOW - age)
    assert keys(load(runtime, NOW)[0]) == (["ended"] if kept else [])
    assert path.exists() is kept


@pytest.mark.parametrize(("age", "kept"), [(50 * MIN, True), (2 * HOUR, False)])
def test_a_killed_hooks_temporary_file_is_swept_up(runtime: Path, age: float, kept: bool) -> None:
    leftover = write(runtime / "sessions" / ".abc.json.123-deadbeef.tmp", session_json(), mtime_age=age)
    load(runtime, NOW)
    assert leftover.exists() is kept


def test_a_session_from_far_in_the_future_rests() -> None:
    """Its clock was ahead, or this one has been set back: either way it can't be trusted to be at work."""
    assert decide_now(session(activity=EDITING, age=-2 * HOUR)).activity == RESTING


def test_a_file_written_again_after_it_was_judged_stale_is_kept(runtime: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import deskclock.state as state_module

    path = session_file(runtime, "busy", at=NOW - 2 * DAY)
    real_read = state_module._read
    rewritten = False

    def read_then_rewrite(name: str | Path, dir_fd: int | None = None) -> bytes | None:
        nonlocal rewritten
        data = real_read(name, dir_fd)
        if not rewritten:  # the reporter writes a new event just after the service has read the old one
            rewritten = True
            session_file(runtime, "busy", at=NOW)
        return data

    monkeypatch.setattr(state_module, "_read", read_then_rewrite)
    load(runtime, NOW)
    assert path.exists()


@pytest.mark.parametrize(("ahead", "kept"), [(2 * HOUR, True), (DAY + 1, False)])
def test_a_session_from_more_than_a_day_ahead_is_tidied_away(runtime: Path, ahead: float, kept: bool) -> None:
    path = session_file(runtime, "ahead", at=NOW + ahead)
    load(runtime, NOW)
    assert path.exists() is kept


@pytest.mark.parametrize(("age", "kept"), [(50 * MIN, True), (2 * HOUR, False)])
def test_a_killed_status_lines_temporary_usage_file_is_swept_up(runtime: Path, age: float, kept: bool) -> None:
    leftover = write(runtime / ".usage.json.123-deadbeef.tmp", "{}", mtime_age=age)
    load(runtime, NOW)
    assert leftover.exists() is kept


def test_tidying_never_waits_for_a_hook_that_holds_the_lock(runtime: Path) -> None:
    import fcntl

    path = session_file(runtime, "old", at=NOW - 2 * DAY)
    fd = os.open(runtime / "sessions", os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a hook is writing
        assert load(runtime, NOW)[0] == []  # returns at once: the file is tidied next time
        assert path.exists()
    finally:
        os.close(fd)
    load(runtime, NOW)
    assert not path.exists()
