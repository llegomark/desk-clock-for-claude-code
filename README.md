# Desk clock for Claude Code

**Unofficial.** Not made by, affiliated with or endorsed by Anthropic or GeekMagic.

<p align="center">
  <img src="docs/screens/tour.gif" width="480" alt="The clock through a Claude Code session: thinking, reading, editing, testing, a permission prompt, committing, pushing, then your turn">
</p>
<p align="center"><sub>A Claude Code session on the clock, about 3 seconds per screen.</sub></p>

A GeekMagic **SmallTV-Ultra** desk clock shows, at a glance:

- **what Claude Code is doing right now:** reading, searching, writing, editing, running, testing, checking,
  building, committing, pushing, browsing, delegating, thinking;
- **when Claude needs you:** a red **NEEDS YOU** when a permission prompt is waiting, an amber **QUESTION** when Claude
  asks you something, and **YOUR TURN** when it has finished;
- **your usage limits:** the 5-hour and weekly limits as **% used**, each with the time until it resets. They update
  after every Claude reply.
- **several sessions at once:** with three or more working, a calm team screen instead of jumping between them.

Clawd, Claude Code's mascot, redrawn here as original pixel art, acts out each activity on the seawall of an animated
Manila Bay sunset.

<p align="center">
  <img src="docs/on-the-desk.webp" width="360" alt="The SmallTV-Ultra in an orange case under a monitor, showing NEEDS YOU with Clawd holding up a red sign, a +1 badge, and the 5-hour and weekly limits at 85% and 65%">
  <img src="docs/three-at-work.webp" width="360" alt="The same clock showing 3 AT WORK: three small Clawds busy on the seawall at sunset, with the 5-hour and weekly limits at 29% and 5%">
</p>
<p align="center"><sub>The real clock under a monitor. Left: a permission prompt is waiting, and one more session is waiting too
(+1). Right: three sessions at work.</sub></p>

## What Claude does, on the clock

Each picture below is exactly what the program sends to the clock: 240 × 240 pixels, on a 10-second loop. The numbers
and the project name are examples. `scripts/screens.py` renders them.

The top shows what Claude is doing, and in which project. The bottom shows your usage limits: **5H** is the 5-hour
limit and **WK** the weekly one. Each is shown as % used (green under 50, amber from 50, red from 80), with the time
until it resets on the right.

### While Claude works

<table>
  <tr>
    <td align="center"><img src="docs/screens/thinking.gif" width="240" alt="THINKING: Clawd with a thought bubble"><br><b>THINKING</b><br>You sent a prompt</td>
    <td align="center"><img src="docs/screens/reading.gif" width="240" alt="READING: Clawd reading a book"><br><b>READING</b><br>Reads a file</td>
    <td align="center"><img src="docs/screens/searching.gif" width="240" alt="SEARCHING: Clawd with a magnifying glass"><br><b>SEARCHING</b><br>Searches the code</td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screens/editing.gif" width="240" alt="EDITING: Clawd typing on a laptop"><br><b>EDITING</b><br>Edits a file</td>
    <td align="center"><img src="docs/screens/running.gif" width="240" alt="RUNNING: Clawd at a terminal"><br><b>RUNNING</b><br>Runs a shell command</td>
    <td align="center"><img src="docs/screens/testing.gif" width="240" alt="TESTING: Clawd ticking a clipboard"><br><b>TESTING</b><br>pytest, jest, go test, npm test…</td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screens/committing.gif" width="240" alt="COMMITTING: Clawd stamping a box"><br><b>COMMITTING</b><br><code>git commit</code></td>
    <td align="center"><img src="docs/screens/pushing.gif" width="240" alt="PUSHING: Clawd waving off a rocket"><br><b>PUSHING</b><br><code>git push</code>, <code>gh pr create</code></td>
    <td align="center"><img src="docs/screens/browsing.gif" width="240" alt="BROWSING: Clawd with a globe"><br><b>BROWSING</b><br>Fetches or searches the web</td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screens/delegating.gif" width="240" alt="DELEGATING: little helpers walking beside Clawd"><br><b>DELEGATING</b><br>Hands work to a subagent</td>
    <td align="center"><img src="docs/screens/planning.gif" width="240" alt="PLANNING: Clawd holding a clipboard"><br><b>PLANNING</b><br>Plan mode, to-do lists</td>
    <td align="center"><img src="docs/screens/tidying.gif" width="240" alt="TIDYING: Clawd sweeping"><br><b>TIDYING</b><br>Compacts the conversation</td>
  </tr>
</table>

More words for more of Claude's work:

