"""`deskclock`: run the clock service, preview pictures, and set up or remove the Claude Code hooks."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

from . import model
from .config import Config, config_path
from .config import load as load_config
from .config import write as write_config

HOOK_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "PermissionRequest",
    "Notification",
    "Elicitation",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "Stop",
    "StopFailure",
    "SessionEnd",
)
MATCHED = {"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "Notification"}
MARK = "-m deskclock.report"  # how our entries are recognised in settings.json
UNIT = "deskclock.service"


def systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """`systemctl --user <args>`, by absolute path, with fixed arguments only."""
    exe = shutil.which("systemctl") or "/usr/bin/systemctl"
    return subprocess.run([exe, "--user", *args], check=check, capture_output=True, text=True)  # noqa: S603


def reporter_command(mode: str) -> str:
    return f"{shlex.quote(sys.executable)} -I {MARK} {mode}"


def claude_settings_path(claude_dir: Path | None = None) -> Path:
    return (claude_dir or Path.home() / ".claude") / "settings.json"


def ours(entry: Any) -> bool:
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    return isinstance(hooks, list) and any(isinstance(h, dict) and MARK in str(h.get("command", "")) for h in hooks)


def with_hooks(settings: dict[str, Any]) -> dict[str, Any]:
    """`settings` with our hooks and status line added (and any older copy of ours replaced); nothing else touched."""
    result = cast(dict[str, Any], json.loads(json.dumps(settings)))
    hooks = result.setdefault("hooks", {})
    for event in HOOK_EVENTS:
        entries = [e for e in hooks.get(event, []) if not ours(e)]
        entry: dict[str, Any] = {
            "hooks": [{"type": "command", "command": reporter_command("hook"), "async": True, "timeout": 5}]
        }
        if event in MATCHED:
            entry = {"matcher": "*", **entry}
        entries.append(entry)
        hooks[event] = entries
    result["statusLine"] = {"type": "command", "command": reporter_command("statusline"), "padding": 0}
    return result


def without_hooks(settings: dict[str, Any]) -> dict[str, Any]:
    result = cast(dict[str, Any], json.loads(json.dumps(settings)))
    hooks = result.get("hooks", {})
    for event in list(hooks):
        kept = [e for e in hooks[event] if not ours(e)]
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not hooks:
        result.pop("hooks", None)
    status = result.get("statusLine")
    if isinstance(status, dict) and MARK in str(status.get("command", "")):
        del result["statusLine"]
    return result


def change_settings(path: Path, change: Any, yes: bool) -> bool:
    before = json.loads(path.read_text()) if path.exists() else {}
    status = before.get("statusLine")
    if change is with_hooks and isinstance(status, dict) and MARK not in str(status.get("command", "")):
        print(f"{path} already has a status line of its own; remove it first if you want ours.", file=sys.stderr)
        return False
    after = change(before)
    if after == before:
        print(f"{path}: nothing to change")
        return True
    old = json.dumps(before, indent=2).splitlines()
    new = json.dumps(after, indent=2).splitlines()
    print("\n".join(difflib.unified_diff(old, new, str(path), str(path), lineterm="")))
    if not yes and input(f"Write these changes to {path}? [y/N] ").strip().lower() != "y":
        print("left unchanged")
        return False
    tmp = path.with_name("." + path.name + ".deskclock-tmp")
    tmp.write_text(json.dumps(after, indent=2) + "\n")
    tmp.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o600)
    tmp.replace(path)
    print(f"updated {path}")
    return True


def unit_text() -> str:
    """The systemd user unit shipped in the package, pointing at this install's `deskclock`."""
    from importlib.resources import files

    exe = Path(sys.executable).parent / "deskclock"
    return (files("deskclock") / UNIT).read_text().replace("@DESKCLOCK@", shlex.quote(str(exe)))


def install_unit() -> None:
    target = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / UNIT
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(unit_text())
    systemctl("daemon-reload")
    print(f"installed {target}")


def cmd_setup(args: argparse.Namespace) -> int:
    from .clock import Clock

    clock_url = args.clock or (load_config().clock if config_path().exists() else None)
    if not clock_url:
        print("give the clock's address: deskclock setup --clock http://192.168.x.y", file=sys.stderr)
        return 2
    name, version = Clock(clock_url).model()
    print(f"found {name} {version} at {clock_url}")
    print(f"wrote {write_config(Config(clock=clock_url, show_project=not args.hide_project))}")
    install_unit()
    change_settings(claude_settings_path(args.claude_dir), with_hooks, args.yes)
    if args.start:
        systemctl("enable", "--now", UNIT)
    else:
        print(f"start it with: systemctl --user enable --now {UNIT}")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    systemctl("disable", "--now", UNIT, check=False)
    change_settings(claude_settings_path(args.claude_dir), without_hooks, args.yes)
    target = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / UNIT
    target.unlink(missing_ok=True)
    systemctl("daemon-reload", check=False)
    print("removed. The clock keeps its last picture until you pick a theme, or run: deskclock restore")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from .service import run

    return run(load_config())


