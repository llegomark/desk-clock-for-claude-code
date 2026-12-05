"""The reporter that Claude Code runs from its hooks and its status line.

    <venv>/bin/python -I -m deskclock.report hook        every hook event (registered async: it never blocks Claude)
    <venv>/bin/python -I -m deskclock.report statusline  after each assistant message; prints the usage line

It reads the JSON payload on stdin and keeps only an activity word, the project folder name, times and usage
numbers, in owner-only files in the runtime folder (formats in ``deskclock.model``). Commands, paths, prompts, file
contents and messages are looked at in memory and never written. It uses the standard library and
``deskclock.model`` only, opens no network connection, starts no process and reads no file but its own.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import stat
import sys
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from deskclock.model import (
    ALERTS,
    ALL_ACTIVITIES,
    BROWSING,
    BUILDING,
    CHECKING,
    COMMITTING,
    DELEGATING,
    EDITING,
    ERROR,
    INSTALLING,
    LIMIT,
    NEEDS_YOU,
    OOPS,
    PLANNING,
    PUSHING,
    QUESTION,
    READING,
    READY,
    RESTING,
    REVIEWING,
    RUNNING,
    SCHEMA,
    SEARCHING,
    TESTING,
    THINKING,
    TIDYING,
    WORKING,
    WRITING,
    YOUR_TURN,
    runtime_dir,
    sessions_dir,
    usage_path,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from typing import IO

MAX_INPUT_BYTES = 16 * 1024 * 1024  # a Write tool's content can be huge; past this the JSON isn't parsed
SALVAGE_BYTES = 64 * 1024  # unparsable input: look for the common fields here (they come first in a payload)
MAX_COMMAND_CHARS = 100_000  # a longer Bash command is judged by its start
ORDER_SLACK = 2.0  # an event this much older than the one saved lost the race to the lock: it changes nothing
ALERT_GRACE = 2.0  # the asking agent's other tools starting this soon after its alert were started with it
WAITING = "usage: waiting for first reply"

_READ_LIMIT = 64 * 1024  # our own files are tiny
_MAX_RESETS_AT = 10**11  # larger is not a Unix time in seconds


# --- Bash commands ---------------------------------------------------------------------------------------------

# The strongest match in a compound command wins, in this order.
STRENGTH = (PUSHING, COMMITTING, TESTING, CHECKING, BUILDING, INSTALLING, REVIEWING, RUNNING)

_RUNNER = r"(?:npm|pnpm|yarn|bun|composer|make|just)"  # tools whose next word names a project script

# (activity, pattern), strongest first. A pattern matches the start of a simple command's words as reduced by
# command_words() ("git -C x commit" is "git commit", "npm run test:e2e" is "npm test:e2e"), up to a word's end.
_BASH_TABLE: tuple[tuple[str, str], ...] = (
    (PUSHING, r"git push|gh pr (?:create|merge)"),
    (COMMITTING, r"git commit"),
    (TESTING, r"pytest|py\.test|unittest|tox|nox|phpunit|paratest|pest|vitest|jest|mocha|playwright test"),
    (TESTING, r"cargo (?:test|nextest)|go test|deno test|" + _RUNNER + r" (?:test|e2e)\S*"),
    (CHECKING, r"\S*lint\S*|ruff|d?mypy|(?:based)?pyright|tsc|vue-tsc|svelte-check|phpstan|psalm|phpcs|phpcbf"),
    (CHECKING, r"shellcheck|prettier|black|isort|biome|go vet|gofmt|cargo (?:check|clippy|fmt)"),
    (CHECKING, _RUNNER + r" (?:\S*lint\S*|check\S*|fix\S*|format\S*|fmt|typecheck|type-check)"),
    (BUILDING, r"make|cmake|ninja|build|build\.sh|(?:cargo|go|uv|docker|vite) build|webpack|tsup"),
    (BUILDING, _RUNNER + r" build\S*"),
    (INSTALLING, r"(?:npm|pnpm|yarn|bun) (?:install|i|ci|add)|pip3? install|uv (?:add|sync|lock|pip install)"),
    (INSTALLING, r"uv tool install|composer (?:install|require|update)|(?:cargo|go|gem|bundle|brew) install|go get"),
    (INSTALLING, r"pacman|yay|paru|apt|apt-get|dnf"),
    (REVIEWING, r"git (?:status|diff|log|show|blame)|gh pr (?:view|diff|checks)"),
)
_BASH_RULES = tuple((activity, re.compile(rf"(?:{pattern})(?=\s|$)")) for activity, pattern in _BASH_TABLE)

# Commands that run another command, with their options that take a value: `sudo -u root make` runs `make`.
_UVX_OPTIONS = frozenset({"--from", "--with", "--python", "-p", "--index"})
_WRAPPERS: dict[tuple[str, ...], frozenset[str]] = {
    ("sudo",): frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-T", "-U", "--user", "--group"}),
    ("doas",): frozenset({"-u", "-C"}),
    ("env",): frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}),
    ("time",): frozenset({"-f", "-o", "--format", "--output"}),
    ("nice",): frozenset({"-n", "--adjustment"}),
    ("nohup",): frozenset(),
    ("exec",): frozenset({"-a"}),
    ("command",): frozenset(),
    ("xargs",): frozenset({"-I", "-L", "-n", "-P", "-s", "-d", "-E", "-a"}),
    ("timeout",): frozenset({"-s", "-k", "--signal", "--kill-after"}),
    ("uv", "run"): frozenset(
        {"--with", "--with-editable", "--with-requirements", "--project", "--directory", "--python", "-p"}
        | {"--package", "--extra", "--group", "--env-file", "--index", "--from"}
    ),
    ("uv", "tool", "run"): _UVX_OPTIONS,
    ("uvx",): _UVX_OPTIONS,
    ("npx",): frozenset({"-p", "--package", "-c", "--call"}),
    ("pnpm", "exec"): frozenset(),
    ("pnpm", "dlx"): frozenset({"--package"}),
    ("yarn", "exec"): frozenset(),
    ("yarn", "dlx"): frozenset({"-p", "--package"}),
    ("bunx",): frozenset({"-p", "--package"}),
    ("bun", "x"): frozenset({"-p", "--package"}),
    ("poetry", "run"): frozenset(),
    ("pdm", "run"): frozenset(),
    ("bundle", "exec"): frozenset(),
}
_WRAPPER_ARGUMENTS: dict[tuple[str, ...], int] = {
    ("timeout",): 1
}  # positional arguments before the command: `timeout 30 make`

# Programs whose own options can come before the subcommand, with those that take a value: `git -C dir commit`.
_GLOBAL_OPTIONS: dict[str, frozenset[str]] = {
    "git": frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}),
    "npm": frozenset({"--prefix", "-w", "--workspace"}),
    "pnpm": frozenset({"-C", "--dir", "-F", "--filter"}),
    "yarn": frozenset({"--cwd"}),
    "bun": frozenset({"--cwd", "--filter"}),
    "composer": frozenset({"-d", "--working-dir"}),
    "make": frozenset({"-C", "-f", "-I", "-o", "-W", "--directory", "--file", "--makefile"}),
    "uv": frozenset({"--directory", "--project", "--cache-dir", "--config-file"}),
}
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})  # `npm run test` is `npm test`
_SHELLS = frozenset({"sh", "bash", "zsh", "dash"})
_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)?)?")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_SHELL_WORDS = frozenset({"!", "{", "}", "if", "then", "else", "elif", "do", "while", "until"})

_TOKEN = re.compile(
    r"""
      (?P<comment>(?<![^\s;&|()`])\#[^\n]*)                 # a comment starts a word
    | (?P<single>'[^']*'?)
    | (?P<double>"(?:[^"\\]|\\.)*"?)
    | (?P<escape>\\.?)                                      # backslash-newline continues the line
    | (?P<separator>&&|\|\||[;|\n()`]|(?<![<>])&(?![>&]))   # & in 2>&1 or &> is a redirection
    | (?P<space>[^\S\n]+)
    | (?P<text>[^\s'"\\;&|()`\#]+|.)
    """,
    re.VERBOSE | re.DOTALL,
)
_HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def bash_activity(command: str) -> str:
    """The activity a Bash command shows: the strongest of its simple commands (see STRENGTH)."""
    found = [
        simple_command_activity(command_words(words))
        for words in split_commands(drop_heredoc_bodies(command[:MAX_COMMAND_CHARS]))
    ]
    return min(found, key=STRENGTH.index, default=RUNNING)


def simple_command_activity(words: list[str]) -> str:
    """The activity of one reduced simple command: the first rule in the table that matches, else RUNNING."""
    text = " ".join(words[:6])
    for activity, pattern in _BASH_RULES:
        if pattern.match(text):
            return activity
    return RUNNING


def drop_heredoc_bodies(command: str) -> str:
    """Remove here-document bodies: their lines are data (a file being written, a message), not commands."""
    if "<<" not in command:
        return command
    kept: list[str] = []
    pending: list[str] = []  # delimiters of the bodies still to skip, in order
    for line in command.split("\n"):
        if pending:
            if line.strip() == pending[0]:
                pending.pop(0)
            continue
        kept.append(line)
        pending.extend(match.group(2) for match in _HEREDOC.finditer(line))
    return "\n".join(kept)


def split_commands(command: str) -> list[list[str]]:
    """Split shell text into simple commands, each a list of words with the quoting removed.

    Commands end at ; && || | & newlines, parentheses and backticks outside quotes. Comments are dropped.
    """
    commands: list[list[str]] = []
    words: list[str] = []
    word: str | None = None  # None between words
    for match in _TOKEN.finditer(command):
        kind, piece = match.lastgroup, match.group()
        if kind == "single":
            word = (word or "") + piece[1:].removesuffix("'")
        elif kind == "double":
            word = (word or "") + piece[1:].removesuffix('"').replace('\\"', '"')
        elif kind == "escape":
            if len(piece) == 2 and piece != "\\\n":
                word = (word or "") + piece[1]
        elif kind == "text":
            word = (word or "") + piece
        else:  # a space, a separator or a comment ends the word
            if word is not None:
                words.append(word)
                word = None
            if kind == "separator" and words:
                commands.append(words)
                words = []
    if word is not None:
        words.append(word)
    if words:
        commands.append(words)
    return commands


def command_words(words: list[str]) -> list[str]:
    """Reduce a simple command to the program that really runs, by its base name, and its arguments.

    Skips assignments, wrappers and the program's own leading options:
    `FOO=1 sudo uv run python -m pytest -q` becomes `pytest -q`, `git -C repo push` becomes `git push`.
    """
    for _ in range(10):  # wrappers nest, but not forever
        words = _without_prefixes(words)
        if not words:
            break
        words = _without_global_options([words[0].rsplit("/", 1)[-1], *words[1:]])
        inner = _unwrap(words)
        if inner is None:
            break
        words = inner
    return words


def _without_prefixes(words: list[str]) -> list[str]:
    """Drop leading `VAR=value` assignments and shell keywords (`if`, `then`, `!`, ...)."""
    start = 0
    while start < len(words) and (words[start] in _SHELL_WORDS or _ASSIGNMENT.match(words[start])):
        start += 1
    return words[start:]


def _skip_options(words: list[str], start: int, takes_value: frozenset[str]) -> int:
    """The index of the first word from `start` that is neither an option nor an option's value."""
    index = start
    while index < len(words) and words[index].startswith("-") and words[index] != "-":
        if words[index] == "--":
            return index + 1
        index += 2 if words[index] in takes_value else 1
    return index


def _without_global_options(words: list[str]) -> list[str]:
    program = words[0]
    if program in _GLOBAL_OPTIONS:
        words = [program, *words[_skip_options(words, 1, _GLOBAL_OPTIONS[program]) :]]
    if program in _SCRIPT_RUNNERS and words[1:2] in (["run"], ["run-script"]):
        words = [program, *words[2:]]
    return words


def _unwrap(words: list[str]) -> list[str] | None:
    """The command that `words` runs on its behalf, or None when `words` is that command itself."""
    for wrapper, takes_value in _WRAPPERS.items():
        if tuple(words[: len(wrapper)]) == wrapper:
            start = _skip_options(words, len(wrapper), takes_value)
            return words[start + _WRAPPER_ARGUMENTS.get(wrapper, 0) :]
    if _PYTHON.fullmatch(words[0]):
        return _python_module(words)
    if words[0] in _SHELLS:
        return _shell_script(words)
    return None


def _python_module(words: list[str]) -> list[str] | None:
    """`python -m pytest -q` runs `pytest -q`. Inline code (`-c`) runs nothing we can name; a script stays python."""
    index = 1
    while index < len(words) and words[index].startswith("-"):
        if words[index] == "-m":
            return words[index + 1 :]
        if words[index] == "-c":
            return []
        index += 2 if words[index] in ("-W", "-X") else 1
    return None


def _shell_script(words: list[str]) -> list[str]:
    """`bash -x ./build.sh` runs `./build.sh`. A command string (`bash -c '...'`) is not looked into."""
    index = 1
    while index < len(words) and words[index].startswith("-"):
        if not words[index].startswith("--") and "c" in words[index]:
            return []
        index += 1
    return words[index:]


# --- tools and events ------------------------------------------------------------------------------------------

TOOL_ACTIVITIES: dict[str, str] = {
    "Read": READING,
    "NotebookRead": READING,
    "Grep": SEARCHING,
    "Glob": SEARCHING,
    "LS": SEARCHING,
    "ToolSearch": SEARCHING,
    "LSP": SEARCHING,
    "Write": WRITING,
    "Edit": EDITING,
    "MultiEdit": EDITING,
    "NotebookEdit": EDITING,
    "WebFetch": BROWSING,
    "WebSearch": BROWSING,
    "Agent": DELEGATING,
    "Task": DELEGATING,  # the Agent tool's former name; other Task* and Todo* tools are PLANNING
    "EnterPlanMode": PLANNING,
    "AskUserQuestion": QUESTION,
    "ExitPlanMode": QUESTION,
    "BashOutput": RUNNING,
    "KillShell": RUNNING,
    "TaskOutput": RUNNING,
    "TaskStop": RUNNING,
}
_BROWSER_WORDS = ("browse", "playwright", "puppeteer", "chrome", "firefox", "selenium")  # in MCP tool names

EVENT_ACTIVITIES: dict[str, str] = {
    "UserPromptSubmit": THINKING,
    "PermissionRequest": NEEDS_YOU,
    "Elicitation": QUESTION,
    "Stop": YOUR_TURN,
    "SubagentStart": DELEGATING,
    "SubagentStop": THINKING,
    "PreCompact": TIDYING,
    "SessionStart": READY,
}
NOTIFICATION_ACTIVITIES: dict[str, str] = {
    "permission_prompt": NEEDS_YOU,
    "elicitation_dialog": QUESTION,
    "idle_prompt": YOUR_TURN,
}
_LIMIT_TEXT = re.compile(r"(?:rate|usage)[ _-]?limit", re.IGNORECASE)
_IDENTITY_FIELDS = frozenset({"session_id", "transcript_path", "cwd", "hook_event_name"})  # no evidence of a limit


def tool_activity(tool: str, tool_input: object, *, done: bool = False) -> str:
    """The activity of a tool call; `done` once it has run (PostToolUse)."""
    if tool == "Bash":
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        return bash_activity(command) if isinstance(command, str) else RUNNING
    activity = TOOL_ACTIVITIES.get(tool)
    if activity is None:
        if tool.startswith("mcp__"):
            activity = BROWSING if any(word in tool.lower() for word in _BROWSER_WORDS) else WORKING
        elif tool.startswith(("Todo", "Task")):
            activity = PLANNING
        else:
            activity = WORKING
    if done and activity == QUESTION:
        return THINKING  # answered: Claude carries on
    return activity


def event_activity(payload: Mapping[str, object]) -> str | None:
    """The activity a hook event sets, or None when it sets none (unknown events, other notifications, SessionEnd).

    PostToolUseFailure gives OOPS; the caller pairs it with the activity to go back to.
    """
    event = _text(payload, "hook_event_name")
    if event in ("PreToolUse", "PostToolUse"):
        return tool_activity(_text(payload, "tool_name"), payload.get("tool_input"), done=event == "PostToolUse")
    if event == "PostToolUseFailure":
        return YOUR_TURN if payload.get("is_interrupt") is True else OOPS
    if event == "Notification":
        return NOTIFICATION_ACTIVITIES.get(_text(payload, "notification_type") or _text(payload, "type"))
    if event == "StopFailure":
        details = [value for key, value in payload.items() if key not in _IDENTITY_FIELDS]
        return LIMIT if _mentions_limit(details) else ERROR
    return EVENT_ACTIVITIES.get(event)


def _mentions_limit(value: object) -> bool:
    """Whether any string inside `value` mentions a rate or usage limit."""
    stack: list[object] = [value]
    budget = 10_000
    while stack and budget:
        budget -= 1
        item = stack.pop()
        if isinstance(item, str):
            if _LIMIT_TEXT.search(item):
                return True
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._-]")


def project_name(cwd: str) -> str:
    """The base name of `cwd` as the clock shows it: [A-Za-z0-9._-] (others become '-'), at most 20 characters."""
    return _safe_name(cwd.rstrip("/").rsplit("/", 1)[-1])


def _safe_name(name: str) -> str:
    cut = _UNSAFE_NAME_CHARS.sub("-", name)[:20]
    return (cut.rstrip("-._") or cut) if len(name) > 20 else cut  # a name cut short doesn't end on a separator


# --- reading the payload ---------------------------------------------------------------------------------------

_SALVAGED_FIELDS = ("session_id", "cwd", "hook_event_name", "tool_name", "notification_type")


def read_input(stream: IO[bytes] | None) -> bytes:
    """At most MAX_INPUT_BYTES + 1 bytes: one more than the cap tells an oversized payload."""
    return b"" if stream is None else stream.read(MAX_INPUT_BYTES + 1)


def parse_payload(data: bytes) -> dict[str, object]:
    """The payload as a dict. When it isn't valid JSON (cut short, or over the cap), the leading fields only."""
    if len(data) <= MAX_INPUT_BYTES:
        try:
            value = json.loads(data)
        except (ValueError, RecursionError):
            value = None
        if isinstance(value, dict):
            return value
    return salvage_fields(data[:SALVAGE_BYTES])


def salvage_fields(head: bytes) -> dict[str, object]:
    """Pick the common string fields out of the start of a payload that can't be parsed.

    A Bash command is kept only if it is complete in `head`; otherwise the tool counts as RUNNING.
    """
    text = head.decode("utf-8", "replace")
    fields: dict[str, object] = {}
    for key in _SALVAGED_FIELDS:
        value = _string_field(text, key)
        if value is not None:
            fields[key] = value
    if fields.get("tool_name") == "Bash":
        command = _string_field(text, "command")
        if command is not None:
            fields["tool_input"] = {"command": command}
    return fields


def _string_field(text: str, key: str) -> str | None:
    """The first complete string value of `"key": "..."` in `text`."""
    match = re.search(rf'(?<!\\)"{key}"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
    if match is None:
        return None
    try:
        value: object = json.loads(f'"{match.group(1)}"')
    except ValueError:
        return None
    return value if isinstance(value, str) else None


def _text(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _number(value: object) -> float | None:
    """A finite JSON number as a float (booleans aren't numbers here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


# --- sessions --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Session:
    """One session file (format in deskclock.model)."""

    activity: str
    project: str
    at: float
    prev: str | None = None
    seen: float | None = None
    alert_by: str | None = None  # while an alert is up: the agent that raised it ("" for the session itself)
    alert_call: Call | None = None  # ...and the tool call it waits on, when known
    done_call: Call | None = None  # the tool call that finished last
    usage_key: str | None = None  # the usage windows this session's status line last reported
    reply_key: str | None = None  # ...and the reply they came with

    def to_json(self) -> dict[str, object]:
        return {
            "v": SCHEMA,
            "activity": self.activity,
            "project": self.project,
            "at": self.at,
            "prev": self.prev,
            "seen": self.seen,
            "alert_by": self.alert_by,
            "alert_call": self.alert_call.to_json() if self.alert_call else None,
            "done_call": self.done_call.to_json() if self.done_call else None,
            "usage_key": self.usage_key,
            "reply_key": self.reply_key,
        }

    @classmethod
    def from_json(cls, data: object) -> Session | None:
        """A session read back from its file, or None when the file is missing or not one of ours."""
        if not isinstance(data, dict) or type(data.get("v")) is not int or data.get("v") != SCHEMA:
            return None
        activity, at, prev, project = (
            data.get("activity"),
            _number(data.get("at")),
            data.get("prev"),
            data.get("project"),
        )
        if not isinstance(activity, str) or activity not in ALL_ACTIVITIES or at is None:
            return None
        return cls(
            activity=activity,
            project=_safe_name(project) if isinstance(project, str) else "",
            at=at,
            prev=prev if isinstance(prev, str) and prev in ALL_ACTIVITIES else None,
            seen=_number(data.get("seen")),
            alert_by=_key(data.get("alert_by"), empty=True),
            alert_call=Call.from_json(data.get("alert_call")),
            done_call=Call.from_json(data.get("done_call")),
            usage_key=_key(data.get("usage_key")),
            reply_key=_key(data.get("reply_key")),
        )


_KEY = re.compile(r"[0-9a-f]{16}")


def _key(value: object, *, empty: bool = False) -> str | None:
    """One of our hashed keys (or "" where that is allowed), else None."""
    if isinstance(value, str) and (_KEY.fullmatch(value) or (empty and value == "")):
        return value
    return None


@dataclass(frozen=True)
class Call:
    """Keys for a tool call: its agent and tool, the same with its input, and its tool_use_id when the event has one.

    PermissionRequest carries no tool_use_id, so the tool and its input are what tie a permission prompt to the
    tool's own events. A PostToolUse may carry other input than the prompt did: an AskUserQuestion's answers are
    added to it, and a PreToolUse hook may have changed it.
    """

    tool: str
    input: str
    use: str | None = None

    def same(self, other: Call | None) -> bool:
        """Whether `other` is this very call: by tool_use_id when both have one, else by tool and input."""
        if other is None:
            return False
        if self.use and other.use:
            return self.use == other.use
        return self.input == other.input

    def finished_by(self, other: Call | None) -> bool:
        """Whether the PostToolUse(Failure) call `other` is this one finishing: by tool_use_id when both have one,
        else by agent and tool, whatever the input became on the way."""
        if other is None:
            return False
        if self.use and other.use:
            return self.use == other.use
        return self.tool == other.tool

    def to_json(self) -> list[str | None]:
        return [self.tool, self.input, self.use]

    @classmethod
    def from_json(cls, data: object) -> Call | None:
        if not isinstance(data, list) or len(data) != 3:
            return None
        tool, call_input, use = _key(data[0]), _key(data[1]), _key(data[2])
        if tool is None or call_input is None or (use is None and data[2] is not None):
            return None
        return cls(tool, call_input, use)


def session_file_name(session_id: str) -> str:
    """`<sha256(session_id)[:16]>.json`: the raw id is never written."""
    return hashlib.sha256(session_id.encode("utf-8", "surrogatepass")).hexdigest()[:16] + ".json"


@dataclass(frozen=True)
class Event:
    """A hook event as the session file needs it: its name, the activity it sets, and who it comes from."""

    name: str
    activity: str
    agent: str  # a key for the helper agent the event comes from; "" for the session itself
    call: Call | None = None  # the tool call, for tool events and PermissionRequest
    detail: str = ""  # SessionStart's source, PreCompact's trigger


# Events that end what the owner was asked: the turn is over, or the owner has typed.
_ANSWERS_ANY_ALERT = frozenset({"UserPromptSubmit", "Stop", "StopFailure", "SessionStart", "PreCompact"})
_FINISHED = frozenset({"PostToolUse", "PostToolUseFailure"})


def after_event(old: Session | None, event: Event, project: str, now: float) -> Session | None:
    """The session once a hook event has happened, or None when the event changes nothing.

    - An alert stays up until it is answered (see _answers): hooks run in parallel and their writes can land in any
      order, and a helper agent can keep working while the owner is being asked something.
    - Any other event that lost the race to the lock against one up to ORDER_SLACK seconds newer is dropped. An
      alert is only when its own tool call has already finished: it must go up even if the call's PreToolUse got
      there first.
    - The idle reminder doesn't hide an ERROR or a LIMIT.
    - The project is the one first seen: Claude may `cd` within the session (the status line knows better).
    """
    alert = event.activity in ALERTS
    if old is not None:
        if not alert and 0 < old.at - now <= ORDER_SLACK:
            return None
        if alert and old.at > now and event.call is not None and event.call.finished_by(old.done_call):
            return None  # answered already
        if old.activity in ALERTS and not alert and not _answers(old, event, now):
            return None
        if alert and old.activity == event.activity and event.name == "Notification":
            return None  # a reminder of the alert that is up: keep it as it was raised
        if event.name == "Notification" and old.activity in (ERROR, LIMIT):
            return None
    activity, prev = event.activity, None
    if activity == OOPS:
        prev = _before_oops(old)
    elif event.name == "PreCompact" and event.detail == "auto":
        prev = THINKING  # Claude compacts in the middle of the work, then carries on
    elif event.name == "SessionStart" and event.detail == "compact":
        activity = old.prev if old is not None and old.activity == TIDYING and old.prev else READY
    return Session(
        activity=activity,
        project=old.project if old is not None and old.project else project,
        at=now,
        prev=prev,
        seen=old.seen if old else None,
        alert_by=event.agent if alert else None,
        alert_call=event.call if alert else None,
        done_call=event.call if event.name in _FINISHED else old.done_call if old else None,
        usage_key=old.usage_key if old else None,
        reply_key=old.reply_key if old else None,
    )


def _answers(old: Session, event: Event, now: float) -> bool:
    """Whether `event` answers the alert `old` shows.

    The end of the turn does, and so does the idle reminder. Otherwise only the agent that raised the alert can: its
    asking tool finishing (approved), its moving on to another tool (refused, with a word on what to do instead), or
    its finishing altogether. A tool it starts within ALERT_GRACE of the alert was started alongside the asking one
    (Claude runs some tools in parallel), so it is no answer. An alert saved without who raised it gives way to
    anything.
    """
    if event.name in _ANSWERS_ANY_ALERT or (event.name == "Notification" and event.activity == YOUR_TURN):
        return True
    if old.alert_by is None:
        return True
    if event.agent != old.alert_by:
        return False
    if event.name == "SubagentStop":
        return True
    asked = old.alert_call
    if event.name == "PreToolUse":
        return now - old.at >= ALERT_GRACE and (asked is None or not asked.same(event.call))
    if event.name in _FINISHED:
        return asked is None or asked.finished_by(event.call)
    return False


def _before_oops(old: Session | None) -> str | None:
    """What OOPS goes back to: the current activity, except that the failure has answered an alert."""
    if old is None:
        return None
    if old.activity == OOPS:
        return old.prev
    if old.activity in ALERTS:
        return THINKING
    return old.activity


def after_statusline(old: Session | None, project: str, now: float, report: Report) -> Session:
    """The session once its status line has run: seen now, with the project Claude was started in, and what it
    reported.

    It says nothing about an alert: the status line also runs on timers, so a run is no sign of an answer.
    """
    if old is None:
        return Session(READY, project, now, None, now, usage_key=report.windows, reply_key=report.reply)
    return replace(
        old,
        project=project or old.project,
        seen=now,
        usage_key=report.windows or old.usage_key,
        reply_key=report.reply or old.reply_key,
    )


def after_session_end(old: Session | None, now: float) -> Session | None:
    """RESTING, so that a status line still on its way can't bring the session back (the service tidies it away),
    nor its old numbers."""
    if old is None:
        return None
    return Session(RESTING, old.project, now, None, old.seen, usage_key=old.usage_key, reply_key=old.reply_key)


# --- usage -----------------------------------------------------------------------------------------------------

Windows = dict[str, tuple[float, int]]  # "five_hour"/"seven_day" -> (% used, resets_at)
_WINDOWS = (("five_hour", "5h"), ("seven_day", "wk"))


def rate_limit_windows(payload: Mapping[str, object]) -> Windows:
    """The usage windows in a status-line payload's `rate_limits`; only the well-formed ones."""
    limits = payload.get("rate_limits")
    return _windows(limits, "used_percentage") if isinstance(limits, dict) else {}


def usage_windows(data: object) -> Windows:
    """The usage windows saved in usage.json."""
    if not isinstance(data, dict) or data.get("v") != SCHEMA:
        return {}
    return _windows(data, "used")


def _windows(source: Mapping[str, object], used_key: str) -> Windows:
    windows: Windows = {}
    for key, _label in _WINDOWS:
        window = source.get(key)
        if not isinstance(window, dict):
            continue
        used, resets_at = _number(window.get(used_key)), _number(window.get("resets_at"))
        if used is None or resets_at is None or not 0 < resets_at < _MAX_RESETS_AT:
            continue
        windows[key] = (min(max(used, 0.0), 100.0), int(resets_at))
    return windows


def merge_usage(saved: Windows, fresh: Windows) -> Windows:
    """What usage.json should hold after a fresh report: the fresh windows, keeping saved windows the report lacks
    (Claude Code drops a window once it resets) and, within the same window, the higher number (two sessions'
    replies can arrive out of order)."""
    merged = dict(saved)
    for key, (used, resets_at) in fresh.items():
        old = saved.get(key)
        merged[key] = (max(used, old[0]), resets_at) if old is not None and old[1] == resets_at else (used, resets_at)
    return merged


@dataclass(frozen=True)
class Report:
    """Short keys for what a status-line run reports: its usage windows, and its session's last reply (how long the
    session has spent on API calls, which grows with every reply), when known."""

    windows: str | None = None
    reply: str | None = None

    @classmethod
    def of(cls, fresh: Windows, payload: Mapping[str, object]) -> Report:
        cost = payload.get("cost")
        api_ms = _number(cost.get("total_api_duration_ms")) if isinstance(cost, dict) else None
        return cls(
            windows=_hash(json.dumps(sorted(fresh.items()))) if fresh else None,
            reply=_hash(json.dumps(api_ms)) if fresh and api_ms is not None else None,
        )


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def usage_record(windows: Windows, now: float) -> dict[str, object]:
    """usage.json: only the windows present."""
    record: dict[str, object] = {"v": SCHEMA, "at": now}
    for key, (used, resets_at) in windows.items():
        record[key] = {"used": used, "resets_at": resets_at}
    return record


def format_usage(windows: Windows, now: float) -> str:
    """`5h 43% (2h10m) · wk 15% (5d 3h)`. Percentages use round(), as the clock does; a passed reset shows 0%."""
    parts = []
    for key, label in _WINDOWS:
        if key in windows:
            used, resets_at = windows[key]
            left = resets_at - now
            parts.append(f"{label} {round(used)}% ({time_left(left)})" if left > 0 else f"{label} 0% (reset)")
    return " · ".join(parts)


def time_left(seconds: float) -> str:
    """Time until a reset: `43m`, `2h10m` or `5d 3h`, never under a minute."""
    days, minutes = divmod(max(1, int(seconds // 60)), 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m"


# --- files -----------------------------------------------------------------------------------------------------


class Refused(Exception):
    """A folder we would use belongs to another user."""


def _open_private_dir(path: str | os.PathLike[str], dir_fd: int | None = None) -> int:
    """Open a folder only we may use: create it 0700, never through a symlink, refuse another user's, tighten it."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700, dir_fd=dir_fd)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid():
            raise Refused(f"refusing {os.fspath(path)}: it belongs to another user")
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_runtime_dir() -> int:
    path = runtime_dir()
    os.makedirs(path.parent, exist_ok=True)
    return _open_private_dir(path)


def _read_json(dir_fd: int, name: str) -> object:
    """A small JSON file of ours, or None when it is missing, not a regular file or not JSON. Never via a symlink."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = os.read(fd, _READ_LIMIT)
    finally:
        os.close(fd)
    try:
        value: object = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return value


def _write_json(dir_fd: int, name: str, record: Mapping[str, object]) -> None:
    """Replace a file atomically with owner-only (0600) JSON.

    The data goes to a temporary file in the same folder first, named so that readers skip it (it starts with "."
    and does not end in ".json"), and os.replace swaps it in. A symlink at `name` is replaced, never followed.
    """
    data = json.dumps(record, separators=(",", ":"), allow_nan=False).encode()
    temp = f".{name}.{os.getpid()}-{os.urandom(4).hex()}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dir_fd)
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
        finally:
            os.close(fd)
        os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=dir_fd)
        raise


@contextlib.contextmanager
def _locked_folders() -> Iterator[tuple[int, int]]:
    """The runtime and sessions folders, open, with the sessions folder locked: hooks and status lines run in
    parallel, so every read-change-write happens under this lock."""
    runtime_fd = _open_runtime_dir()
    try:
        sessions_fd = _open_private_dir(sessions_dir().name, dir_fd=runtime_fd)
        try:
            fcntl.flock(sessions_fd, fcntl.LOCK_EX)
            yield runtime_fd, sessions_fd
        finally:
            os.close(sessions_fd)
    finally:
        os.close(runtime_fd)


def _change_session(session_id: str, change: Callable[[Session | None], Session | None]) -> None:
    """Apply `change` to a session's file. A changed session is written; None leaves the file as it is."""
    name = session_file_name(session_id)
    with _locked_folders() as (_, sessions_fd):
        old = Session.from_json(_read_json(sessions_fd, name))
        new = change(old)
        if new is not None and new != old:
            _write_json(sessions_fd, name, new.to_json())


def _report_usage(session_id: str, fresh: Windows, report: Report, project: str, now: float) -> Windows:
    """Mark the session seen and save its usage if it is news; return what usage.json holds afterwards.

    A session's status line also re-runs on timers with the numbers of its last reply, which may be hours old by
    then (less a window that has since reset): those runs must not replace what a busier session has saved since,
    nor make old numbers look fresh. So usage.json changes only when the session reports windows it hasn't before
    (or there is no session), and is stamped anew only when that changes it or a new reply came.
    """
    with _locked_folders() as (runtime_fd, sessions_fd):
        saved = usage_windows(_read_json(runtime_fd, usage_path().name))
        old: Session | None = None
        name = session_file_name(session_id) if session_id else ""
        if name:
            old = Session.from_json(_read_json(sessions_fd, name))
        new_windows = report.windows is not None and (old is None or old.usage_key != report.windows)
        new_reply = report.reply is not None and (old is None or old.reply_key != report.reply)
        if new_windows or new_reply:
            merged = merge_usage(saved, fresh)
            if merged != saved or new_reply:
                saved = merged
                _write_json(runtime_fd, usage_path().name, usage_record(saved, now))
        if name:
            new = after_statusline(old, project, now, report)
            if new != old:
                _write_json(sessions_fd, name, new.to_json())
        return saved


# --- the two modes ---------------------------------------------------------------------------------------------


def run_hook(payload: Mapping[str, object], now: float) -> None:
    """Record a hook event in its session's file (SessionEnd rests it; unknown events change nothing)."""
    session_id = _text(payload, "session_id")
    if not session_id:
        return
    name = _text(payload, "hook_event_name")
    if name == "SessionEnd":
        _change_session(session_id, lambda old: after_session_end(old, now))
        return
    activity = event_activity(payload)
    if activity is None:
        return
    event = Event(
        name=name,
        activity=activity,
        agent=_agent_key(session_id, _text(payload, "agent_id")),
        call=_call(session_id, payload),
        detail=_text(payload, "source") if name == "SessionStart" else _text(payload, "trigger"),
    )
    project = project_name(_text(payload, "cwd"))
    _change_session(session_id, lambda old: after_event(old, event, project, now))


_TOOL_EVENTS = frozenset({"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest"})


def _agent_key(session_id: str, agent_id: str) -> str:
    """ "" for the session itself; for a helper agent, a key no one can turn back into its id."""
    return _secret_key(session_id, "agent", agent_id) if agent_id else ""


def _call(session_id: str, payload: Mapping[str, object]) -> Call | None:
    """The keys of the tool call an event is about (see Call); None for events that aren't about one."""
    if _text(payload, "hook_event_name") not in _TOOL_EVENTS:
        return None
    try:
        tool_input = json.dumps(payload.get("tool_input"), sort_keys=True, default=str)
    except (ValueError, RecursionError):
        tool_input = ""
    agent, tool, use = _text(payload, "agent_id"), _text(payload, "tool_name"), _text(payload, "tool_use_id")
    return Call(
        tool=_secret_key(session_id, "tool", agent, tool),
        input=_secret_key(session_id, "call", agent, tool, tool_input),
        use=_secret_key(session_id, "use", use) if use else None,
    )


def _secret_key(session_id: str, *parts: str) -> str:
    """16 hex digits of a hash keyed by the session id, which is never written: the files hold no command, path or
    id, and no one can test a guess at one against a key."""
    return hashlib.sha256("\0".join((session_id, *parts)).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def run_statusline(payload: Mapping[str, object], now: float) -> str:
    """Save fresh usage, mark the session seen, and return the line to print."""
    fresh = rate_limit_windows(payload)
    saved: Windows = {}
    try:
        session_id = _text(payload, "session_id")
        project = project_name(_workspace(payload, "project_dir") or _text(payload, "cwd") or _workspace(payload))
        saved = _report_usage(session_id, fresh, Report.of(fresh, payload), project, now)
    except Exception as exc:  # the line is printed whatever happens to the files
        warn(exc)
    if fresh:
        return format_usage(fresh, now)
    if saved:
        return format_usage(saved, now) + " (old)"
    return WAITING


def _workspace(payload: Mapping[str, object], field: str = "current_dir") -> str:
    workspace = payload.get("workspace")
    return _text(workspace, field) if isinstance(workspace, dict) else ""


def warn(problem: BaseException | str) -> None:
    """One short line on stderr. Nothing a hook does ever reaches stdout."""
    text = problem if isinstance(problem, str) else f"{type(problem).__name__}: {problem}"
    with contextlib.suppress(Exception):
        print("deskclock-report: " + " ".join(text.split())[:300], file=sys.stderr)


def main(
    argv: list[str] | None = None,
    *,
    stdin: IO[bytes] | None = None,
    stdout: IO[str] | None = None,
    now: float | None = None,
) -> int:
    """`hook` or `statusline`. Both always return 0: a hook must never fail or speak for Claude Code."""
    args = sys.argv[1:] if argv is None else argv
    mode = args[0] if args else ""
    if mode not in ("hook", "statusline"):
        warn("usage: python -I -m deskclock.report hook|statusline")
        return 1
    when = time.time() if now is None else now
    source = stdin if stdin is not None else getattr(sys.stdin, "buffer", None)
    if mode == "hook":
        try:
            run_hook(parse_payload(read_input(source)), when)
        except Exception as exc:
            warn(exc)
        return 0
    try:
        line = run_statusline(parse_payload(read_input(source)), when)
    except Exception as exc:
        warn(exc)
        line = WAITING
    with contextlib.suppress(Exception):
        out = sys.stdout if stdout is None else stdout
        out.write(line + "\n")
        out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