- **WRITING:** a new file.
- **CHECKING:** linters, formatters and type checkers (ruff, mypy, eslint, tsc, phpstan…).
- **BUILDING:** make, docker build, npm run build…
- **INSTALLING:** npm install, uv add, pip install, composer…
- **REVIEWING:** git status, diff and log, gh pr view.
- **WORKING:** MCP and other tools.
- **READY:** a session has just started.

When one command does several things, such as `pytest && git commit && git push`, the clock shows the step furthest
along: pushing, then committing, testing, checking, building, installing, reviewing, running.

### When Claude needs you

NEEDS YOU and QUESTION blink inside a frame, and win over whatever any other session is doing. The badge in the
corner (**+1**) counts the other sessions that are also waiting for you: finished, asking, or stopped on an error or a
limit.

An alert stays up until it is answered: the tool runs, Claude moves on to something else, or the turn ends. A helper
agent working meanwhile doesn't hide it. Claude Code sends no event at the moment you approve a prompt, so after you
approve a long command, NEEDS YOU stays until that command finishes. If you press Esc on a prompt, nothing follows
until Claude Code's idle reminder, about a minute later, which brings up YOUR TURN.

<table>
  <tr>
    <td align="center"><img src="docs/screens/needs-you.gif" width="240" alt="NEEDS YOU: Clawd hopping with a red sign with an exclamation mark"><br><b>NEEDS YOU</b><br>A permission prompt is waiting</td>
    <td align="center"><img src="docs/screens/question.gif" width="240" alt="QUESTION: Clawd raising a sign with a question mark"><br><b>QUESTION</b><br>Claude asks you something</td>
    <td align="center"><img src="docs/screens/your-turn.gif" width="240" alt="YOUR TURN: Clawd sitting down and waving"><br><b>YOUR TURN</b><br>Claude has finished</td>
  </tr>
</table>

### Several sessions at once

<table>
  <tr>
    <td align="center" width="260"><img src="docs/screens/team.gif" width="240" alt="5 AT WORK: five small Clawds busy on the seawall, a +1 badge"><br><b>5 AT WORK</b><br>Five sessions working</td>
    <td>
      When three or more sessions are working at once, the clock stops jumping between them and shows the team: how
      many are at work, that many Clawds (up to five), and your usage. One account means one set of usage numbers,
      whichever session reports them.<br><br>
      The picture changes only when the count, the badge or the numbers do. It doesn't say which session is doing
      what: each Clawd keeps to its own task.<br><br>
      An alert from any session still takes over with its project name. The badge (<b>+1</b>) counts the sessions
      waiting for you: finished, or stopped on an error or a limit.
    </td>
  </tr>
</table>

### And the rest

<table>
  <tr>
    <td align="center"><img src="docs/screens/oops.gif" width="240" alt="OOPS: Clawd dizzy"><br><b>OOPS</b><br>A tool call failed (for 3 s)</td>
    <td align="center"><img src="docs/screens/limit.gif" width="240" alt="LIMIT: Clawd asleep, with the 5-hour limit at 100%"><br><b>LIMIT</b><br>Stopped at a usage limit</td>
    <td align="center"><img src="docs/screens/resting.gif" width="240" alt="RESTING: Clawd strolling the seawall"><br><b>RESTING</b><br>Nothing going on</td>
  </tr>
</table>

**ERROR** looks like OOPS, under its own banner, and stays: Claude Code stopped on an error that isn't a limit.

## How it works, and what it can see

```
Claude Code ──hooks (async)──┐
            ──status line────┤  deskclock-report  (standard library only, no network)
                             ▼
             $XDG_RUNTIME_DIR/deskclock/   (owner-only files)
                             ▼
             deskclock service ──HTTP, local network only──▶ the clock
```

- It uses only what Claude Code documents for this: **hooks** and the **status line**. It reads no credentials, no
  OAuth token and no keychain, never opens `~/.claude/.credentials.json`, and calls no Anthropic API.
- The usage numbers come from the `rate_limits` field Claude Code gives its status line (Pro and Max plans), so they
  are always for the account Claude Code is signed in to. There is nothing to configure when you switch accounts.
- The reporter keeps **only** an activity word, the project folder's name, a hashed session id, the usage
  percentages and times, and short keys that tie an alert to the tool call it waits for. The keys are hashes keyed
  by the session id, which is never written. Prompts, commands, file paths, file contents and Claude's messages are
  never written anywhere. A test checks this.
- The service's log names the activity and the usage numbers, never the project.
- Hooks run **in the background** (`"async": true`), never answer with a decision, and always exit 0. They cannot
  slow Claude down or change what it does.
