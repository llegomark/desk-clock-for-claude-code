"""Tests for the reporter that Claude Code's hooks and status line run (``deskclock.report``)."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from deskclock import report
from deskclock.model import (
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
    SEARCHING,
    TESTING,
    THINKING,
    TIDYING,
    WORKING,
    WRITING,
    YOUR_TURN,
)

SID = "3f9a0c1e-7d2b-4c55-9e61-session-under-test"
NOW = 1_800_000_000.0
WAITING = "usage: waiting for first reply"


# --- helpers ---------------------------------------------------------------------------------------------------


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "run"
    monkeypatch.setenv("DESKCLOCK_RUNTIME_DIR", str(path))
    return path


def event(name: str, **fields: object) -> dict[str, object]:
    return {
        "session_id": SID,
        "transcript_path": "/home/someone/.claude/projects/my-app/transcript.jsonl",
        "cwd": "/home/someone/code/my-app",
        "permission_mode": "default",
        "hook_event_name": name,
        **fields,
    }


def status(rate_limits: object = None, **fields: object) -> dict[str, object]:
    data: dict[str, object] = {
        "session_id": SID,
        "transcript_path": "/home/someone/.claude/projects/my-app/transcript.jsonl",
        "cwd": "/home/someone/code/my-app",
        "model": {"id": "claude-opus", "display_name": "Opus"},
        "workspace": {"current_dir": "/home/someone/code/my-app", "project_dir": "/home/someone/code/my-app"},
        "version": "2.1.336",
        **fields,
    }
    if rate_limits is not None:
        data["rate_limits"] = rate_limits
    return data


def limits(five: tuple[float, float] | None = None, week: tuple[float, float] | None = None) -> dict[str, object]:
    out: dict[str, object] = {}
    if five is not None:
        out["five_hour"] = {"used_percentage": five[0], "resets_at": five[1]}
    if week is not None:
        out["seven_day"] = {"used_percentage": week[0], "resets_at": week[1]}
    return out


def run(mode: str, payload: object, now: float = NOW) -> tuple[int, str]:
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    out = io.StringIO()
    code = report.main([mode], stdin=io.BytesIO(data), stdout=out, now=now)
    return code, out.getvalue()


def hook(payload: object, now: float = NOW) -> None:
    assert run("hook", payload, now) == (0, "")


def statusline(payload: object, now: float = NOW) -> str:
    code, out = run("statusline", payload, now)
    assert code == 0
    assert out.endswith("\n")
    assert out.count("\n") == 1
    return out.rstrip("\n")


def session_path(runtime: Path, session_id: str = SID) -> Path:
    return runtime / "sessions" / (hashlib.sha256(session_id.encode()).hexdigest()[:16] + ".json")


def session(runtime: Path, session_id: str = SID) -> dict[str, object]:
    data = json.loads(session_path(runtime, session_id).read_text())
    assert isinstance(data, dict)
    return data


def mode_of(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def files_under(path: Path) -> list[Path]:
    return sorted(p for p in path.rglob("*") if p.is_file())


# --- Bash commands ---------------------------------------------------------------------------------------------

BASH_CASES = [
    # pushing
    ("git push", PUSHING),
    ("git push origin main --force-with-lease", PUSHING),
    ("git -C ~/code/app push", PUSHING),
    ("git -c core.sshCommand='ssh -i ~/.ssh/key' push origin HEAD", PUSHING),
    ("gh pr create --title 'Add clock' --body 'x'", PUSHING),
    ("gh pr merge 12 --squash --delete-branch", PUSHING),
    ("git add -A && git commit -m 'msg' && git push", PUSHING),
    ("cd /repo && git push -u origin feature", PUSHING),
    ("if pytest; then git push; fi", PUSHING),
    # committing
    ("git commit -m 'Fix the clock'", COMMITTING),
    ("git commit --amend --no-edit", COMMITTING),
    ("git -C /repo commit -am wip", COMMITTING),
    ("git --no-pager commit -m x", COMMITTING),
    ("git add . && git commit -m \"$(cat <<'EOF'\nFix push handling\n\ngit push later\nEOF\n)\"", COMMITTING),
    # testing
    ("pytest", TESTING),
    ("python3 -m pytest -q", TESTING),
    (".venv/bin/pytest -q tests/test_report.py", TESTING),
    ("uv run pytest -x", TESTING),
    ("uv run --with pytest-cov pytest --cov", TESTING),
    ("uv --directory api run python -m pytest", TESTING),
    ("python -m unittest discover", TESTING),
    ("./vendor/bin/phpunit --filter Foo", TESTING),
    ("composer test", TESTING),
    ("npm test", TESTING),
    ("npm run test:e2e", TESTING),
    ("pnpm test -- --watch=false", TESTING),
    ("pnpm --filter web test", TESTING),
    ("pnpm exec vitest run", TESTING),
    ("yarn test", TESTING),
    ("npx vitest run", TESTING),
    ("npx playwright test --project=chromium", TESTING),
    ("cargo test --workspace", TESTING),
    ("go test ./...", TESTING),
    ("make test", TESTING),
    ("make -C sub test", TESTING),
    ("jest --ci", TESTING),
    ("(cd frontend && npm test)", TESTING),
    ("ruff check . && mypy src && pytest -q", TESTING),
    ("pytest -q 2>&1 | tail -20", TESTING),
    ("FOO=1 BAR=2 pytest -k 'git push'", TESTING),
    ("timeout 300 npm run test:unit", TESTING),
    ("env -u HOME PYTHONPATH=src python -m pytest", TESTING),
    ("pytest \\\n  -q tests", TESTING),
    # checking
    ("ruff check src tests", CHECKING),
    (".venv/bin/ruff format --check src", CHECKING),
    ("mypy src/deskclock", CHECKING),
    ("npx tsc --noEmit", CHECKING),
    ("npx eslint .", CHECKING),
    ("time npx --yes prettier --check .", CHECKING),
    ("npm run lint", CHECKING),
    ("composer check", CHECKING),
    ("composer fix && composer check", CHECKING),
    ("vendor/bin/phpstan analyse", CHECKING),
    ("vendor/bin/phpcs --standard=WordPress", CHECKING),
    ("shellcheck build.sh", CHECKING),
    ("golangci-lint run", CHECKING),
    ("cargo clippy -- -D warnings", CHECKING),
    ("pyright", CHECKING),
    ("npm run lint && npm run build", CHECKING),
    # building
    ("npm run build", BUILDING),
    ("make", BUILDING),
    ("make -j8", BUILDING),
    ("nice -n 10 cargo build --release", BUILDING),
    ("./build.sh", BUILDING),
    ("bash ./build.sh 1.2.0", BUILDING),
    ("uv build", BUILDING),
    ("go build ./cmd/clock", BUILDING),
    ("sudo -u root env FOO=1 make install", BUILDING),
    # installing
    ("npm install", INSTALLING),
    ("npm ci", INSTALLING),
    ("pnpm install --frozen-lockfile", INSTALLING),
    ("pip install -e .", INSTALLING),
    ("python -m pip install requests", INSTALLING),
    ("uv add httpx", INSTALLING),
    ("uv sync --all-extras", INSTALLING),
    ("uv pip install requests", INSTALLING),
    ("sudo pacman -S --needed python-pillow", INSTALLING),
    ("composer install --no-dev", INSTALLING),
    # reviewing
    ("git status", REVIEWING),
    ("git diff --stat", REVIEWING),
    ("git log --oneline -10 | cat", REVIEWING),
    ("git --no-pager show HEAD", REVIEWING),
    ("git status && git diff", REVIEWING),
    # running
    ('echo "git push"', RUNNING),
    ("echo git push", RUNNING),
    ("echo 'a; git push'", RUNNING),
    ('echo "a && git commit"', RUNNING),
    ("ls -la", RUNNING),
    ("", RUNNING),
    ("cd /tmp", RUNNING),
    ('grep -rn "git commit" docs/', RUNNING),
    ("python script.py", RUNNING),
    ("python -c 'import pytest'", RUNNING),
    ("cat > deploy.sh <<'EOF'\ngit push origin main\nEOF", RUNNING),
    ("# git push\nls", RUNNING),
    ("echo done # && git push", RUNNING),
    ("FOO=bar", RUNNING),
    ("sudo -v", RUNNING),
    ("git stash && git pull --rebase", RUNNING),
    ("gh pr list", RUNNING),
    ("cat pytest.ini", RUNNING),
]


@pytest.mark.parametrize(("command", "expected"), BASH_CASES)
def test_bash_activity(command: str, expected: str) -> None:
    assert report.bash_activity(command) == expected


def test_bash_activity_copes_with_a_huge_command() -> None:
    command = "git push && echo '" + "x" * 3_000_000 + "'"
    assert report.bash_activity(command) == PUSHING


def test_bash_activity_copes_with_unbalanced_quotes() -> None:
    assert report.bash_activity("git commit -m 'unterminated") == COMMITTING
    assert report.bash_activity('echo "unterminated && git push') == RUNNING


# --- tools and events ------------------------------------------------------------------------------------------

TOOL_CASES = [
    ("Read", READING),
    ("NotebookRead", READING),
    ("Grep", SEARCHING),
    ("Glob", SEARCHING),
    ("LS", SEARCHING),
    ("ToolSearch", SEARCHING),
    ("Write", WRITING),
    ("Edit", EDITING),
    ("MultiEdit", EDITING),
    ("NotebookEdit", EDITING),
    ("WebFetch", BROWSING),
    ("WebSearch", BROWSING),
    ("mcp__plugin_playwright_playwright__browser_click", BROWSING),
    ("mcp__chrome-devtools__navigate_page", BROWSING),
    ("mcp__browse__execute", BROWSING),
    ("mcp__puppeteer__screenshot", BROWSING),
    ("Agent", DELEGATING),
    ("Task", DELEGATING),
    ("TodoWrite", PLANNING),
    ("TaskCreate", PLANNING),
    ("TaskUpdate", PLANNING),
    ("AskUserQuestion", QUESTION),
    ("ExitPlanMode", QUESTION),
    ("mcp__github__create_issue", WORKING),
    ("Skill", WORKING),
    ("SomethingNew", WORKING),
    ("", WORKING),
]


@pytest.mark.parametrize(("tool", "expected"), TOOL_CASES)
def test_tool_activity(tool: str, expected: str) -> None:
    assert report.tool_activity(tool, {}) == expected


def test_bash_tool_uses_the_command_only_when_it_is_text() -> None:
    assert report.tool_activity("Bash", {"command": "git push"}) == PUSHING
    assert report.tool_activity("Bash", {"command": ["git", "push"]}) == RUNNING
    assert report.tool_activity("Bash", None) == RUNNING


@pytest.mark.parametrize("tool", ["AskUserQuestion", "ExitPlanMode"])
def test_an_answered_question_goes_back_to_thinking(tool: str) -> None:
    assert report.tool_activity(tool, {}, done=True) == THINKING


EVENT_CASES = [
    ("UserPromptSubmit", {"prompt": "hello"}, THINKING),
    ("PreToolUse", {"tool_name": "Read", "tool_input": {"file_path": "/x"}}, READING),
    ("PostToolUse", {"tool_name": "Edit", "tool_input": {}, "tool_response": {}}, EDITING),
    ("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "git push"}}, PUSHING),
    ("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "pytest"}}, TESTING),
    ("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": 42}}, RUNNING),
    ("PreToolUse", {"tool_name": "Bash"}, RUNNING),
    ("PreToolUse", {"tool_name": "AskUserQuestion", "tool_input": {"questions": []}}, QUESTION),
    ("PostToolUse", {"tool_name": "AskUserQuestion", "tool_input": {}}, THINKING),
    ("PreToolUse", {"tool_name": "ExitPlanMode", "tool_input": {}}, QUESTION),
    ("PreToolUse", {}, WORKING),
    ("PostToolUseFailure", {"tool_name": "Bash", "error": "exit 1"}, OOPS),
    ("PostToolUseFailure", {"tool_name": "Bash", "is_interrupt": True}, YOUR_TURN),
    ("PostToolUseFailure", {"tool_name": "Bash", "is_interrupt": "yes"}, OOPS),
    ("PermissionRequest", {"tool_name": "Bash", "tool_input": {}}, NEEDS_YOU),
    ("Notification", {"notification_type": "permission_prompt", "message": "m"}, NEEDS_YOU),
    ("Notification", {"type": "permission_prompt"}, NEEDS_YOU),
    ("Notification", {"notification_type": "elicitation_dialog"}, QUESTION),
    ("Notification", {"type": "elicitation_dialog"}, QUESTION),
    ("Notification", {"notification_type": "idle_prompt"}, YOUR_TURN),
    ("Notification", {"notification_type": "auth_success"}, None),
    ("Notification", {"message": "Claude needs your permission"}, None),
    ("Elicitation", {"mcp_server_name": "x"}, QUESTION),
    ("Stop", {"stop_hook_active": False}, YOUR_TURN),
    ("StopFailure", {"error": "server_error"}, ERROR),
    ("StopFailure", {}, ERROR),
    ("StopFailure", {"error": "rate_limit"}, LIMIT),
    ("StopFailure", {"error_details": "API Error: Rate limit reached"}, LIMIT),
    ("StopFailure", {"last_assistant_message": "Claude usage limit reached. Resets 5pm"}, LIMIT),
    ("StopFailure", {"error": {"type": "RATE_LIMIT_ERROR"}}, LIMIT),
    ("StopFailure", {"details": ["x", {"why": "Usage Limit hit"}]}, LIMIT),
    ("StopFailure", {"error": "server_error", "cwd": "/home/u/code/rate-limit-lib"}, ERROR),
    ("SubagentStart", {"agent_type": "Explore"}, DELEGATING),
    ("SubagentStop", {}, THINKING),
    ("PreCompact", {"trigger": "auto"}, TIDYING),
    ("SessionStart", {"source": "startup"}, READY),
    ("SessionEnd", {"reason": "exit"}, None),
    ("PostCompact", {}, None),
    ("SomeFutureEvent", {}, None),
    ("", {}, None),
]


@pytest.mark.parametrize(("name", "fields", "expected"), EVENT_CASES)
def test_event_activity(name: str, fields: dict[str, object], expected: str | None) -> None:
    assert report.event_activity(event(name, **fields)) == expected


@pytest.mark.parametrize(("name", "fields", "expected"), [c for c in EVENT_CASES if c[0] != "SessionEnd"])
def test_hook_writes_the_event_activity(
    runtime: Path, name: str, fields: dict[str, object], expected: str | None
) -> None:
    hook(event(name, **fields))
    if expected is None:
        assert not session_path(runtime).exists()
    else:
        assert session(runtime)["activity"] == expected


@pytest.mark.parametrize(
    ("cwd", "expected"),
    [
        ("/home/u/code/my-blog-kit", "my-blog-kit"),
        ("/home/u/code/astro-site-reviewer-app", "astro-site-reviewer"),  # cut at 20, no trailing "-"
        ("/home/u/code/.dotfiles", ".dotfiles"),  # short names keep their dots
        ("/home/u/code/my app!", "my-app-"),
        ("/home/u/code/a-very-long-project-name-indeed", "a-very-long-project"),
        ("/home/u/code/app/", "app"),
        ("/home/u/café", "caf-"),
        ("/x/dot.name_ok-1", "dot.name_ok-1"),
        ("relative/dir", "dir"),
        ("/", ""),
        ("", ""),
    ],
)
def test_project_name(cwd: str, expected: str) -> None:
    assert report.project_name(cwd) == expected


# --- hook mode: the session file -------------------------------------------------------------------------------


def test_hook_writes_the_session_file(runtime: Path) -> None:
    hook(event("PreToolUse", tool_name="Read", tool_input={"file_path": "/etc/hosts"}))
    assert session(runtime) == {
        "v": 1,
        "activity": READING,
        "project": "my-app",
        "at": NOW,
        "prev": None,
        "seen": None,
        "alert_by": None,
        "alert_call": None,
        "done_call": None,
        "usage_key": None,
        "reply_key": None,
    }
    assert mode_of(runtime) == 0o700
    assert mode_of(runtime / "sessions") == 0o700
    assert mode_of(session_path(runtime)) == 0o600
    assert os.listdir(runtime / "sessions") == [session_path(runtime).name]


def test_hook_keeps_seen_from_the_status_line(runtime: Path) -> None:
    statusline(status())
    hook(event("UserPromptSubmit", prompt="hi"), now=NOW + 5)
    data = session(runtime)
    assert data["activity"] == THINKING
    assert data["at"] == NOW + 5
    assert data["seen"] == NOW


def test_hook_keeps_the_old_project_when_cwd_is_missing(runtime: Path) -> None:
    hook(event("UserPromptSubmit"))
    payload = event("Stop")
    del payload["cwd"]
    hook(payload, now=NOW + 1)
    assert session(runtime)["project"] == "my-app"


def test_hook_without_a_session_id_writes_nothing(runtime: Path) -> None:
    payload = event("UserPromptSubmit")
    del payload["session_id"]
    hook(payload)
    hook(event("UserPromptSubmit", session_id=""))
    hook(event("UserPromptSubmit", session_id=12))
    assert not runtime.exists() or files_under(runtime) == []


def test_sessions_are_kept_apart(runtime: Path) -> None:
    hook(event("UserPromptSubmit", session_id="one"))
    hook(event("Stop", session_id="two"))
    assert session(runtime, "one")["activity"] == THINKING
    assert session(runtime, "two")["activity"] == YOUR_TURN


def test_oops_remembers_the_activity_it_interrupted(runtime: Path) -> None:
    hook(event("PreToolUse", tool_name="Bash", tool_input={"command": "pytest"}))
    hook(event("PostToolUseFailure", tool_name="Bash", error="exit 1"), now=NOW + 1)
    assert (session(runtime)["activity"], session(runtime)["prev"]) == (OOPS, TESTING)
    hook(event("PostToolUseFailure", tool_name="Bash", error="exit 1"), now=NOW + 2)
    assert (session(runtime)["activity"], session(runtime)["prev"]) == (OOPS, TESTING)
    hook(event("PreToolUse", tool_name="Read", tool_input={}), now=NOW + 3)
    assert (session(runtime)["activity"], session(runtime)["prev"]) == (READING, None)


def test_oops_after_an_alert_does_not_bring_the_alert_back(runtime: Path) -> None:
    hook(event("PermissionRequest", tool_name="Bash"))
    hook(event("PostToolUseFailure", tool_name="Bash", error="denied"), now=NOW + 1)
    assert (session(runtime)["activity"], session(runtime)["prev"]) == (OOPS, THINKING)


def test_oops_for_a_new_session_has_no_previous_activity(runtime: Path) -> None:
    hook(event("PostToolUseFailure", tool_name="Bash", error="exit 1"))
    assert (session(runtime)["activity"], session(runtime)["prev"]) == (OOPS, None)


def test_interrupted_tool_is_your_turn(runtime: Path) -> None:
    hook(event("PreToolUse", tool_name="Bash", tool_input={"command": "pytest"}))
    hook(event("PostToolUseFailure", tool_name="Bash", is_interrupt=True), now=NOW + 1)
    assert (session(runtime)["activity"], session(runtime)["prev"]) == (YOUR_TURN, None)


def test_session_end_rests_the_session(runtime: Path) -> None:
    hook(event("UserPromptSubmit"))
    hook(event("UserPromptSubmit", session_id="other"))
    hook(event("SessionEnd", reason="exit"), now=NOW + 1)
    assert (session(runtime)["activity"], session(runtime)["at"]) == (RESTING, NOW + 1)
    assert session(runtime, "other")["activity"] == THINKING


def test_session_end_without_a_file_is_fine(runtime: Path, capsys: pytest.CaptureFixture[str]) -> None:
    hook(event("SessionEnd", reason="exit"))
    assert capsys.readouterr().err == ""


def test_unknown_event_changes_nothing(runtime: Path) -> None:
    hook(event("UserPromptSubmit"))
    before = session_path(runtime).read_bytes()
    hook(event("SomeFutureEvent"), now=NOW + 1)
    hook(event("Notification", notification_type="auth_success"), now=NOW + 2)
    assert session_path(runtime).read_bytes() == before


# --- reading stdin ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [b"", b"   ", b"not json", b"[1, 2, 3]", b'"a string"', b"null", b"\xff\xfe\x00garbage", b"{" * 100_000],
)
def test_hook_survives_garbage(runtime: Path, data: bytes, capsys: pytest.CaptureFixture[str]) -> None:
    hook(data)
    assert not session_path(runtime).exists()
    assert capsys.readouterr().out == ""


def test_truncated_payload_falls_back_to_the_leading_fields(runtime: Path) -> None:
    full = json.dumps(event("PreToolUse", tool_name="Write", tool_input={"file_path": "/x", "content": "y" * 5000}))
    hook(full[:2000].encode())
    assert session(runtime)["activity"] == WRITING
    assert session(runtime)["project"] == "my-app"


def test_oversized_payload_falls_back_to_the_leading_fields(runtime: Path) -> None:
    payload = event("PreToolUse", tool_name="Write", tool_input={"file_path": "/x/big.txt", "content": ""})
    head = json.dumps(payload)[: -len('""}}')]
    data = (head + '"' + "A" * (report.MAX_INPUT_BYTES + 10) + '"}}').encode()
    hook(data)
    assert session(runtime)["activity"] == WRITING


def test_input_cap_is_respected(runtime: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report, "MAX_INPUT_BYTES", 300)
    payload = event("UserPromptSubmit", prompt="p" * 1000)
    assert len(json.dumps(payload)) > 300
    hook(payload)
    assert session(runtime)["activity"] == THINKING


def test_fallback_reads_a_complete_bash_command(runtime: Path) -> None:
    text = json.dumps(event("PreToolUse", tool_name="Bash", tool_input={"command": "git push origin main"}))
    assert text.endswith('main"}}')
    hook(text[:-1].encode())  # still truncated JSON, but the command is complete
    assert session(runtime)["activity"] == PUSHING


def test_fallback_ignores_a_cut_off_bash_command() -> None:
    text = json.dumps(event("PreToolUse", tool_name="Bash", tool_input={"command": "git push origin main"}))
    cut = text[: text.index("origin")]
    assert report.event_activity(report.parse_payload(cut.encode())) == RUNNING


def test_fallback_reads_escaped_strings_and_notification_type() -> None:
    text = json.dumps(event("Notification", notification_type="idle_prompt", cwd='/home/u/say "hi"', message="m"))
    fields = report.parse_payload(text[:-2].encode())
    assert fields["notification_type"] == "idle_prompt"
    assert fields["cwd"] == '/home/u/say "hi"'
    assert fields["session_id"] == SID
    assert report.event_activity(fields) == YOUR_TURN


def test_fallback_only_looks_at_the_first_64_kb() -> None:
    data = b'{"pad": "' + b"x" * 70_000 + b'", "session_id": "late", "hook_event_name": "Stop"'
    assert report.parse_payload(data) == {}


# --- status line -----------------------------------------------------------------------------------------------

FIVE = (43.2, int(NOW) + 2 * 3600 + 10 * 60)
WEEK = (15.0, int(NOW) + 5 * 86400 + 3 * 3600)


def test_statusline_prints_fresh_usage_and_saves_it(runtime: Path) -> None:
    assert statusline(status(limits(FIVE, WEEK))) == "5h 43% (2h10m) · wk 15% (5d 3h)"
    assert json.loads((runtime / "usage.json").read_text()) == {
        "v": 1,
        "at": NOW,
        "five_hour": {"used": 43.2, "resets_at": FIVE[1]},
        "seven_day": {"used": 15.0, "resets_at": WEEK[1]},
    }
    assert mode_of(runtime / "usage.json") == 0o600


def test_statusline_saves_only_the_windows_present(runtime: Path) -> None:
    assert statusline(status(limits(week=WEEK))) == "wk 15% (5d 3h)"
    saved = json.loads((runtime / "usage.json").read_text())
    assert "five_hour" not in saved
    assert saved["seven_day"] == {"used": 15.0, "resets_at": WEEK[1]}


def test_statusline_without_rate_limits_shows_the_saved_usage_as_old(runtime: Path) -> None:
    statusline(status(limits(FIVE, WEEK)))
    before = (runtime / "usage.json").read_bytes()
    assert statusline(status(), now=NOW + 600) == "5h 43% (2h00m) · wk 15% (5d 2h) (old)"
    assert (runtime / "usage.json").read_bytes() == before


def test_statusline_with_nothing_known_is_waiting(runtime: Path) -> None:
    assert statusline(status()) == WAITING
    assert not (runtime / "usage.json").exists()


@pytest.mark.parametrize(
    "rate_limits",
    [
        {},
        {"five_hour": None},
        {"five_hour": {"used_percentage": "43", "resets_at": FIVE[1]}},
        {"five_hour": {"used_percentage": 43}},
        {"five_hour": {"used_percentage": True, "resets_at": FIVE[1]}},
        {"five_hour": {"used_percentage": 43, "resets_at": False}},
        {"five_hour": {"used_percentage": float("nan"), "resets_at": FIVE[1]}},
        {"five_hour": {"used_percentage": 43, "resets_at": float("inf")}},
        {"five_hour": {"used_percentage": 43, "resets_at": -5}},
        {"five_hour": {"used_percentage": 43, "resets_at": 10**400}},
        {"five_hour": {"used_percentage": 10**400, "resets_at": FIVE[1]}},
        {"five_hour": {"used_percentage": 43, "resets_at": FIVE[1] * 1000}},
        "lots",
    ],
)
def test_statusline_ignores_malformed_rate_limits(runtime: Path, rate_limits: object) -> None:
    payload = status()
    payload["rate_limits"] = rate_limits
    assert statusline(payload) == WAITING
    assert not (runtime / "usage.json").exists()


def test_statusline_clamps_the_percentage(runtime: Path) -> None:
    assert statusline(status(limits((112.0, FIVE[1]), (-3, WEEK[1])))) == "5h 100% (2h10m) · wk 0% (5d 3h)"


@pytest.mark.parametrize(("used", "shown"), [(43.5, "44"), (42.5, "42"), (0.4, "0"), (99.6, "100"), (7, "7")])
def test_statusline_rounds_like_the_clock(runtime: Path, used: float, shown: str) -> None:
    assert statusline(status(limits((used, FIVE[1])))) == f"5h {shown}% (2h10m)"


def test_statusline_shows_a_passed_reset_as_zero(runtime: Path) -> None:
    statusline(status(limits(FIVE, WEEK)))
    assert statusline(status(), now=FIVE[1] + 1) == "5h 0% (reset) · wk 15% (5d 0h) (old)"


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (20, "1m"),
        (59 * 60 + 59, "59m"),
        (3600, "1h00m"),
        (2 * 3600 + 5 * 60, "2h05m"),
        (23 * 3600 + 59 * 60, "23h59m"),
        (86400, "1d 0h"),
        (5 * 86400 + 3 * 3600 + 59 * 60, "5d 3h"),
    ],
)
def test_time_left(seconds: float, text: str) -> None:
    assert report.time_left(seconds) == text


def test_statusline_marks_the_session_seen(runtime: Path) -> None:
    hook(event("UserPromptSubmit"))
    statusline(status(), now=NOW + 1)
    assert session(runtime) == {
        "v": 1,
        "activity": THINKING,
        "project": "my-app",
        "at": NOW,
        "prev": None,
        "seen": NOW + 1,
        "alert_by": None,
        "alert_call": None,
        "done_call": None,
        "usage_key": None,
        "reply_key": None,
    }


def test_statusline_creates_a_ready_session(runtime: Path) -> None:
    statusline(status())
    assert session(runtime) == {
        "v": 1,
        "activity": READY,
        "project": "my-app",
        "at": NOW,
        "prev": None,
        "seen": NOW,
        "alert_by": None,
        "alert_call": None,
        "done_call": None,
        "usage_key": None,
        "reply_key": None,
    }
    assert mode_of(session_path(runtime)) == 0o600


def test_statusline_without_cwd_uses_the_workspace(runtime: Path) -> None:
    payload = status()
    del payload["cwd"]
    statusline(payload)
    assert session(runtime)["project"] == "my-app"


def test_statusline_leaves_other_activities_alone(runtime: Path) -> None:
    hook(event("PreToolUse", tool_name="Bash", tool_input={"command": "pytest"}))
    hook(event("PostToolUseFailure", tool_name="Bash"), now=NOW + 1)
    statusline(status(), now=NOW + 100)
    data = session(runtime)
    assert (data["activity"], data["prev"], data["at"]) == (OOPS, TESTING, NOW + 1)


def test_statusline_without_a_session_id_still_prints(runtime: Path) -> None:
    payload = status(limits(FIVE))
    del payload["session_id"]
    assert statusline(payload) == "5h 43% (2h10m)"
    assert not (runtime / "sessions").exists() or os.listdir(runtime / "sessions") == []


def test_statusline_with_garbage_input(runtime: Path) -> None:
    assert statusline(b"garbage") == WAITING


# --- files and folders -----------------------------------------------------------------------------------------


def test_loose_folder_modes_are_tightened(runtime: Path) -> None:
    (runtime / "sessions").mkdir(parents=True)
    runtime.chmod(0o755)
    (runtime / "sessions").chmod(0o777)
    hook(event("UserPromptSubmit"))
    statusline(status(limits(FIVE)))
    assert mode_of(runtime) == 0o700
    assert mode_of(runtime / "sessions") == 0o700


def test_missing_parent_folders_are_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = tmp_path / "cache" / "deskclock" / "run"
    monkeypatch.setenv("DESKCLOCK_RUNTIME_DIR", str(runtime))
    hook(event("UserPromptSubmit"))
    assert session(runtime)["activity"] == THINKING


def test_folder_owned_by_someone_else_is_refused(
    runtime: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runtime.mkdir(mode=0o700)
    monkeypatch.setattr(os, "getuid", lambda: os.geteuid() + 4242)
    hook(event("UserPromptSubmit"))
    assert statusline(status(limits(FIVE))) == "5h 43% (2h10m)"
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("\n") == 2  # one line per run
    assert list(runtime.iterdir()) == []


def test_symlinked_runtime_folder_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir(mode=0o700)
    link = tmp_path / "run"
    link.symlink_to(real)
    monkeypatch.setenv("DESKCLOCK_RUNTIME_DIR", str(link))
    hook(event("UserPromptSubmit"))
    assert statusline(status(limits(FIVE))) == "5h 43% (2h10m)"
    assert list(real.iterdir()) == []
    assert capsys.readouterr().err.count("\n") == 2


def test_symlinked_sessions_folder_is_refused(runtime: Path, tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir(mode=0o700)
    runtime.mkdir(mode=0o700)
    (runtime / "sessions").symlink_to(real)
    hook(event("UserPromptSubmit"))
    assert list(real.iterdir()) == []


def test_symlinked_session_file_is_replaced_not_followed(runtime: Path, tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    session_path(runtime).parent.mkdir(parents=True)
    session_path(runtime).symlink_to(victim)
    hook(event("UserPromptSubmit"))
    assert victim.read_text() == "keep me"
    assert not session_path(runtime).is_symlink()
    assert session(runtime)["activity"] == THINKING


def test_symlinked_usage_file_is_replaced_not_followed(runtime: Path, tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    runtime.mkdir(mode=0o700)
    (runtime / "usage.json").symlink_to(victim)
    statusline(status(limits(FIVE)))
    assert victim.read_text() == "keep me"
    assert not (runtime / "usage.json").is_symlink()


def test_symlinked_usage_file_is_not_read(runtime: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "usage.json"
    elsewhere.write_text(json.dumps({"v": 1, "at": NOW, "five_hour": {"used": 50, "resets_at": FIVE[1]}}))
    runtime.mkdir(mode=0o700)
    (runtime / "usage.json").symlink_to(elsewhere)
    assert statusline(status()) == WAITING


def test_writes_leave_no_temporary_files(runtime: Path) -> None:
    for n in range(5):
        hook(event("UserPromptSubmit"), now=NOW + n)
        statusline(status(limits(FIVE, WEEK)), now=NOW + n)
    assert sorted(p.name for p in files_under(runtime)) == sorted([session_path(runtime).name, "usage.json"])


def test_a_failed_write_keeps_the_old_file_and_cleans_up(
    runtime: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hook(event("UserPromptSubmit"))
    before = session_path(runtime).read_bytes()
    names: list[str] = []

    def failing_replace(src: str, dst: str, **kwargs: object) -> None:
        names.append(src)
        raise OSError("disk on fire")

    monkeypatch.setattr(os, "replace", failing_replace)
    hook(event("Stop"), now=NOW + 1)
    assert session_path(runtime).read_bytes() == before
    assert os.listdir(runtime / "sessions") == [session_path(runtime).name]
    assert "disk on fire" in capsys.readouterr().err
    # The state service skips names starting with "." and reads only *.json.
    assert names and all(n.startswith(".") and not n.endswith(".json") for n in names)


def test_hook_swallows_unexpected_errors(
    runtime: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(payload: object) -> str:
        raise RuntimeError("bug\nwith two lines")

    monkeypatch.setattr(report, "event_activity", broken)
    assert report.main(["hook"], stdin=io.BytesIO(json.dumps(event("Stop")).encode()), now=NOW) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("\n") == 1
    assert "bug with two lines" in captured.err


def test_unknown_mode_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert report.main([], stdin=io.BytesIO(b"")) == 1
    assert report.main(["bogus"], stdin=io.BytesIO(b"")) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "usage" in captured.err


# --- privacy ---------------------------------------------------------------------------------------------------

MARKERS = [f"MARKER{n}xyzzy" for n in range(12)]


def test_nothing_but_minimal_fields_is_ever_written(runtime: Path) -> None:
    m = MARKERS
    base = {"transcript_path": f"/home/{m[0]}/.claude/projects/x.jsonl", "cwd": f"/home/{m[1]}/code/my-app"}
    payloads: list[object] = [
        event("UserPromptSubmit", prompt=f"please {m[2]}", **base),
        event("PreToolUse", tool_name="Bash", tool_input={"command": f"git push {m[3]}", "description": m[4]}, **base),
        event("PreToolUse", tool_name="Write", tool_input={"file_path": f"/x/{m[5]}.py", "content": m[6]}, **base),
        event("PostToolUse", tool_name="Edit", tool_input={"old_string": m[7], "new_string": m[7]}, **base),
        event("PostToolUseFailure", tool_name="Bash", tool_input={"command": m[3]}, error=m[8], **base),
        event("Notification", notification_type="permission_prompt", message=m[9], **base),
        event("Stop", last_assistant_message=f"done {m[10]}", **base),
        event("StopFailure", error="rate_limit", last_assistant_message=m[10], error_details=m[11], **base),
        event("SubagentStop", last_assistant_message=m[10], agent_transcript_path=f"/{m[0]}", **base),
        event("PermissionRequest", tool_name="Bash", tool_input={"command": f"rm {m[3]}"}, agent_id=m[4], **base),
        event("PreToolUse", tool_name="AskUserQuestion", tool_input={"q": m[9]}, tool_use_id=m[11], **base),
        event("PreToolUse", tool_name="Bash", tool_input={"command": m[3]}, tool_use_id=m[5], agent_id=m[4], **base),
    ]
    big = json.dumps(event("PreToolUse", tool_name="Write", tool_input={"file_path": f"/{m[5]}", "content": ""}))
    payloads.append((big[: -len('""}}')] + '"' + m[6] * 2000).encode())  # truncated: the fallback path
    for n, payload in enumerate(payloads):
        hook(payload, now=NOW + 10 * n)
        written = files_under(runtime)
        statusline(status(limits(FIVE, WEEK), transcript_path=f"/{m[0]}", cwd=f"/home/{m[1]}/code/my-app"), now=NOW + n)
        written += files_under(runtime)
        assert {p.name for p in written} <= {session_path(runtime).name, "usage.json"}
        for path in written:
            data = path.read_bytes()
            for marker in [*MARKERS, SID]:
                assert marker.encode() not in data, (n, path.name, marker)


# --- the module itself -----------------------------------------------------------------------------------------


def run_module(mode: str, data: bytes, runtime: Path) -> subprocess.CompletedProcess[bytes]:
    env = {**os.environ, "DESKCLOCK_RUNTIME_DIR": str(runtime)}
    return subprocess.run(
        [sys.executable, "-I", "-m", "deskclock.report", mode],
        input=data,
        capture_output=True,
        env=env,
        cwd=runtime.parent,
        timeout=30,
        check=False,
    )


@pytest.mark.parametrize(
    "data",
    [
        json.dumps(event("PreToolUse", tool_name="Bash", tool_input={"command": "git push"})).encode(),
        b"\x00\xff garbage {{{",
        b"",
    ],
)
def test_hook_in_a_subprocess_prints_nothing_and_exits_0(runtime: Path, data: bytes) -> None:
    result = run_module("hook", data, runtime)
    assert result.returncode == 0
    assert result.stdout == b""
    if data.startswith(b"{"):
        assert session(runtime)["activity"] == PUSHING


def test_statusline_in_a_subprocess_prints_one_line(runtime: Path) -> None:
    result = run_module("statusline", json.dumps(status(limits((10.0, 4102444800)))).encode(), runtime)
    assert result.returncode == 0
    lines = result.stdout.decode().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("5h 10% (")


def test_reporter_imports_only_the_standard_library_and_the_model() -> None:
    source = Path(report.__file__).read_text()
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            module = node.module or ""
            imported.update(f"{module}.{alias.name}" if module == "deskclock" else module for alias in node.names)
    for name in imported:
        if name.startswith("deskclock"):
            assert name == "deskclock.model"
        else:
            assert name.split(".")[0] in sys.stdlib_module_names, name
    banned = {"subprocess", "socket", "ssl", "http", "urllib", "asyncio"}
    assert not {name.split(".")[0] for name in imported} & banned
    assert ".claude" not in source
    assert "credentials" not in source


def test_reporter_loads_no_network_or_process_modules() -> None:
    code = (
        "import sys, deskclock.report\n"
        "bad = {'subprocess', 'socket', 'ssl', 'http', 'urllib.request', 'asyncio', 'PIL'} & set(sys.modules)\n"
        "print(sorted(bad))\n"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True, timeout=30)
    assert result.stdout.strip() == "[]"


def test_a_subagent_in_its_own_folder_keeps_the_windows_project(runtime: Path) -> None:
    def send(payload: dict[str, object], now: float) -> None:
        payload = {"session_id": "s-helper", "transcript_path": "/dev/null", **payload}
        assert report.main(["hook"], stdin=io.BytesIO(json.dumps(payload).encode()), now=now) == 0

    send({"cwd": "/home/u/code/site", "hook_event_name": "UserPromptSubmit", "prompt": "x"}, 100.0)
    worktree = "/home/u/code/site/.claude/worktrees/agent-1234abcd"
    send({"cwd": worktree, "agent_id": "1234abcd", "hook_event_name": "PreToolUse", "tool_name": "Read"}, 101.0)
    (saved,) = [json.loads(f.read_text()) for f in (runtime / "sessions").glob("*.json")]
    assert saved["project"] == "site" and saved["activity"] == "READING"


# --- alerts stay up until answered -----------------------------------------------------------------------------

BASH_X = {"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}


def activity_after(runtime: Path, *steps: tuple[dict[str, object], float]) -> str:
    for payload, now in steps:
        hook(payload, now=now)
    value = session(runtime)["activity"]
    assert isinstance(value, str)
    return value


def test_a_helper_agents_work_leaves_the_alert_up(runtime: Path) -> None:
    helper = event("PreToolUse", tool_name="Read", tool_input={"file_path": "x"}, agent_id="a1")
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW), (helper, NOW + 1)) == NEEDS_YOU


def test_the_asking_tools_own_event_landing_late_leaves_the_alert_up(runtime: Path) -> None:
    late = event("PreToolUse", **BASH_X)
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW), (late, NOW + 0.01)) == NEEDS_YOU


def test_a_parallel_tool_finishing_leaves_the_alert_up(runtime: Path) -> None:
    other = event("PostToolUse", tool_name="Read", tool_input={"file_path": "x"})
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW), (other, NOW + 1)) == NEEDS_YOU


def test_the_approved_tool_finishing_answers_the_alert(runtime: Path) -> None:
    done = event("PostToolUse", **BASH_X)
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW), (done, NOW + 9)) == RUNNING


def test_moving_on_to_another_tool_answers_the_alert(runtime: Path) -> None:
    moved_on = event("PreToolUse", tool_name="Read", tool_input={"file_path": "x"})
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW), (moved_on, NOW + 9)) == READING


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (event("UserPromptSubmit", prompt="no, do it differently"), THINKING),
        (event("Stop"), YOUR_TURN),
        (event("StopFailure", error="server_error"), ERROR),
        (event("SessionStart", source="resume"), READY),
        (event("Notification", notification_type="idle_prompt"), YOUR_TURN),
    ],
)
def test_the_turn_ending_answers_the_alert(runtime: Path, answer: dict[str, object], expected: str) -> None:
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW), (answer, NOW + 9)) == expected


def test_a_helpers_alert_waits_for_that_helper(runtime: Path) -> None:
    hook(event("PermissionRequest", agent_id="a1", **BASH_X))
    main_work = event("PreToolUse", tool_name="Grep", tool_input={"pattern": "x"})
    other_helper = event("PostToolUse", agent_id="a2", **BASH_X)
    assert activity_after(runtime, (main_work, NOW + 1), (other_helper, NOW + 2)) == NEEDS_YOU
    assert activity_after(runtime, (event("PostToolUse", agent_id="a1", **BASH_X), NOW + 3)) == RUNNING


def test_a_helper_finishing_answers_its_alert(runtime: Path) -> None:
    hook(event("PermissionRequest", agent_id="a1", **BASH_X))
    assert activity_after(runtime, (event("SubagentStop", agent_id="a1", agent_type="x"), NOW + 5)) == THINKING


def test_a_reminder_keeps_the_alert_as_it_was_raised(runtime: Path) -> None:
    hook(event("PermissionRequest", **BASH_X))
    hook(event("Notification", notification_type="permission_prompt", message="Claude needs you"), now=NOW + 6)
    assert session(runtime)["at"] == NOW
    assert activity_after(runtime, (event("PostToolUse", **BASH_X), NOW + 9)) == RUNNING


def test_the_status_line_leaves_an_alert_up(runtime: Path) -> None:
    """It also runs on timers (a prompt cache expiring, say), so a run is no sign the owner has answered."""
    hook(event("PermissionRequest", **BASH_X))
    statusline(status(), now=NOW + 300)
    assert session(runtime)["activity"] == NEEDS_YOU


def test_a_newer_alert_replaces_an_older_one(runtime: Path) -> None:
    hook(event("PreToolUse", tool_name="AskUserQuestion", tool_input={"questions": []}))
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW + 1)) == NEEDS_YOU


@pytest.mark.parametrize("failure", [ERROR, LIMIT])
def test_the_idle_reminder_leaves_an_error_or_limit_up(runtime: Path, failure: str) -> None:
    error, message = ("rate_limit", "API Error: Rate limit reached") if failure == LIMIT else ("server_error", "500")
    stop = event("StopFailure", error=error, last_assistant_message=message)
    idle = event("Notification", notification_type="idle_prompt")
    assert activity_after(runtime, (stop, NOW), (idle, NOW + 60)) == failure


# --- events that lose the race to the lock ---------------------------------------------------------------------


def test_an_event_that_lost_the_race_to_a_newer_one_changes_nothing(runtime: Path) -> None:
    newer = event("PreToolUse", tool_name="Read", tool_input={"file_path": "x"})
    older = event("PostToolUse", tool_name="Edit", tool_input={"file_path": "x"})
    assert activity_after(runtime, (newer, NOW), (older, NOW - 0.05)) == READING
    assert session(runtime)["at"] == NOW


def test_after_the_clock_is_set_back_events_count_again(runtime: Path) -> None:
    hook(event("PreToolUse", tool_name="Read", tool_input={"file_path": "x"}))
    assert activity_after(runtime, (event("Stop"), NOW - 3600)) == YOUR_TURN


def test_an_alert_that_lost_the_race_still_goes_up(runtime: Path) -> None:
    hook(event("PreToolUse", **BASH_X), now=NOW)
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW - 0.01)) == NEEDS_YOU


# --- the project, compaction and the end of a session ----------------------------------------------------------


def test_a_cd_inside_the_session_keeps_the_project(runtime: Path) -> None:
    hook(event("UserPromptSubmit"))
    moved = event("PreToolUse", tool_name="Bash", tool_input={"command": "ls"}, cwd="/home/someone/code/my-app/tests")
    hook(moved, now=NOW + 1)
    assert session(runtime)["project"] == "my-app"


def test_the_status_line_names_the_folder_claude_was_started_in(runtime: Path) -> None:
    hook(event("UserPromptSubmit", cwd="/home/someone/code/my-app/tests"))
    moved = {"current_dir": "/home/someone/code/my-app/tests", "project_dir": "/home/someone/code/my-app"}
    statusline(status(cwd="/home/someone/code/my-app/tests", workspace=moved), now=NOW + 1)
    assert session(runtime)["project"] == "my-app"


@pytest.mark.parametrize(("trigger", "after"), [("auto", THINKING), ("manual", READY)])
def test_after_compacting(runtime: Path, trigger: str, after: str) -> None:
    hook(event("PreToolUse", tool_name="Read", tool_input={"file_path": "x"}))
    assert activity_after(runtime, (event("PreCompact", trigger=trigger, custom_instructions=""), NOW + 1)) == TIDYING
    assert activity_after(runtime, (event("SessionStart", source="compact"), NOW + 2)) == after


def test_a_status_line_after_the_session_ended_brings_back_no_session(runtime: Path) -> None:
    hook(event("UserPromptSubmit"))
    hook(event("SessionEnd", reason="exit"), now=NOW + 1)
    statusline(status(), now=NOW + 1.5)
    assert session(runtime)["activity"] == RESTING


# --- usage from several sessions -------------------------------------------------------------------------------

R1, R2 = NOW + 3600, NOW + 9000


def saved_usage(runtime: Path) -> dict[str, object]:
    data = json.loads((runtime / "usage.json").read_text())
    assert isinstance(data, dict)
    return data


def test_an_idle_sessions_old_numbers_never_replace_newer_ones(runtime: Path) -> None:
    statusline(status(limits((12.0, R1)), session_id="idle"), now=NOW)
    statusline(status(limits((62.0, R2)), session_id="busy"), now=NOW + 10)
    statusline(status(limits((12.0, R1)), session_id="idle"), now=NOW + 20)  # a timer re-ran its status line
    assert saved_usage(runtime)["five_hour"] == {"used": 62.0, "resets_at": R2}
    assert saved_usage(runtime)["at"] == NOW + 10


def test_a_session_whose_numbers_change_is_believed(runtime: Path) -> None:
    """As after signing in to another account: its window may even reset sooner."""
    statusline(status(limits((90.0, R2))), now=NOW)
    statusline(status(limits((5.0, R1))), now=NOW + 10)
    assert saved_usage(runtime)["five_hour"] == {"used": 5.0, "resets_at": R1}


def test_a_new_api_reply_with_the_same_numbers_counts_as_fresh(runtime: Path) -> None:
    statusline(status(limits((40.0, R1)), cost={"total_api_duration_ms": 1000}), now=NOW)
    statusline(status(limits((40.0, R1)), cost={"total_api_duration_ms": 2500}), now=NOW + 99)
    assert saved_usage(runtime)["at"] == NOW + 99


def test_a_window_missing_from_a_report_is_kept(runtime: Path) -> None:
    statusline(status(limits((40.0, R1), (15.0, R2))), now=NOW)
    statusline(status(limits((41.0, R1))), now=NOW + 10)
    assert saved_usage(runtime)["seven_day"] == {"used": 15.0, "resets_at": R2}
    assert saved_usage(runtime)["five_hour"] == {"used": 41.0, "resets_at": R1}


def test_in_the_same_window_the_higher_number_is_kept(runtime: Path) -> None:
    statusline(status(limits((41.0, R1)), session_id="one"), now=NOW)
    statusline(status(limits((40.0, R1)), session_id="two"), now=NOW + 1)  # replied a moment before "one"
    assert saved_usage(runtime)["five_hour"] == {"used": 41.0, "resets_at": R1}


def test_a_session_file_claiming_schema_true_is_not_ours() -> None:
    assert report.Session.from_json({"v": True, "activity": READING, "project": "x", "at": 1.0}) is None


# --- answers whose events don't look like the question ----------------------------------------------------------


def test_an_answered_question_comes_down_though_the_answer_changed_its_input(runtime: Path) -> None:
    question = {"questions": [{"question": "Which?", "options": ["a", "b"]}]}
    ask = event("PreToolUse", tool_name="AskUserQuestion", tool_input=question, tool_use_id="toolu_1")
    answered = event(
        "PostToolUse",
        tool_name="AskUserQuestion",
        tool_input={**question, "answers": {"Which?": "a"}},
        tool_use_id="toolu_1",
    )
    assert activity_after(runtime, (ask, NOW), (answered, NOW + 9)) == THINKING


def test_an_approved_command_edited_on_the_way_answers_the_alert(runtime: Path) -> None:
    edited = event("PostToolUse", tool_name="Bash", tool_input={"command": "rm -rf build/tmp"})
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW), (edited, NOW + 9)) == RUNNING


def test_a_sibling_tool_starting_with_the_prompt_leaves_the_alert_up(runtime: Path) -> None:
    sibling = event("PreToolUse", tool_name="Grep", tool_input={"pattern": "x"}, tool_use_id="toolu_2")
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW), (sibling, NOW + 0.5)) == NEEDS_YOU


def test_an_alert_that_lost_the_race_to_its_own_answer_stays_down(runtime: Path) -> None:
    hook(event("PreToolUse", **BASH_X), now=NOW)
    hook(event("PostToolUse", **BASH_X), now=NOW + 0.30)
    assert activity_after(runtime, (event("PermissionRequest", **BASH_X), NOW + 0.05)) == RUNNING


def test_a_late_status_line_after_the_end_brings_back_no_old_numbers(runtime: Path) -> None:
    statusline(status(limits((12.0, R1)), session_id="idle"), now=NOW)
    statusline(status(limits((62.0, R2)), session_id="busy"), now=NOW + 10)
    hook(event("SessionEnd", reason="exit", session_id="idle"), now=NOW + 20)
    statusline(status(limits((12.0, R1)), session_id="idle"), now=NOW + 20.5)
    assert saved_usage(runtime)["five_hour"] == {"used": 62.0, "resets_at": R2}


def test_a_status_line_that_only_drops_a_passed_window_does_not_freshen_old_numbers(runtime: Path) -> None:
    statusline(status(limits((40.0, R1), (15.0, R2)), cost={"total_api_duration_ms": 1000}), now=NOW)
    statusline(status(limits(week=(15.0, R2)), cost={"total_api_duration_ms": 1000}), now=NOW + 7 * 3600)
    assert saved_usage(runtime)["at"] == NOW
