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
