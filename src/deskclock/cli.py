"""`deskclock`: run the clock service, preview pictures, and set up or remove the Claude Code hooks."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from . import model
from .config import Config, config_path, state_dir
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
LABEL = "local.deskclock"  # the launchd job's name on macOS


def systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """`systemctl --user <args>`, by absolute path, with fixed arguments only."""
    exe = shutil.which("systemctl") or "/usr/bin/systemctl"
    return subprocess.run([exe, "--user", *args], check=check, capture_output=True, text=True)  # noqa: S603


def is_macos() -> bool:
    """macOS runs the service as a launchd LaunchAgent; everything else as a systemd user unit."""
    return sys.platform == "darwin"


def launchctl(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """`launchctl <args>`, by absolute path, with fixed arguments only."""
    exe = shutil.which("launchctl") or "/bin/launchctl"
    return subprocess.run([exe, *args], check=check, capture_output=True, text=True)  # noqa: S603


def launch_domain() -> str:
    return f"gui/{os.getuid()}"


def launch_target() -> str:
    return f"{launch_domain()}/{LABEL}"


def reporter_command(mode: str) -> str:
    return f"{shlex.quote(sys.executable)} -I {MARK} {mode}"


def claude_settings_path(claude_dir: Path | None = None) -> Path:
    """Claude Code's user settings: in --claude-dir, else $CLAUDE_CONFIG_DIR, else ~/.claude."""
    base = claude_dir or Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return base / "settings.json"


def _our_hook(hook: Any) -> bool:
    return isinstance(hook, dict) and MARK in str(hook.get("command", ""))


def ours(entry: Any) -> bool:
    """Whether a settings.json hooks entry holds a hook of ours."""
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    return isinstance(hooks, list) and any(_our_hook(h) for h in hooks)


def _without_ours(entries: list[Any]) -> list[Any]:
    """The entries with our hooks taken out of them; an entry left with no hooks goes, any other stays."""
    kept: list[Any] = []
    for entry in entries:
        if not ours(entry):
            kept.append(entry)
            continue
        rest = [h for h in entry["hooks"] if not _our_hook(h)]
        if rest:
            kept.append({**entry, "hooks": rest})
    return kept


def with_hooks(settings: dict[str, Any]) -> dict[str, Any]:
    """`settings` with our hooks and status line added (and any older copy of ours replaced); nothing else touched."""
    result = cast(dict[str, Any], json.loads(json.dumps(settings)))
    hooks = result.setdefault("hooks", {})
    for event in HOOK_EVENTS:
        entries = _without_ours(hooks.get(event, []))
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
    """`settings` with exactly what with_hooks() added taken away."""
    result = cast(dict[str, Any], json.loads(json.dumps(settings)))
    hooks = result.get("hooks", {})
    for event in list(hooks):
        kept = _without_ours(hooks[event])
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


class SettingsError(ValueError):
    """settings.json can't be changed safely: it isn't valid JSON, or not shaped as Claude Code reads it."""


def read_settings(path: Path) -> tuple[str, dict[str, Any]]:
    """The text of settings.json and what it holds ("" and {} when there is none). Raises SettingsError, naming the
    file, when it is not something we can safely change."""
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    except (OSError, UnicodeDecodeError) as error:
        raise SettingsError(f"{path}: can't read it ({error})") from None
    if not text.strip():
        return text, {}
    try:
        data = json.loads(text)
    except ValueError as error:
        raise SettingsError(f"{path} isn't valid JSON ({error}): fix it first") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold a JSON object")
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise SettingsError(f'{path}: "hooks" must be an object')
    for event, entries in hooks.items():
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise SettingsError(f'{path}: hooks "{event}" must be a list of objects')
    return text, data


def _indent(text: str) -> int | str:
    """The indent the file already uses (a number of spaces, or a tab), so a rewrite changes only what it must."""
    for line in text.splitlines()[1:]:
        body = line.lstrip(" \t")
        if body and len(body) < len(line):
            lead = line[: len(line) - len(body)]
            return "\t" if lead.startswith("\t") else len(lead)
    return 2