- The service talks to one address: the clock's, which must be a private (local network) IP. It ignores proxy
  settings and refuses redirects. The one exception is the opt-in `scan` setting (below), which also sends
  `GET /v.json` to the other addresses of your computer's own /24 network while the clock isn't answering. Its systemd unit is sandboxed (read-only system and home, no new privileges). The
  unit also asks for an IP firewall limited to local-network ranges, but systemd applies that only to system
  services, so for this user service the program's own address check is what holds.
- One dependency: Pillow, pinned in `uv.lock`.

**Blind spot:** usage on claude.ai or the Claude apps while Claude Code is idle shows up only after Claude Code's next
reply.

## Requirements

- Linux with systemd (user services), Python 3.11+, [uv](https://docs.astral.sh/uv/)
- Claude Code on a Pro or Max plan, for the usage numbers. Activity and alerts work on any plan.
- A GeekMagic SmallTV-Ultra on the same local network as the computer (tested with firmware Ultra-V9.0.54).
  The one this was built with came from
  [Lazada Philippines](https://www.lazada.com.ph/products/i15700561648-s133943045216.html).

## Install

```bash
git clone https://github.com/llegomark/desk-clock-for-claude-code && cd desk-clock-for-claude-code
uv tool install .
deskclock setup --clock http://<the clock's IP> --start
```

`setup` does four things, and changes nothing unless the clock answers and you accept the hooks:

1. Checks the clock answers.
2. Shows you the exact change it will make to Claude Code's `settings.json` (our hooks and status line, nothing else),
   then asks before writing it. That is `~/.claude/settings.json`, or the one in `$CLAUDE_CONFIG_DIR`.
3. Writes `~/.config/deskclock/config.toml`.
4. Installs the `deskclock.service` user unit, and restarts the service if it is already running.

Running it again is safe: it keeps the choices already in the config unless you change them (`--clock`,
`--hide-project`, `--show-project`).

New Claude Code sessions pick up the hooks. The status line under Claude Code's prompt then shows your usage too.

Give the clock a fixed address in your router, so it doesn't move.

If it moves anyway, `deskclock setup --scan` (or `scan = true` in the config) lets the service look for it. When the
clock stops answering, the service asks the other addresses of your computer's private /24 network for
`http://<IP>/v.json`, at most every 5 minutes, and accepts a `SmallTV-Ultra` with firmware `Ultra-V9` or later. If
exactly one answers, the service drives it and saves its address as `clock` in the config; if none or several do, it
changes nothing. `deskclock run --scan` does the same for one run, including at startup if the configured clock
isn't there, without touching the `scan` setting. `deskclock doctor` shows whether scanning is on and what a scan finds.

## Everyday use

```bash
deskclock doctor                       # config, clock, hooks and service all fine?
journalctl --user -u deskclock -f      # what the service is doing
deskclock preview all --out preview    # render every picture to files, no clock needed
deskclock restore                      # stop the service and give the clock its own theme back
```

Settings in `~/.config/deskclock/config.toml`:

- `show_project = false` hides the project name.
- `uploads_per_hour` sets the target hourly upload budget (default 60).
- `max_uploads_per_hour` sets the hard cap (default 120, or the target if that is higher). The clock's flash wears
  with every upload.
  - Past the target, a new activity word waits, but a picture is still sent for an alert, for YOUR TURN, when one
    more session is waiting for you, whenever the usage numbers on the clock fall more than 2 points behind or a
    countdown moves on, and to leave a screen that would mislead once it's over (an answered alert, YOUR TURN, ERROR,
    LIMIT or OOPS).
  - Past the cap, only a new alert is sent, and its picture taken down once it is answered.
  - A picture with an older countdown stands in for up to 15 seconds while the new one is sent. Under an hour, the
    countdown steps 50M, 40M, 30M, 20M, 10M, 5M, 1M, so the last hour before a reset costs a few uploads, not one a
    minute.

## Uninstall

```bash
deskclock uninstall      # stops the service, removes exactly the hooks and status line setup added
uv tool uninstall desk-clock-for-claude-code
```

Stopping the service gives the clock its own theme and settings back. If the service wasn't running, or couldn't
reach the clock as it stopped, `uninstall` puts them back itself. It then removes our pictures from the clock. If your
own theme is the photo album, it leaves them: pick another theme on the clock, then run `deskclock uninstall` again.

## Development

```bash
uv sync
uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run mypy
uv run python scripts/screens.py    # after changing the art: re-render the README pictures in docs/screens/
```

## Licence

MIT. Clawd is Claude Code's mascot. The pixel art here is original, drawn for this project, and the
Manila Bay scene is original too. "Claude" and "Claude Code" are Anthropic's names, used only to say what this works
with.
