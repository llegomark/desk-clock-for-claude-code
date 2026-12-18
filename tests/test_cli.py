"""Setup adds exactly our hooks and status line to Claude Code's settings, and uninstall takes exactly those away."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deskclock import cli

THEIRS = {
    "model": "opus",
    "permissions": {"allow": ["Bash(ls:*)"]},
    "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/bin/true"}]}]},
}


def test_with_hooks_adds_every_event_async_and_keeps_theirs() -> None:
    after = cli.with_hooks(THEIRS)
    assert after["model"] == "opus" and after["permissions"] == THEIRS["permissions"]
    assert after["hooks"]["PreToolUse"][0] == THEIRS["hooks"]["PreToolUse"][0]
    for event in cli.HOOK_EVENTS:
        mine = [e for e in after["hooks"][event] if cli.ours(e)]
        assert len(mine) == 1
        hook = mine[0]["hooks"][0]
        assert hook["async"] is True and hook["timeout"] == 5
        assert hook["command"].endswith("-I -m deskclock.report hook")
        assert ("matcher" in mine[0]) == (event in cli.MATCHED)
    assert after["statusLine"]["command"].endswith("-I -m deskclock.report statusline")
    assert THEIRS["hooks"]["PreToolUse"][0]["matcher"] == "Bash"  # the input is not changed


def test_setup_twice_is_the_same_and_uninstall_restores_exactly() -> None:
    once = cli.with_hooks(THEIRS)
    assert cli.with_hooks(once) == once
    assert cli.without_hooks(once) == THEIRS
    assert cli.without_hooks({}) == {}


def test_a_status_line_of_someone_else_is_left_alone(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"statusLine": {"type": "command", "command": "my-line"}}))
    assert cli.change_settings(path, cli.with_hooks, yes=True) is False
    assert json.loads(path.read_text()) == {"statusLine": {"type": "command", "command": "my-line"}}


def test_change_settings_writes_and_keeps_the_file_mode(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(THEIRS))
    path.chmod(0o600)
    assert cli.change_settings(path, cli.with_hooks, yes=True)
    assert path.stat().st_mode & 0o777 == 0o600
    assert cli.change_settings(path, cli.without_hooks, yes=True)
    assert json.loads(path.read_text()) == THEIRS
    assert not list(tmp_path.glob(".*tmp"))


def test_unit_points_at_this_install() -> None:
    text = cli.unit_text()
    assert "@DESKCLOCK@" not in text and "deskclock run" in text
    assert "IPAddressDeny=any" in text and "NoNewPrivileges=yes" in text


def test_preview_renders_the_team_screen(tmp_path: Path) -> None:
    from deskclock import model, render

    assert cli.main(["preview", "at_work", "--team", "4", "--out", str(tmp_path)]) == 0
    want = model.Screen(model.AT_WORK, "", 0, model.Row(43, "2H"), model.Row(15, "5D"), team=4)
    assert (tmp_path / "at-work.gif").read_bytes() == render.render(want)


def test_preview_all_includes_the_team_screen(tmp_path: Path) -> None:
    assert cli.main(["preview", "all", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "at-work.gif").exists() and (tmp_path / "reading.gif").exists()


@pytest.mark.parametrize("team", ["0", "-1", "2", "many"])
def test_preview_refuses_a_team_smaller_than_the_team_screen_ever_shows(tmp_path: Path, team: str) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["preview", "at_work", "--team", team, "--out", str(tmp_path)])
    assert stop.value.code == 2
    assert not (tmp_path / "at-work.gif").exists()


# Setup, run again and again.

import subprocess  # noqa: E402

from deskclock import config as config_module  # noqa: E402
from deskclock import model  # noqa: E402
from deskclock.clock import Clock, ClockError  # noqa: E402


@pytest.fixture(autouse=True)
def no_clock_and_no_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test here may reach a real clock or start the real service loop, whatever the code under test does."""

    def refuse(self: Clock, *args: object, **kwargs: object) -> bytes:
        raise AssertionError("a CLI test tried to reach a clock")

    def no_service(config: object) -> int:
        raise AssertionError("a CLI test started the service")

    monkeypatch.setattr(Clock, "_request", refuse)
    monkeypatch.setattr("deskclock.service.run", no_service)