def change_settings(path: Path, change: Any, yes: bool) -> bool:
    """Show the change to settings.json as a diff of its text, ask (unless `yes`), and write it: through a symlink to
    the file it points at, in the file's own indent and characters, and only if no one changed the file meanwhile.
    True when the settings end up as asked (or already were)."""
    try:
        text, before = read_settings(path)
    except SettingsError as error:
        print(error, file=sys.stderr)
        return False
    status = before.get("statusLine")
    if change is with_hooks and isinstance(status, dict) and MARK not in str(status.get("command", "")):
        print(f"{path} already has a status line of its own; remove it first if you want ours.", file=sys.stderr)
        return False
    after = change(before)
    if after == before:
        print(f"{path}: nothing to change")
        return True
    new_text = json.dumps(after, indent=_indent(text), ensure_ascii=False) + "\n"
    print("\n".join(difflib.unified_diff(text.splitlines(), new_text.splitlines(), str(path), str(path), lineterm="")))
    if not yes and input(f"Write these changes to {path}? [y/N] ").strip().lower() != "y":
        print("left unchanged")
        return False
    try:
        unchanged = (path.read_text(encoding="utf-8") if path.exists() else "") == text
    except (OSError, UnicodeDecodeError):
        unchanged = False
    if not unchanged:
        print(f"{path} changed while you were reading the diff: left as it is now. Run this again.", file=sys.stderr)
        return False
    try:
        _write_settings(path.resolve() if path.is_symlink() else path, new_text)
    except OSError as error:
        print(f"{path}: can't write it ({error}): left unchanged", file=sys.stderr)
        return False
    print(f"updated {path}")
    return True


def _write_settings(target: Path, text: str) -> None:
    """Replace `target` atomically, keeping its mode (0600 for a new file), never readable by others meanwhile."""
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o600
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = target.with_name(f".{target.name}.deskclock-{os.getpid()}-{os.urandom(4).hex()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode & 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            os.fchmod(file.fileno(), mode)
            file.write(text)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def unit_text() -> str:
    """The systemd user unit shipped in the package, pointing at this install's `deskclock` and its state folder.

    `%` is doubled, as systemd reads it as a specifier. A state folder with a space or a quote in its name isn't
    named at all: StateDirectory= then has to do (it does on systemd 254 and later)."""
    from importlib.resources import files

    exe = shlex.quote(str(Path(sys.executable).parent / "deskclock")).replace("%", "%%")
    state = str(state_dir())
    lines = []
    for line in (files("deskclock") / UNIT).read_text().splitlines(keepends=True):
        if "@STATE@" in line:
            if any(c.isspace() or c in "\"'\\" for c in state):
                continue
            line = line.replace("@STATE@", state.replace("%", "%%"))
        lines.append(line.replace("@DESKCLOCK@", exe))
    return "".join(lines)


def unit_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / UNIT


def agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def log_path() -> Path:
    return state_dir() / "deskclock.log"


def agent_text() -> bytes:
    """The LaunchAgent property list: runs `deskclock run` at login and again if it fails, logging to the state folder.

    launchd can't leave out one exit status, so a bad config (exit 2) is retried too, no more than every 30 seconds."""
    exe = str(Path(sys.executable).parent / "deskclock")
    agent = {
        "Label": LABEL,
        "ProgramArguments": [exe, "run"],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "ProcessType": "Background",
        "StandardOutPath": str(log_path()),
        "StandardErrorPath": str(log_path()),
    }
    return plistlib.dumps(agent)


def installed_path() -> Path:
    """Where this platform keeps the service definition."""
    return agent_path() if is_macos() else unit_path()


def install_unit() -> None:
    target = installed_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)  # the service writes only there
    if is_macos():
        target.write_bytes(agent_text())
    else:
        target.write_text(unit_text())
        systemctl("daemon-reload")
    print(f"installed {target}")


def service_active() -> bool:
    if is_macos():
        shown = launchctl("print", launch_target(), check=False)
        return shown.returncode == 0 and "state = running" in shown.stdout
    return systemctl("is-active", UNIT, check=False).stdout.strip() == "active"


def service_state() -> str:
    """What `deskclock doctor` reports: "active" when the service runs."""
    if is_macos():
        if service_active():
            return "active"
        return "not running" if agent_path().exists() else "not installed"
    return systemctl("is-active", UNIT, check=False).stdout.strip()


def service_restart() -> None:
    if is_macos():
        launchctl("kickstart", "-k", launch_target())
    else:
        systemctl("restart", UNIT)


def service_enable(now: bool) -> None:
    """Start the service at every login, and now too if `now`."""
    if is_macos():
        launchctl("enable", launch_target())
        if now and not service_active():
            launchctl("bootstrap", launch_domain(), str(agent_path()))
    else:
        systemctl("enable", *(["--now"] if now else []), UNIT)


def service_stop() -> subprocess.CompletedProcess[str]:
    """Stop the service (SIGTERM, which gives the clock its settings back)."""
    if is_macos():
        return launchctl("bootout", launch_target(), check=False)
    return systemctl("stop", UNIT, check=False)


