# Desk clock for Claude Code

**Unofficial.** Not made by, affiliated with or endorsed by Anthropic or GeekMagic.

A GeekMagic **SmallTV-Ultra** desk clock shows, at a glance:

- **what Claude Code is doing right now:** reading, searching, writing, editing, running, testing, checking,
  building, committing, pushing, browsing, delegating, thinking;
- **when Claude needs you:** a red **NEEDS YOU** when a permission prompt is waiting, an amber **QUESTION** when Claude
  asks you something, and **YOUR TURN** when it has finished;
- **your usage limits:** the 5-hour and weekly limits as **% used**, each with the time until it resets. They update
  after every Claude reply.

Clawd, Claude Code's mascot, redrawn here as original pixel art, acts out each activity on the seawall of an animated
Manila Bay sunset.

```
┌────────────────────────────┐
│ EDITING                    │  what Claude is doing
│ MY-PROJECT                 │  in which project
│      ☀    sunset bay       │
│ ▀▀▀▀ Clawd at a laptop ▀▀▀ │
├────────────────────────────┤
│ 5H   43% ████░░░░      2H  │  % used, time until reset
│ WK   15% █░░░░░░░      5D  │
└────────────────────────────┘
```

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
  percentages and times. Prompts, commands, file paths, file contents and Claude's messages are never written
  anywhere. A test checks this.
- Hooks run **in the background** (`"async": true`), never answer with a decision, and always exit 0. They cannot
  slow Claude down or change what it does.
- The service talks to one address: the clock's, which must be a private (local network) IP. It ignores proxy
  settings and refuses redirects. Its systemd unit is sandboxed (read-only system and home, no new privileges). The
  unit also asks for an IP firewall limited to local-network ranges, but systemd applies that only to system
  services, so for this user service the program's own address check is what holds.
- One dependency: Pillow, pinned in `uv.lock`.

**Blind spot:** usage on claude.ai or the Claude apps while Claude Code is idle shows up only after Claude Code's next
reply.

## Requirements

- Linux with systemd (user services), Python 3.11+, [uv](https://docs.astral.sh/uv/)
- Claude Code on a Pro or Max plan, for the usage numbers. Activity and alerts work on any plan.
- A GeekMagic SmallTV-Ultra on the same local network as the computer (tested with firmware Ultra-V9.0.54)

## Install

```bash
git clone https://github.com/llegomark/desk-clock-for-claude-code && cd desk-clock-for-claude-code
uv tool install .
deskclock setup --clock http://<the clock's IP> --start
```

`setup` does four things:

1. Checks the clock answers.
2. Writes `~/.config/deskclock/config.toml`.
3. Installs the `deskclock.service` user unit.
4. Shows you the exact change it will make to `~/.claude/settings.json` (our hooks and status line, nothing else),
   then asks before writing it.

New Claude Code sessions pick up the hooks. The status line under Claude Code's prompt then shows your usage too.

Give the clock a fixed address in your router, so it doesn't move.

## Everyday use

```bash
deskclock doctor                       # config, clock, hooks and service all fine?
journalctl --user -u deskclock -f      # what the service is doing
deskclock preview all --out preview    # render every picture to files, no clock needed
deskclock restore                      # give the clock back the theme it had before
```

Settings in `~/.config/deskclock/config.toml`:

- `show_project = false` hides the project name.
- `uploads_per_hour` sets the target hourly upload budget (default 60).
- `max_uploads_per_hour` sets the hard cap (default 120). The clock's flash wears with every upload. Past the target,
  only what's on screen and the alerts are refreshed; past the cap, only the alerts are sent.

## Uninstall

```bash
deskclock uninstall      # stops the service, removes exactly the hooks and status line setup added
deskclock restore        # optional: the clock's own theme back
uv tool uninstall desk-clock-for-claude-code
```

## Development

```bash
uv sync
uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run mypy
```

## Licence

MIT. Clawd is Claude Code's mascot. The pixel art here is original, drawn for this project, and the
Manila Bay scene is original too. "Claude" and "Claude Code" are Anthropic's names, used only to say what this works
with.
