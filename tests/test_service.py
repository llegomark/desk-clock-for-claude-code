"""How the service gets pictures onto the clock: switch when it can, send when it must, within the budget."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path

import pytest

from deskclock import model
from deskclock.clock import ClockError
from deskclock.config import Config
from deskclock.service import REFRESH_AFTER, Pictures, Service, close_enough


class FakeAlbum:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.uploads: list[str] = []
        self.shows: list[str] = []
        self.fail = False
        self.fail_show = False  # the clock switched, but its answer was lost
        self.kept: list[str] = []
        self.listed = True  # False: like a fresh Album, it hasn't asked the clock what it holds yet

    def name_for(self, data: bytes) -> str:
        return f"dc-{abs(hash(data)) % 10**12:012d}.gif"

    def on_clock(self, data: bytes) -> str | None:
        name = self.name_for(data)
        return name if self.listed and name in self.files else None

    def keep(self, data: bytes) -> str | None:
        name = self.on_clock(data)
        if name:
            self.kept.append(name)
        return name

    def ensure(self, data: bytes) -> str:
        if self.fail:
            raise ClockError("clock away")
        self.listed = True
        name = self.name_for(data)
        if name not in self.files:
            self.files[name] = data
            self.uploads.append(name)
        return name

    def show(self, name: str) -> None:
        if self.fail:
            raise ClockError("clock away")
        self.shows.append(name)
        if self.fail_show:
            raise ClockError("timed out")

    def uploads_in_last_hour(self) -> int:
        return len(self.uploads)

    @property
    def uploads_total(self) -> int:
        return len(self.uploads)


class FakeClock:
    def __init__(self) -> None:
        self.current = {"theme": 1, "i_i": 5, "autoplay": 1}

    def settings(self) -> dict[str, int]:
        return dict(self.current)

    def select_album(self, current: dict[str, int]) -> None:
        self.current = {**current, "theme": 3, "autoplay": 0}

    def restore(self, saved: dict[str, int]) -> None:
        self.restored = saved


def screen(
    activity: str = model.READING, five: int = 43, week: int = 15, project: str = "p", left: str = "2H"
) -> model.Screen:
    return model.Screen(activity, project, 0, model.Row(five, left), model.Row(week, "5D"))


def make(tmp_path: Path, per_hour: int = 60, cap: int = 120) -> tuple[Service, FakeAlbum]:
    album = FakeAlbum()
    service = Service(
        Config("http://192.168.1.2", uploads_per_hour=per_hour, max_uploads_per_hour=cap),
        album,  # type: ignore[arg-type]
        FakeClock(),  # type: ignore[arg-type]
        runtime=tmp_path,
        pictures=Pictures(lambda s: repr(s).encode()),
        original_path=tmp_path / "original.json",
    )
    service.take_over()
    return service, album


def test_close_enough() -> None:
    assert close_enough(screen(five=43), screen(five=45))
    assert not close_enough(screen(five=43), screen(five=46))
    assert not close_enough(screen(model.READING), screen(model.EDITING))


def team(n: int, five: int = 43, waiting: int = 0) -> model.Screen:
    return model.Screen(model.AT_WORK, "", waiting, model.Row(five, "2H"), model.Row(15, "5D"), team=n)


def test_a_different_team_count_is_not_close_enough() -> None:
    assert close_enough(team(3), team(3, five=44))
    assert not close_enough(team(3), team(4))


def test_no_alerts_are_prepared_for_the_team_screen(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    service.apply(team(4), 0)
    for _ in range(4):
        service.prewarm(team(4))
    assert len(album.uploads) == 1  # the next alert's project isn't known


def test_a_new_picture_is_sent_then_switching_back_needs_no_upload(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    service.apply(screen(model.READING), 0)
    service.apply(screen(model.EDITING), 1)
    service.apply(screen(model.READING), 2)
    assert len(album.uploads) == 2 and len(album.shows) == 3


def test_a_small_change_in_numbers_waits_then_refreshes(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    service.apply(screen(five=43), 0)
    service.apply(screen(five=44), 1)
    assert len(album.uploads) == 1  # still showing 43, close enough
    service.apply(screen(five=44), REFRESH_AFTER + 0.1)
    assert len(album.uploads) == 2 and service.shown == screen(five=44)


def test_switching_activity_uses_an_older_picture_at_once(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    service.apply(screen(model.READING, five=43), 0)
    service.apply(screen(model.EDITING, five=43), 1)
    service.apply(screen(model.READING, five=44), 2)  # READING@43 is on the clock: shown at once, no upload
    assert len(album.uploads) == 2
    assert service.shown == screen(model.READING, five=43)


def test_past_the_cap_only_alerts_are_sent(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=1, cap=2)
    service.apply(screen(model.READING), 0)  # the one upload the target allows
    service.apply(screen(model.EDITING), 1)  # past the target: a working picture is not sent
    service.apply(screen(model.TESTING), 2)
    assert len(album.uploads) == 1 and service.shown == screen(model.READING)
    service.apply(screen(model.NEEDS_YOU), 3)  # an alert always is
    assert len(album.uploads) == 2 and service.shown == screen(model.NEEDS_YOU)


def test_past_the_target_new_numbers_still_get_to_the_clock(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=2, cap=10)
    service.apply(screen(model.RUNNING, five=90), 0)
    service.apply(screen(model.READING, five=90), 1)  # the target is reached
    service.apply(screen(model.RUNNING, five=96), 2)  # RUNNING@90 is on the clock, but 6 points behind
    assert service.shown == screen(model.RUNNING, five=96)
    assert len(album.uploads) == 3


def test_past_the_target_a_new_activity_never_brings_back_older_numbers(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=3, cap=10)
    service.apply(screen(model.READING, five=90), 0)
    service.apply(screen(model.RUNNING, five=90), 1)
    service.apply(screen(model.RUNNING, five=96), 2)  # the target is reached
    service.apply(screen(model.READING, five=96), 3)  # READING@90 is on the clock, but 6 points behind
    assert service.shown == screen(model.RUNNING, five=96)  # the word waits for the budget; the numbers stay right
    assert len(album.uploads) == 3


def test_past_the_target_a_session_that_finishes_still_reaches_the_badge(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=2, cap=10)
    service.apply(team(3), 0)
    service.apply(screen(model.READING), 1)  # the target is reached
    service.apply(team(3), 5)  # on the clock already
    service.apply(team(3, waiting=1), 6)  # a fourth session has finished: the badge must show it
    assert service.shown == team(3, waiting=1)
    assert len(album.uploads) == 3


def test_over_budget_a_team_picture_stands_in_only_for_the_same_count(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=3, cap=10)
    service.apply(team(5), 0)
    service.apply(screen(model.READING), 1)
    service.apply(screen(model.EDITING), 2)  # the target is reached
    service.apply(team(3), 3)  # "5 AT WORK" is on the clock with the right numbers, but the wrong count
    assert service.shown == screen(model.EDITING)
    assert len(album.uploads) == 3


def test_past_the_cap_the_team_falls_back_to_a_working_picture_with_the_right_numbers(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=1, cap=2)
    service.apply(screen(model.READING, five=96), 0)
    service.apply(team(4, five=90), 1)  # numbers 6 points apart: sent; now the cap is reached
    service.apply(team(4, five=96), 2)
    assert service.shown == screen(model.READING, five=96)
    assert len(album.uploads) == 2


def test_a_single_screen_never_falls_back_to_a_team_picture(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=1, cap=2)
    service.apply(team(4, five=96), 0)
    service.apply(screen(model.READING, five=90), 1)  # sent; now the cap is reached
    service.apply(screen(model.EDITING, five=96), 2)  # "4 AT WORK" has the numbers, but would claim a team
    assert service.shown == screen(model.READING, five=90)
    assert len(album.uploads) == 2


def test_the_log_names_the_team_and_the_badge(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    service, _ = make(tmp_path)
    with caplog.at_level(logging.INFO, logger="deskclock"):
        service.apply(team(4, waiting=1), 0)
        service.apply(screen(model.READING), 1)
    assert "showing 4 AT WORK +1 5h=43 wk=15" in caplog.text
    assert "showing READING 5h=43 wk=15" in caplog.text


def test_the_log_never_names_the_project(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    service, _ = make(tmp_path)
    with caplog.at_level(logging.DEBUG, logger="deskclock"):
        service.apply(screen(project="secret-client"), 0)
    assert "secret-client" not in caplog.text


def test_with_project_names_hidden_alerts_are_prepared_on_the_team_screen(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    service.config = replace(service.config, show_project=False)
    service.apply(team(4), 0)
    for _ in range(4):
        service.prewarm(team(4))
    assert len(album.uploads) == 4  # the team picture and the three alerts, which carry no project either


def test_after_a_restart_a_picture_already_on_the_clock_is_not_logged_as_sent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    service, album = make(tmp_path)
    album.files[album.name_for(service.pictures.get(screen()))] = b"left by the last run"
    album.listed = False
    with caplog.at_level(logging.INFO, logger="deskclock"):
        service.apply(screen(), 0)
    assert service.shown == screen() and album.uploads == []
    assert "showing READING" in caplog.text and "sent" not in caplog.text


def test_an_alert_already_on_the_clock_is_not_logged_as_prepared(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    service, album = make(tmp_path)
    for activity in (model.NEEDS_YOU, model.QUESTION, model.YOUR_TURN):
        alert = model.Screen(activity, "p", 0, model.Row(43, "2H"), model.Row(15, "5D"))
        album.files[album.name_for(service.pictures.get(alert))] = b"left by the last run"
    album.listed = False
    with caplog.at_level(logging.INFO, logger="deskclock"):
        for _ in range(3):
            service.prewarm(screen())
    assert album.uploads == [] and "prepared" not in caplog.text


def test_alerts_are_prepared_ahead_one_per_step(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    shown = screen(model.READING)
    service.apply(shown, 0)
    for _ in range(4):
        service.prewarm(shown)
    for activity in (model.NEEDS_YOU, model.QUESTION, model.YOUR_TURN):
        assert album.on_clock(service.pictures.get(model.Screen(activity, "p", 0, shown.five_hour, shown.seven_day)))
    before = len(album.uploads)
    service.prewarm(shown)
    assert len(album.uploads) == before


def test_alerts_are_prepared_ahead_only_while_half_the_budget_is_left(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=4)
    service.apply(screen(model.READING), 0)
    service.apply(screen(model.EDITING), 1)  # half of the hour's 4 used
    for _ in range(3):
        service.prewarm(screen(model.EDITING))
    assert len(album.uploads) == 2  # the rest is kept for the screen


def test_clock_errors_back_off(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    album.fail = True
    times = iter([100.0, 100.5, 103.0])
    service.now = lambda: next(times)
    service.desired = lambda now: screen()  # type: ignore[method-assign]
    service.step()
    assert service.retry_at == 102.0
    service.step()  # within the back-off: nothing tried
    album.fail = False
    service.step()
    assert service.shown == screen()


def test_take_over_saves_the_original_only_once(tmp_path: Path) -> None:
    service, _ = make(tmp_path)
    first = (tmp_path / "original.json").read_text()
    service.taken_over = False
    service.clock.current = {"theme": 3, "i_i": 5, "autoplay": 0}  # type: ignore[attr-defined]
    service.take_over()
    assert (tmp_path / "original.json").read_text() == first
    service.restore()
    assert service.clock.restored == {"theme": 1, "i_i": 5, "autoplay": 1}  # type: ignore[attr-defined]


# The countdown, and pictures with older ones.


def test_a_picture_with_an_older_countdown_stands_in_then_is_refreshed(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    service.apply(screen(left="2H"), 0)
    service.apply(screen(left="1H"), 1)
    assert service.shown == screen(left="2H") and len(album.uploads) == 1
    service.apply(screen(left="1H"), REFRESH_AFTER + 0.1)
    assert service.shown == screen(left="1H")


def test_past_the_target_a_new_countdown_still_gets_to_the_clock(tmp_path: Path) -> None:
    service, _ = make(tmp_path, per_hour=2, cap=10)
    service.apply(screen(model.RUNNING), 0)
    service.apply(screen(model.READING), 1)  # the target is reached
    service.apply(screen(model.RUNNING, left="1H"), 2)  # RUNNING at 2H stands in for now
    service.apply(screen(model.RUNNING, left="1H"), 2 + REFRESH_AFTER)
    assert service.shown == screen(model.RUNNING, left="1H")


def test_past_the_cap_a_picture_with_an_older_countdown_still_stands_in(tmp_path: Path) -> None:
    service, _ = make(tmp_path, per_hour=2, cap=2)
    service.apply(screen(model.YOUR_TURN), 0)
    service.apply(screen(model.RUNNING), 1)  # the cap is reached
    service.apply(screen(model.YOUR_TURN, left="1H"), 2)  # Claude is done: YOUR TURN at 2H is on the clock
    assert service.shown == screen(model.YOUR_TURN)


@pytest.mark.parametrize(
    ("activity", "project", "show_project"),
    [(model.RESTING, "", True), (model.RESTING, "", False), (model.YOUR_TURN, "p", True)],
)
def test_the_last_hour_before_a_reset_costs_a_few_uploads_not_one_a_minute(
    tmp_path: Path, activity: str, project: str, show_project: bool
) -> None:
    """With the real Album against the fake clock: nothing is happening, and the 5-hour window runs out. Each step
    of the countdown costs one upload; the alerts are prepared once, not again for each step."""
    from fakeclock import FakeClock

    from deskclock.clock import Album, Clock

    resets_at = 3600.0
    with FakeClock() as fake:
        clock = Clock(fake.url, allow_loopback=True)
        ticker = [0.0]
        album = Album(clock, now=lambda: ticker[0])
        service = Service(
            Config(fake.url, show_project=show_project),
            album,
            clock,
            runtime=tmp_path,
            pictures=Pictures(lambda s: b"GIF89a" + repr(s).encode()),
            now=lambda: ticker[0],
            original_path=tmp_path / "original.json",
        )
        service.take_over()
        for second in range(0, 3600, 20):
            ticker[0] = float(second)
            left = model.coarse_left(resets_at - second)
            service.apply(model.Screen(activity, project, 0, model.Row(43, left), model.Row(15, "5D")), ticker[0])
            service.prewarm(service.shown or screen())
        assert album.uploads_total <= 12


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [(3599, "50M"), (3000, "50M"), (2999, "40M"), (600, "10M"), (599, "5M"), (300, "5M"), (299, "1M"), (1, "1M")],
)
def test_under_an_hour_the_countdown_moves_in_steps(seconds: float, shown: str) -> None:
    assert model.coarse_left(seconds) == shown


# Leaving a screen that would mislead, over budget.


def test_past_the_target_the_clock_moves_on_from_oops(tmp_path: Path) -> None:
    service, _ = make(tmp_path, per_hour=2, cap=10)
    service.apply(screen(model.READING), 0)
    service.apply(screen(model.OOPS), 1)  # the target is reached
    service.apply(screen(model.TESTING), 2)
    assert service.shown == screen(model.TESTING)


def test_past_the_cap_oops_never_stands_in(tmp_path: Path) -> None:
    service, _ = make(tmp_path, per_hour=2, cap=2)
    service.apply(screen(model.READING), 0)
    service.apply(screen(model.OOPS), 1)  # the cap is reached
    service.apply(screen(model.TESTING), 2)
    assert service.shown == screen(model.READING)


@pytest.mark.parametrize("cap", [10, 1])
def test_over_budget_an_answered_alert_does_not_stay_up(tmp_path: Path, cap: int) -> None:
    service, _ = make(tmp_path, per_hour=1, cap=cap)
    service.apply(screen(model.NEEDS_YOU), 0)  # the target (and with cap 1, the cap) is reached
    service.apply(screen(model.READING), 1)
    assert service.shown == screen(model.READING)


def test_over_budget_another_projects_picture_never_stands_in(tmp_path: Path) -> None:
    service, _ = make(tmp_path, per_hour=2, cap=2)
    service.apply(screen(model.READING, project="site"), 0)
    service.apply(screen(model.EDITING, project="blog"), 1)  # the cap is reached
    service.apply(screen(model.READING, project="blog"), 2)
    assert service.shown == screen(model.EDITING, project="blog")


@pytest.mark.parametrize("changed", [{"five": 44}, {"five": 47}, {"left": "1H"}])
def test_past_the_cap_an_alert_up_is_not_sent_again(tmp_path: Path, changed: dict[str, object]) -> None:
    service, album = make(tmp_path, per_hour=1, cap=2)
    service.apply(screen(model.READING), 0)
    service.apply(screen(model.NEEDS_YOU), 1)  # alerts are always sent: the cap is reached
    for now in (2, 2 + REFRESH_AFTER):
        service.apply(screen(model.NEEDS_YOU, **changed), now)  # type: ignore[arg-type]
    assert len(album.uploads) == 2 and service.shown == screen(model.NEEDS_YOU)


def test_past_the_cap_an_alert_in_another_project_is_sent(tmp_path: Path) -> None:
    service, _ = make(tmp_path, per_hour=1, cap=2)
    service.apply(screen(model.READING), 0)
    service.apply(screen(model.NEEDS_YOU, project="site"), 1)  # the cap is reached
    service.apply(screen(model.NEEDS_YOU, project="blog"), 2)
    assert service.shown == screen(model.NEEDS_YOU, project="blog")


def test_past_the_target_an_error_in_another_project_gets_its_own_picture(tmp_path: Path) -> None:
    service, _ = make(tmp_path, per_hour=2, cap=10)
    service.apply(screen(model.READING, project="site"), 0)
    service.apply(screen(model.ERROR, project="site"), 1)  # the target is reached
    service.apply(screen(model.ERROR, project="blog"), 2)
    assert service.shown == screen(model.ERROR, project="blog")


# Failures and time going back.


def test_past_the_cap_an_answered_alert_comes_down_after_a_failed_try(tmp_path: Path) -> None:
    service, album = make(tmp_path, per_hour=1, cap=1)
    service.apply(screen(model.NEEDS_YOU), 0)  # the cap is reached
    album.fail = True
    times = iter([10.0, 20.0])
    service.now = lambda: next(times)
    service.desired = lambda now: screen(model.READING)  # type: ignore[method-assign]
    service.step()  # answered, but the clock doesn't answer
    album.fail = False
    service.step()
    assert service.shown == screen(model.READING)


def test_a_switch_whose_answer_was_lost_is_made_again(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    service.apply(screen(model.READING), 0)
    album.fail_show = True
    times = iter([10.0, 20.0])
    service.now = lambda: next(times)
    targets = iter([screen(model.NEEDS_YOU), screen(model.READING)])
    service.desired = lambda now: next(targets)  # type: ignore[method-assign]
    service.step()  # the clock shows NEEDS YOU, but the answer never came
    album.fail_show = False
    service.step()  # answered: back to READING
    assert album.shows[-1] == album.name_for(service.pictures.get(screen(model.READING)))


def test_after_the_clock_is_set_back_the_retry_does_not_wait_for_it(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    album.fail = True
    times = iter([1000.0, 100.0])
    service.now = lambda: next(times)
    service.desired = lambda now: screen()  # type: ignore[method-assign]
    service.step()
    album.fail = False
    service.step()  # 15 minutes "before" the retry time
    assert service.shown == screen()


def test_after_the_clock_is_set_back_a_close_picture_is_still_refreshed(tmp_path: Path) -> None:
    service, _ = make(tmp_path)
    service.apply(screen(five=43), 1000)
    service.apply(screen(five=44), 100)
    assert service.shown == screen(five=44)


# Preparing alerts.


def test_no_alerts_are_prepared_without_a_project_when_names_are_shown(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    resting = model.Screen(model.RESTING, "", 0, model.Row(43, "2H"), model.Row(15, "5D"))
    service.apply(resting, 0)
    for _ in range(4):
        service.prewarm(resting)
    assert len(album.uploads) == 1


def test_a_close_alert_picture_on_the_clock_is_kept_for_later(tmp_path: Path) -> None:
    service, album = make(tmp_path)
    service.apply(screen(five=43), 0)
    for _ in range(4):
        service.prewarm(screen(five=43))
    service.apply(screen(five=44), 1)
    album.kept.clear()
    service.prewarm(screen(five=44))  # the alerts at 43 stand in for those at 44
    for activity in (model.NEEDS_YOU, model.QUESTION, model.YOUR_TURN):
        at_43 = album.name_for(service.pictures.get(screen(activity, five=43)))
        assert at_43 in album.kept


def test_looking_for_a_close_picture_keeps_the_newest_first(tmp_path: Path) -> None:
    service, _ = make(tmp_path)
    for five in (40, 43, 50):
        service.apply(screen(five=five), five)
    before = service.pictures.known()
    service.nearest_on_clock(screen(five=44))
    service.fallback_on_clock(screen(five=44))
    assert service.pictures.known() == before


# The clock's own settings.


def real_service(fake: object, tmp_path: Path) -> Service:
    from deskclock.clock import Album, Clock

    clock = Clock(fake.url, allow_loopback=True)  # type: ignore[attr-defined]
    return Service(
        Config(fake.url),  # type: ignore[attr-defined]
        Album(clock),
        clock,
        runtime=tmp_path,
        pictures=Pictures(lambda s: b"GIF89a" + repr(s).encode()),
        original_path=tmp_path / "state" / "original.json",
    )


def test_a_take_over_that_fails_half_way_still_saves_the_real_original(tmp_path: Path) -> None:
    from fakeclock import FakeClock

    with FakeClock(theme=1, autoplay=1) as fake:
        service = real_service(fake, tmp_path)
        fake.fail_next(matching="GET /set?theme")
        with pytest.raises(ClockError):
            service.take_over()  # autoplay is off by now, the theme not yet changed
        service.take_over()
        assert json.loads(service.original_path.read_text())["autoplay"] == 1


def test_after_putting_the_settings_back_the_next_take_over_saves_them_afresh(tmp_path: Path) -> None:
    from fakeclock import FakeClock

    with FakeClock(theme=1) as fake:
        service = real_service(fake, tmp_path)
        service.take_over()
        service.restore()
        assert not service.original_path.exists()
        fake.theme = 7  # the owner picked another theme meanwhile
        service.taken_over = False
        service.take_over()
        assert json.loads(service.original_path.read_text())["theme"] == 7


DAMAGED = ["", "{", "[]", json.dumps({"theme": "x", "i_i": -1, "autoplay": 9})]


@pytest.mark.parametrize("text", DAMAGED)
def test_damaged_saved_settings_are_reported_and_forgotten(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, text: str
) -> None:
    service, _ = make(tmp_path)
    (tmp_path / "original.json").write_text(text)
    service.clock = __import__("deskclock.clock", fromlist=["Clock"]).Clock("http://127.0.0.1:9", allow_loopback=True)
    with caplog.at_level(logging.WARNING, logger="deskclock"):
        service.restore()
    assert "damaged" in caplog.text
    assert not (tmp_path / "original.json").exists()


@pytest.mark.parametrize("text", DAMAGED)
def test_the_take_over_replaces_damaged_saved_settings(tmp_path: Path, text: str) -> None:
    service, _ = make(tmp_path)
    (tmp_path / "original.json").write_text(text)
    service.taken_over = False
    service.clock.current = {"theme": 6, "i_i": 5, "autoplay": 1}  # type: ignore[attr-defined]
    service.take_over()
    assert json.loads((tmp_path / "original.json").read_text()) == {"theme": 6, "i_i": 5, "autoplay": 1}


def test_saving_the_settings_cut_short_leaves_no_half_written_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _ = make(tmp_path)
    (tmp_path / "original.json").unlink()
    service.taken_over = False

    def power_cut(fd: int) -> None:
        raise OSError("power cut")

    monkeypatch.setattr("deskclock.service.os.fsync", power_cut)
    with pytest.raises(OSError, match="power cut"):
        service.take_over()
    assert sorted(p.name for p in tmp_path.iterdir()) == []


# Finding a clock that has moved.


class _Dead:
    """A clock that never answers."""

    def settings(self) -> dict[str, int]:
        raise ClockError("no answer")


def scanning(tmp_path: Path, found: list[str], scan: bool = True) -> tuple[Service, list[str], list[Config]]:
    asked: list[str] = []
    saved: list[Config] = []

    def finder(configured: str) -> list[str]:
        asked.append(configured)
        return found

    now = [1000.0]
    service = Service(
        Config("http://192.168.1.2", scan=scan),
        FakeAlbum(),  # type: ignore[arg-type]
        _Dead(),  # type: ignore[arg-type]
        runtime=tmp_path,
        pictures=Pictures(lambda s: repr(s).encode()),
        now=lambda: now[0],
        original_path=tmp_path / "original.json",
        finder=finder,
        connect=lambda address: (FakeClock(), FakeAlbum()),  # type: ignore[arg-type,return-value]
        save=saved.append,
    )
    service.advance = lambda seconds: now.__setitem__(0, now[0] + seconds)  # type: ignore[attr-defined]
    return service, asked, saved


def test_a_moved_clock_is_found_driven_and_saved(tmp_path: Path) -> None:
    service, asked, saved = scanning(tmp_path, ["http://192.168.1.77"])
    service.step()
    assert asked == ["http://192.168.1.2"]
    assert service.config.clock == "http://192.168.1.77"
    assert [c.clock for c in saved] == ["http://192.168.1.77"]
    assert isinstance(service.clock, FakeClock)
    service.step()  # the new clock answers
    assert service.shown is not None


def test_nothing_found_changes_and_saves_nothing(tmp_path: Path) -> None:
    service, asked, saved = scanning(tmp_path, [])
    service.step()
    assert asked and not saved and service.config.clock == "http://192.168.1.2"


def test_several_found_changes_and_saves_nothing(tmp_path: Path) -> None:
    service, asked, saved = scanning(tmp_path, ["http://192.168.1.77", "http://192.168.1.78"])
    service.step()
    assert asked and not saved and service.config.clock == "http://192.168.1.2"


def test_scan_off_never_scans(tmp_path: Path) -> None:
    service, asked, saved = scanning(tmp_path, ["http://192.168.1.77"], scan=False)
    service.step()
    assert not asked and not saved


def test_scans_are_at_least_five_minutes_apart(tmp_path: Path) -> None:
    service, asked, _ = scanning(tmp_path, [])
    service.step()
    for _ in range(2):
        service.advance(100)  # type: ignore[attr-defined]
        service.retry_at = 0
        service.step()
    assert len(asked) == 1  # 200 s on
    service.advance(100)  # type: ignore[attr-defined]
    service.retry_at = 0
    service.step()
    assert len(asked) == 2


def test_a_failed_save_keeps_the_found_clock(tmp_path: Path) -> None:
    service, _, _ = scanning(tmp_path, ["http://192.168.1.77"])

    def refuse(config: Config) -> None:
        raise OSError("read-only")

    service.save = refuse
    service.step()
    assert service.config.clock == "http://192.168.1.77"