def start_hint() -> str:
    if is_macos():
        return f"launchctl enable {launch_target()} && launchctl bootstrap {launch_domain()} {agent_path()}"
    return f"systemctl --user enable --now {UNIT}"


def restart_hint() -> str:
    if is_macos():
        return f"launchctl bootstrap {launch_domain()} {agent_path()}"
    return f"systemctl --user start {UNIT}"


def remove_service() -> None:
    """Stop the service, keep it from starting again, and remove what setup installed for it."""
    if is_macos():
        launchctl("bootout", launch_target(), check=False)
        agent_path().unlink(missing_ok=True)
        log_path().unlink(missing_ok=True)
        launchctl("enable", launch_target(), check=False)  # forget a "disabled" mark left by setup
    else:
        systemctl("disable", "--now", UNIT, check=False)
        unit_path().unlink(missing_ok=True)
        systemctl("daemon-reload", check=False)


def _existing_config() -> Config | None:
    if not config_path().exists():
        return None
    try:
        return load_config()
    except (OSError, ValueError) as error:
        print(f"the config there is not usable, so it will be written afresh: {error}", file=sys.stderr)
        return None


def cmd_setup(args: argparse.Namespace) -> int:
    """Check the clock, add the hooks, then write the config and the unit. Only what is asked for changes: a choice
    already in the config stays unless an option changes it."""
    from .clock import Clock, ClockError

    existing = _existing_config()
    address = args.clock or (existing.clock if existing else None)
    if not address:
        print("give the clock's address: deskclock setup --clock http://192.168.x.y", file=sys.stderr)
        return 2
    try:
        clock = Clock(address)
    except ValueError as error:
        print(f"the clock's address {address!r}: {error}", file=sys.stderr)
        return 2
    try:
        name, version = clock.model()
    except ClockError as error:
        print(f"can't reach the clock at {clock.base_url}: {error}", file=sys.stderr)
        return 1
    print(f"found {name} {version} at {clock.base_url}")
    config = existing or Config(clock.base_url)
    show_project = False if args.hide_project else True if args.show_project else config.show_project
    config = replace(config, clock=clock.base_url, show_project=show_project)
    if not change_settings(claude_settings_path(args.claude_dir), with_hooks, args.yes):
        print("setup stopped: the hooks were not added, so nothing else was changed", file=sys.stderr)
        return 1
    print(f"wrote {write_config(config)}")
    install_unit()
    if service_active():
        service_restart()
        print("restarted the service, so it uses the new settings")
        if args.start:
            service_enable(now=False)
    elif args.start:
        service_enable(now=True)
    else:
        if is_macos():  # a LaunchAgent starts at the next login by itself: keep it off until asked for
            launchctl("disable", launch_target(), check=False)
        print(f"start it with: {start_hint()}")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    """Stop the service (which gives the clock its own settings back), take our hooks out, remove the unit, give the
    clock its settings back if the service didn't, and remove our pictures from the clock."""
    from .clock import Clock, ClockError, remove_our_pictures

    # Stop the service first (it gives the clock its settings back as it stops), then the hooks, then the files.
    if is_macos():
        launchctl("bootout", launch_target(), check=False)
    else:
        systemctl("disable", "--now", UNIT, check=False)
    removed_hooks = change_settings(claude_settings_path(args.claude_dir), without_hooks, args.yes)
    remove_service()
    try:
        config = load_config()
    except (OSError, ValueError) as error:
        print(f"no usable config ({error}): if the clock still shows our pictures, pick a theme on it", file=sys.stderr)
        return 1
    if not put_settings_back(config):
        print("run `deskclock uninstall` again once the clock can be reached", file=sys.stderr)
        return 1
    try:
        count = remove_our_pictures(Clock(config.clock))
        print(f"removed {count} of our pictures from the clock")
    except (ValueError, ClockError) as error:
        print(f"our pictures are still on the clock ({error}); run `deskclock uninstall` again to remove them")
    return 0 if removed_hooks else 1


def put_settings_back(config: Config) -> bool:
    """Give the clock the settings the service saved when it took the clock over, if they are still to be put back
    (the service puts them back itself when it stops, if it can reach the clock). False when that failed."""
    from .clock import Album, Clock, ClockError
    from .service import Service

    clock = Clock(config.clock)
    service = Service(config, Album(clock), clock)
    if service.saved_settings() is None:
        print("the clock has its own theme and settings: none are waiting to be put back")
        return True
    try:
        service.restore()
    except (OSError, ClockError) as error:
        print(f"couldn't give the clock its settings back: {error}", file=sys.stderr)
        return False
    print("gave the clock its own theme and settings back")
    return True