class Systemctl:
    def __init__(self, active: bool = False) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.active = active
        self.failing: set[str] = set()  # commands that fail, such as "stop"

    def __call__(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        out = ("active" if self.active else "inactive") + "\n" if args[0] == "is-active" else ""
        if args[0] in self.failing:
            if check:
                raise subprocess.CalledProcessError(1, ["systemctl", *args], out, "Access denied")
            return subprocess.CompletedProcess(["systemctl", *args], 1, out, "Access denied")
        return subprocess.CompletedProcess(["systemctl", *args], 0, out, "")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, sub in (("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"), ("CLAUDE_CONFIG_DIR", "claude")):
        monkeypatch.setenv(name, str(tmp_path / sub))
    monkeypatch.setattr(cli, "systemctl", Systemctl())
    monkeypatch.setattr(cli, "is_macos", lambda: False)
    monkeypatch.setattr(Clock, "model", lambda self: ("SmallTV-Ultra", "V9.0.54"))
    return tmp_path


def settings_of(home: Path) -> dict[str, object]:
    data = json.loads((home / "claude" / "settings.json").read_text())
    assert isinstance(data, dict)
    return data


def test_setup_again_keeps_the_choices_it_was_not_given(home: Path) -> None:
    config_module.write(config_module.Config("http://10.254.254.17", False, 30, 90))
    assert cli.main(["setup", "--clock", "http://10.254.254.20", "--yes"]) == 0
    assert config_module.load() == config_module.Config("http://10.254.254.20", False, 30, 90)


def test_setup_can_show_project_names_again(home: Path) -> None:
    config_module.write(config_module.Config("http://10.254.254.17", show_project=False))
    assert cli.main(["setup", "--show-project", "--yes"]) == 0
    assert config_module.load().show_project is True


def test_setup_restarts_a_running_service_so_it_reads_the_new_config(home: Path) -> None:
    cli.systemctl.active = True  # type: ignore[attr-defined]
    assert cli.main(["setup", "--clock", "http://10.254.254.20", "--yes"]) == 0
    assert ("restart", cli.UNIT) in cli.systemctl.calls  # type: ignore[attr-defined]


def test_setup_start_on_a_running_service_also_enables_it(home: Path) -> None:
    cli.systemctl.active = True  # type: ignore[attr-defined]
    assert cli.main(["setup", "--clock", "http://10.254.254.20", "--yes", "--start"]) == 0
    assert ("enable", cli.UNIT) in cli.systemctl.calls  # type: ignore[attr-defined]


@pytest.mark.parametrize("address", ["http://example.com", "10.254.254.17", "http://8.8.8.8"])
def test_setup_with_a_bad_address_says_so_and_writes_nothing(
    home: Path, address: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["setup", "--clock", address, "--yes"]) == 2
    assert "address" in capsys.readouterr().err
    assert not (home / "config").exists() and not (home / "claude").exists()


def test_setup_with_the_clock_away_says_so_and_writes_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def away(self: Clock) -> tuple[str, str]:
        raise ClockError("timed out")

    monkeypatch.setattr(Clock, "model", away)
    assert cli.main(["setup", "--clock", "http://10.254.254.17", "--yes"]) == 1
    assert "reach" in capsys.readouterr().err
    assert not (home / "config").exists() and not (home / "claude").exists()


def test_setup_declined_writes_nothing_and_starts_nothing(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert cli.main(["setup", "--clock", "http://10.254.254.17", "--start"]) == 1
    assert not (home / "config").exists()
    assert not any(call[0] in ("enable", "restart") for call in cli.systemctl.calls)  # type: ignore[attr-defined]


def test_setup_writes_the_address_as_the_clock_is_reached(home: Path) -> None:
    assert cli.main(["setup", "--clock", "http://10.254.254.17/", "--yes"]) == 0
    assert config_module.load().clock == "http://10.254.254.17"


def test_claude_config_dir_is_where_the_settings_are(home: Path) -> None:
    assert cli.claude_settings_path() == home / "claude" / "settings.json"


# settings.json, carefully.


def test_a_symlinked_settings_file_is_written_through_not_replaced(tmp_path: Path) -> None:
    dotfiles = tmp_path / "dotfiles" / "settings.json"
    dotfiles.parent.mkdir()
    dotfiles.write_text(json.dumps(THEIRS))
    link = tmp_path / "settings.json"
    link.symlink_to(dotfiles)
    assert cli.change_settings(link, cli.with_hooks, yes=True)
    assert link.is_symlink()
    assert "deskclock.report" in dotfiles.read_text()


def test_the_settings_keep_their_indent_and_characters(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "opus", "note": "café"}, indent=4, ensure_ascii=False) + "\n")
    assert cli.change_settings(path, cli.with_hooks, yes=True)
    text = path.read_text()
    assert '\n    "model": "opus"' in text and "café" in text


