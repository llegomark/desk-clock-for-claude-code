"""The service's settings: ~/.config/deskclock/config.toml (the clock's address and a few choices)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "deskclock" / "config.toml"


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "deskclock"


@dataclass(frozen=True)
class Config:
    clock: str  # http://<private IP>
    show_project: bool = True
    # Past the target, a new activity word waits; the numbers, the countdowns, the badge, YOUR TURN and the end of a
    # screen that would mislead are still sent. Past the cap, only a new alert and an alert's end are sent.
    uploads_per_hour: int = 60
    max_uploads_per_hour: int = 120  # in the file, at least uploads_per_hour (by default the larger of it and 120)
    scan: bool = False  # when the clock doesn't answer, look for it on the local network (and save where it is)


def load(path: Path | None = None) -> Config:
    """The config, checked: a bad value is named rather than half-used."""
    from .clock import check_address

    path = path or config_path()
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    clock = raw.get("clock")
    if not isinstance(clock, str) or not clock:
        raise ValueError(f'{path}: set clock = "http://<the clock\'s IP>"')
    try:
        clock = check_address(clock)
    except ValueError as error:
        raise ValueError(f"{path}: the clock's address: {error}") from None
    show_project = raw.get("show_project", True)
    if not isinstance(show_project, bool):
        raise ValueError(f"{path}: show_project must be true or false, not {show_project!r}")
    scan = raw.get("scan", False)
    if not isinstance(scan, bool):
        raise ValueError(f"{path}: scan must be true or false, not {scan!r}")
    target = _count(raw, "uploads_per_hour", 60, path)
    cap = _count(raw, "max_uploads_per_hour", max(120, target), path)
    if cap < target:
        raise ValueError(f"{path}: max_uploads_per_hour ({cap}) must be at least uploads_per_hour ({target})")
    return Config(clock=clock, show_project=show_project, scan=scan, uploads_per_hour=target, max_uploads_per_hour=cap)


def _count(raw: dict[str, object], key: str, default: int, path: Path) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{path}: {key} must be a whole number of at least 1, not {value!r}")
    return value


def write(config: Config, path: Path | None = None) -> Path:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    text = (
        "# Desk clock for Claude Code\n"
        f'clock = "{config.clock}"\n'
        f"show_project = {'true' if config.show_project else 'false'}\n"
        f"scan = {'true' if config.scan else 'false'}\n"
        f"uploads_per_hour = {config.uploads_per_hour}\n"
        f"max_uploads_per_hour = {config.max_uploads_per_hour}\n"
    )
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)  # owner-only from the start
    try:
        with os.fdopen(fd, "w") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(text)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path