def cmd_run(args: argparse.Namespace) -> int:
    from .service import run

    try:
        config = load_config()
    except (OSError, ValueError) as error:
        print(f"deskclock: {error}", file=sys.stderr)
        return 2  # the unit doesn't restart on this: the config needs fixing first
    return run(config)


def cmd_restore(args: argparse.Namespace) -> int:
    """Give the clock its own settings back: stop the service (which does that itself as it stops), then put them
    back here if it couldn't."""
    if service_active():
        stopped = service_stop()
        if stopped.returncode != 0:
            print(f"couldn't stop the service: {stopped.stderr.strip()}", file=sys.stderr)
            return 1
        print(f"stopped the service (start it again with: {restart_hint()})")
    try:
        config = load_config()
    except (OSError, ValueError) as error:
        print(f"couldn't give the clock its settings back: {error}", file=sys.stderr)
        return 1
    return 0 if put_settings_back(config) else 1


def team_count(text: str) -> int:
    """The --team option: a whole number, no smaller than the team screen ever shows."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < model.TEAM_FROM:
        raise argparse.ArgumentTypeError(f"the team screen shows {model.TEAM_FROM} or more sessions, not {value}")
    return value


def percentages(text: str) -> list[int]:
    """The --used option: one or two whole percentages, 0 to 100, such as 43,15."""
    parts = text.split(",")
    try:
        values = [int(part) for part in parts]
    except ValueError:
        values = []
    if not 1 <= len(parts) <= 2 or len(values) != len(parts) or not all(0 <= v <= 100 for v in values):
        raise argparse.ArgumentTypeError(f"give one or two percentages from 0 to 100, such as 43,15: not {text!r}")
    return values


def cmd_preview(args: argparse.Namespace) -> int:
    from .render import frame, render

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    used = args.used or [43, 15]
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
    try:
        _, data = read_settings(settings)
    except SettingsError as error:
        print(f"hooks: can't read them ({error})")
        return 1
    hooks = data.get("hooks", {})
    have = [e for e in HOOK_EVENTS if any(ours(x) for x in hooks.get(e, []))]
    status = data.get("statusLine")
    status_command = str(status.get("command", "")) if isinstance(status, dict) else ""
    status_ours = MARK in status_command
    print(
        f"hooks: {len(have)} of {len(HOOK_EVENTS)} in {settings}; status line: {'ours' if status_ours else 'not ours'}"
    )
    ok = ok and len(have) == len(HOOK_EVENTS) and status_ours
    commands = [status_command] + [
        str(h.get("command", "")) for e in have for x in hooks[e] if ours(x) for h in x["hooks"] if _our_hook(h)
    ]
    for python in sorted({_interpreter(c) for c in commands if MARK in c}):
        if not (Path(python).is_file() and os.access(python, os.X_OK)):
            ok = False
            print(f"hooks: their Python {python} is missing: run `deskclock setup` again")
    runtime = model.runtime_dir()
    sessions = list((runtime / "sessions").glob("*.json")) if (runtime / "sessions").is_dir() else []
    usage = "known" if model.usage_path().exists() else "not yet"
    print(f"runtime: {runtime} ({len(sessions)} session file(s); usage {usage})")
    active = service_state()
    print(f"service: {active}")
    if is_macos() and not agent_path().exists():
        print(f"service: {agent_path()} is missing: run `deskclock setup` again")
    return 0 if ok and active == "active" else 1


def _interpreter(command: str) -> str:
    try:
        words = shlex.split(command)
    except ValueError:
        return command
    return words[0] if words else command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskclock", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="run the clock service (systemd or launchd starts this)").set_defaults(func=cmd_run)
    setup = sub.add_parser("setup", help="write the config, install the service and add the Claude Code hooks")
    setup.add_argument("--clock", help="the clock's address, http://<its IP>")
    names = setup.add_mutually_exclusive_group()
    names.add_argument("--hide-project", action="store_true", help="don't show the project's folder name")
    names.add_argument("--show-project", action="store_true", help="show it again (the default for a new setup)")
    setup.add_argument(
        "--claude-dir", type=Path, help="Claude Code's config folder (default $CLAUDE_CONFIG_DIR, else ~/.claude)"
    )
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
    preview.add_argument("--used", type=percentages, help="5-hour and weekly %% used, e.g. 43,15")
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