def test_settings_changed_while_asking_are_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(THEIRS))

    def meanwhile(prompt: str) -> str:
        path.write_text(json.dumps({**THEIRS, "model": "sonnet"}))  # Claude Code saved a change
        return "y"

    monkeypatch.setattr("builtins.input", meanwhile)
    assert cli.change_settings(path, cli.with_hooks, yes=False) is False
    assert json.loads(path.read_text())["model"] == "sonnet"
    assert "changed" in capsys.readouterr().err


SHARED = {
    "hooks": {
        "Stop": [
            {
                "hooks": [
                    {"type": "command", "command": "/usr/bin/notify-send done"},
                    {"type": "command", "command": "/venv/bin/python -I -m deskclock.report hook", "async": True},
                ]
            }
        ]
    }
}


def test_a_hook_of_theirs_in_an_entry_with_ours_is_kept() -> None:
    theirs = {"type": "command", "command": "/usr/bin/notify-send done"}
    assert cli.without_hooks(SHARED) == {"hooks": {"Stop": [{"hooks": [theirs]}]}}
    assert theirs in [h for e in cli.with_hooks(SHARED)["hooks"]["Stop"] for h in e["hooks"]]


@pytest.mark.parametrize(
    "content", ["{not json", "[]", '{"hooks": []}', '{"hooks": {"Stop": {}}}', '{"hooks": {"Stop": [3]}}']
)
def test_broken_settings_are_refused_with_a_message(
    tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(content)
    assert cli.change_settings(path, cli.with_hooks, yes=True) is False
    assert path.read_text() == content
    assert str(path) in capsys.readouterr().err


# The other commands.


def test_doctor_copes_with_any_status_line_and_spots_a_missing_python(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_module.write(config_module.Config("http://10.254.254.17"))
    hooks = {
        e: [{"hooks": [{"type": "command", "command": "/gone/python -I -m deskclock.report hook"}]}]
        for e in cli.HOOK_EVENTS
    }
    (home / "claude").mkdir()
    (home / "claude" / "settings.json").write_text(json.dumps({"statusLine": "text", "hooks": hooks}))
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "status line: not ours" in out and "/gone/python" in out


def test_restore_with_the_service_running_stops_it_which_puts_the_settings_back(home: Path) -> None:
    cli.systemctl.active = True  # type: ignore[attr-defined]
    config_module.write(config_module.Config("http://10.254.254.17"))
    assert cli.main(["restore"]) == 0
    assert ("stop", cli.UNIT) in cli.systemctl.calls  # type: ignore[attr-defined]


SAVED = {"theme": 1, "i_i": 5, "autoplay": 1}


@pytest.fixture
def clock_settings(home: Path, monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The clock as the service left it: on our album, with its own settings saved. Returns what is put back."""
    config_module.write(config_module.Config("http://10.254.254.17"))
    saved = config_module.state_dir() / "original.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(SAVED))
    put_back: list[object] = []
    monkeypatch.setattr(Clock, "restore", lambda self, settings: put_back.append(settings))
    monkeypatch.setattr("deskclock.clock.remove_our_pictures", lambda clock: 3)
    return put_back


def test_restore_when_the_service_wont_stop_says_so(
    home: Path, clock_settings: list[object], capsys: pytest.CaptureFixture[str]
) -> None:
    cli.systemctl.active = True  # type: ignore[attr-defined]
    cli.systemctl.failing.add("stop")  # type: ignore[attr-defined]
    assert cli.main(["restore"]) == 1
    assert "Access denied" in capsys.readouterr().err
    assert clock_settings == []  # the running service still drives the clock


def test_restore_puts_back_what_a_stopped_service_left_saved(home: Path, clock_settings: list[object]) -> None:
    cli.systemctl.active = True  # type: ignore[attr-defined]
    assert cli.main(["restore"]) == 0  # the service didn't manage to (the clock was away when it stopped)
    assert clock_settings == [SAVED]
    assert not (config_module.state_dir() / "original.json").exists()


def test_uninstall_with_the_service_dead_still_gives_the_clock_its_settings_back(
    home: Path, clock_settings: list[object], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["setup", "--yes"]) == 0
    assert cli.main(["uninstall", "--yes"]) == 0
    assert clock_settings == [SAVED]
    assert "removed 3 of our pictures" in capsys.readouterr().out
    assert not cli.ours(settings_of(home).get("statusLine"))
    assert not cli.unit_path().exists()


def test_uninstall_with_the_clock_away_says_what_is_left(
    home: Path, clock_settings: list[object], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def away(self: Clock, settings: object) -> None:
        raise ClockError("timed out")

    monkeypatch.setattr(Clock, "restore", away)
    assert cli.main(["setup", "--yes"]) == 0
    assert cli.main(["uninstall", "--yes"]) == 1
    out = capsys.readouterr()
    assert "timed out" in out.err and "gave the clock" not in out.out
    assert (config_module.state_dir() / "original.json").exists()  # kept for the next try


def test_doctor_copes_with_odd_entries_next_to_ours(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_module.write(config_module.Config("http://10.254.254.17"))
    settings = cli.with_hooks({})
    settings["hooks"]["PreToolUse"] += [{"matcher": "Bash"}, {"hooks": None}, {"hooks": ["x", 1]}]
    (home / "claude").mkdir()
    (home / "claude" / "settings.json").write_text(json.dumps(settings))
    assert cli.main(["doctor"]) == 1  # the service isn't running
    assert f"hooks: {len(cli.HOOK_EVENTS)} of {len(cli.HOOK_EVENTS)}" in capsys.readouterr().out


def test_settings_that_cant_be_written_are_reported_not_a_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "claude"
    folder.mkdir()
    path = folder / "settings.json"
    path.write_text(json.dumps(THEIRS))
    folder.chmod(0o500)
    try:
        assert cli.change_settings(path, cli.with_hooks, yes=True) is False
    finally:
        folder.chmod(0o700)
    assert str(path) in capsys.readouterr().err
    assert json.loads(path.read_text()) == THEIRS


def test_run_with_a_bad_config_stops_with_a_message(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = config_module.config_path()
    path.parent.mkdir(parents=True)
    path.write_text('clock = "http://10.254.254.17"\nshow_project = "false"\n')
    assert cli.main(["run"]) == 2
    assert "show_project" in capsys.readouterr().err


@pytest.mark.parametrize("used", ["abc", "43,x", "101", "1,2,3", "-5"])
def test_preview_refuses_numbers_that_are_not_percentages(tmp_path: Path, used: str) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["preview", "reading", "--used", used, "--out", str(tmp_path)])
    assert stop.value.code == 2


def test_the_unit_writes_where_the_settings_are_saved_and_gives_up_on_a_bad_config() -> None:
    text = cli.unit_text()
    assert "network-online" not in text
    assert f"ReadWritePaths=-{config_module.state_dir()}" in text
    assert "RestartPreventExitStatus=2" in text


@pytest.mark.parametrize(
    ("state_home", "line"),
    [
        ("/srv/50%off", "ReadWritePaths=-/srv/50%%off/deskclock"),
        ("/srv/my state", None),
        ('/srv/"quoted"', None),
    ],
)
def test_the_unit_names_an_odd_state_folder_safely(
    monkeypatch: pytest.MonkeyPatch, state_home: str, line: str | None
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", state_home)
    lines = cli.unit_text().splitlines()
    written = [x for x in lines if x.startswith("ReadWritePaths=")]
    assert written == ([line] if line else [])
    assert all("@STATE@" not in x for x in lines)


# Config values.


@pytest.mark.parametrize(
    ("line", "word"),
    [
        ('show_project = "false"', "show_project"),
        ('uploads_per_hour = "lots"', "uploads_per_hour"),
        ("uploads_per_hour = 0", "uploads_per_hour"),
        ("max_uploads_per_hour = -1", "max_uploads_per_hour"),
        ("uploads_per_hour = 100\nmax_uploads_per_hour = 50", "max_uploads_per_hour"),
    ],
)
def test_a_bad_config_value_is_named(tmp_path: Path, line: str, word: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'clock = "http://10.254.254.17"\n{line}\n')
    with pytest.raises(ValueError, match=word):
        config_module.load(path)


def test_a_config_that_only_raises_the_target_keeps_working(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('clock = "http://10.254.254.17"\nuploads_per_hour = 200\n')
    config = config_module.load(path)
    assert (config.uploads_per_hour, config.max_uploads_per_hour) == (200, 200)


def test_a_config_with_a_bad_address_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('clock = "http://example.com"\n')
    with pytest.raises(ValueError, match="address"):
        config_module.load(path)


def test_the_config_is_written_owner_only(tmp_path: Path) -> None:
    path = config_module.write(config_module.Config("http://10.254.254.17"), tmp_path / "c" / "config.toml")
    assert path.stat().st_mode & 0o777 == 0o600


# Where the reporter and the service meet.


def test_without_xdg_runtime_dir_the_users_run_folder_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("DESKCLOCK_RUNTIME_DIR", raising=False)
    run_user = tmp_path / "run" / "user"
    (run_user / str(os.getuid())).mkdir(parents=True)
    monkeypatch.setattr(model, "RUN_USER", run_user)
    assert model.runtime_dir() == run_user / str(os.getuid()) / "deskclock"


# macOS: a LaunchAgent, run with launchctl.


class Launchctl:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.running = False

    def __call__(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        out = "state = running\n" if args[0] == "print" and self.running else ""
        code = 1 if args[0] == "print" and not self.running else 0
        return subprocess.CompletedProcess(["launchctl", *args], code, out, "")


@pytest.fixture
def mac(home: Path, monkeypatch: pytest.MonkeyPatch) -> Launchctl:
    fake = Launchctl()
    monkeypatch.setattr(cli, "is_macos", lambda: True)
    monkeypatch.setattr(cli, "launchctl", fake)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home / "me"))
    return fake


def test_the_agent_runs_this_install_at_login() -> None:
    import plistlib

    agent = plistlib.loads(cli.agent_text())
    assert agent["Label"] == cli.LABEL and agent["RunAtLoad"] is True
    assert agent["ProgramArguments"][1:] == ["run"] and agent["ProgramArguments"][0].endswith("deskclock")


def test_mac_setup_installs_the_agent_but_leaves_it_off_until_started(home: Path, mac: Launchctl) -> None:
    assert cli.main(["setup", "--clock", "http://10.254.254.17", "--yes"]) == 0
    assert cli.agent_path().is_file() and cli.agent_path().parent.name == "LaunchAgents"
    assert ("disable", cli.launch_target()) in mac.calls
    assert not any(call[0] == "bootstrap" for call in mac.calls)


def test_mac_setup_start_enables_and_loads_the_agent(home: Path, mac: Launchctl) -> None:
    assert cli.main(["setup", "--clock", "http://10.254.254.17", "--yes", "--start"]) == 0
    assert ("enable", cli.launch_target()) in mac.calls
    assert ("bootstrap", cli.launch_domain(), str(cli.agent_path())) in mac.calls


def test_mac_setup_restarts_a_running_agent(home: Path, mac: Launchctl) -> None:
    mac.running = True
    assert cli.main(["setup", "--clock", "http://10.254.254.17", "--yes"]) == 0
    assert ("kickstart", "-k", cli.launch_target()) in mac.calls


def test_mac_uninstall_unloads_the_agent_and_removes_its_files(
    home: Path, mac: Launchctl, clock_settings: list[object]
) -> None:
    assert cli.main(["setup", "--yes"]) == 0
    cli.log_path().write_text("log")
    assert cli.main(["uninstall", "--yes"]) == 0
    assert ("bootout", cli.launch_target()) in mac.calls
    assert not cli.agent_path().exists() and not cli.log_path().exists()
    assert mac.calls[-1][0] != "bootstrap" and not any(call[0] == "bootstrap" for call in mac.calls)


def test_mac_doctor_names_a_missing_agent(home: Path, mac: Launchctl, capsys: pytest.CaptureFixture[str]) -> None:
    config_module.write(config_module.Config("http://10.254.254.17"))
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "service: not installed" in out and "run `deskclock setup` again" in out


def test_mac_restore_stops_the_agent(home: Path, mac: Launchctl, clock_settings: list[object]) -> None:
    mac.running = True
    assert cli.main(["restore"]) == 0
    assert ("bootout", cli.launch_target()) in mac.calls
