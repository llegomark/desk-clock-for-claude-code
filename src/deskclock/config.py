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
    uploads_per_hour: int = 60  # soft target: past it, only what is on screen and the alerts are refreshed
    max_uploads_per_hour: int = 120  # hard cap: past it, only the alerts are sent


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    clock = raw.get("clock")
    if not isinstance(clock, str) or not clock:
        raise ValueError(f'{path}: set clock = "http://<the clock\'s IP>"')
    return Config(
        clock=clock.rstrip("/"),
        show_project=bool(raw.get("show_project", True)),
        uploads_per_hour=int(raw.get("uploads_per_hour", 60)),
        max_uploads_per_hour=int(raw.get("max_uploads_per_hour", 120)),
    )


def write(config: Config, path: Path | None = None) -> Path:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    text = (
        "# Desk clock for Claude Code\n"
        f'clock = "{config.clock}"\n'
        f"show_project = {'true' if config.show_project else 'false'}\n"
        f"uploads_per_hour = {config.uploads_per_hour}\n"
        f"max_uploads_per_hour = {config.max_uploads_per_hour}\n"
    )
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(text)
    tmp.chmod(0o600)
    tmp.replace(path)
    return path