def cmd_restore(args: argparse.Namespace) -> int:
    from .clock import Album, Clock
    from .service import Service

    config = load_config()
    clock = Clock(config.clock)
    Service(config, Album(clock), clock).restore()
    return 0


def team_count(text: str) -> int:
    """The --team option: a whole number, no smaller than the team screen ever shows."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < model.TEAM_FROM:
        raise argparse.ArgumentTypeError(f"the team screen shows {model.TEAM_FROM} or more sessions, not {value}")
    return value


def cmd_preview(args: argparse.Namespace) -> int:
    from .render import frame, render

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    used = [int(v) for v in args.used.split(",")] if args.used else [43, 15]
    rows = (model.Row(used[0], "2H"), model.Row(used[1] if len(used) > 1 else 15, "5D"))
    known = (*model.ALL_ACTIVITIES, model.AT_WORK)
    activities = known if args.activity == "all" else (args.activity.upper().replace("_", " "),)
    for activity in activities:
        if activity not in known:
            print(f"unknown activity {activity!r}; one of: {', '.join(known)}", file=sys.stderr)
            return 2
        if activity == model.AT_WORK:  # the team screen: no project, the number of sessions at work
            screen = model.Screen(activity, "", args.waiting, *rows, team=args.team)
        else:
            screen = model.Screen(activity, args.project, args.waiting, *rows)
        stem = out / activity.lower().replace(" ", "-")
        data = render(screen)
        stem.with_suffix(".gif").write_bytes(data)
        frame(screen, 24).save(stem.with_suffix(".png"))
        print(f"{stem}.gif  {len(data) / 1024:.0f} KB")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    ok = True
    try:
        config = load_config()
        print(f"config: {config_path()} (clock {config.clock})")
    except (OSError, ValueError) as error:
        print(f"config: missing or invalid ({error})")
        return 1
    from .clock import Clock, ClockError

    try:
        name, version = Clock(config.clock).model()
        print(f"clock: {name} {version}")
    except ClockError as error:
        ok = False
        print(f"clock: not reachable ({error})")
    settings = claude_settings_path(args.claude_dir)
    data = json.loads(settings.read_text()) if settings.exists() else {}
    have = [e for e in HOOK_EVENTS if any(ours(x) for x in data.get("hooks", {}).get(e, []))]
    status = MARK in str(data.get("statusLine", {}).get("command", ""))
    print(f"hooks: {len(have)} of {len(HOOK_EVENTS)} in {settings}; status line: {'ours' if status else 'not ours'}")
    ok = ok and len(have) == len(HOOK_EVENTS) and status
    runtime = model.runtime_dir()
    sessions = list((runtime / "sessions").glob("*.json")) if (runtime / "sessions").is_dir() else []
    usage = "known" if model.usage_path().exists() else "not yet"
    print(f"runtime: {runtime} ({len(sessions)} session file(s); usage {usage})")
    active = systemctl("is-active", UNIT, check=False).stdout.strip()
    print(f"service: {active}")
    return 0 if ok and active == "active" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskclock", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="run the clock service (systemd starts this)").set_defaults(func=cmd_run)
    setup = sub.add_parser("setup", help="write the config, install the service and add the Claude Code hooks")
    setup.add_argument("--clock", help="the clock's address, http://<its IP>")
    setup.add_argument("--hide-project", action="store_true", help="don't show the project's folder name")
    setup.add_argument("--claude-dir", type=Path, help="Claude Code's config folder (default ~/.claude)")
    setup.add_argument("--start", action="store_true", help="also enable and start the service")
    setup.add_argument("--yes", action="store_true", help="don't ask before changing settings.json")
    setup.set_defaults(func=cmd_setup)
    uninstall = sub.add_parser("uninstall", help="stop the service and remove exactly what setup added")
    uninstall.add_argument("--claude-dir", type=Path)
    uninstall.add_argument("--yes", action="store_true")
    uninstall.set_defaults(func=cmd_uninstall)
    sub.add_parser("restore", help="give the clock back the theme it had before").set_defaults(func=cmd_restore)
    preview = sub.add_parser("preview", help="render pictures to files, without the clock")
    preview.add_argument("activity", help="an activity such as reading or needs_you, at_work for the team, or 'all'")
    preview.add_argument("--used", help="5-hour and weekly %% used, e.g. 43,15")
    preview.add_argument("--project", default="my-project")
    preview.add_argument("--waiting", type=int, default=0)
    preview.add_argument("--team", type=team_count, default=4, help="sessions at work, for at_work (the team screen)")
    preview.add_argument("--out", default="preview")
    preview.set_defaults(func=cmd_preview)
    doctor = sub.add_parser("doctor", help="check the config, the clock, the hooks and the service")
    doctor.add_argument("--claude-dir", type=Path)
    doctor.set_defaults(func=cmd_doctor)
    args = parser.parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
