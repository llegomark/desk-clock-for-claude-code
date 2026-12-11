# Security

## What this program touches

| It reads | It writes | It talks to |
|---|---|---|
| The JSON that Claude Code pipes to its hooks and status line | `$XDG_RUNTIME_DIR/deskclock/` (0700 folder, 0600 files; on macOS `~/.cache/deskclock/run`) | The clock's private (LAN) IP, over HTTP |
| `~/.config/deskclock/config.toml` | `~/.local/state/deskclock/original.json` (the clock's theme before we took over) | Nothing else |
| `~/.claude/settings.json`, only during `setup`, `uninstall` and `doctor` | `~/.claude/settings.json`, only during `setup` and `uninstall`, after showing the diff and asking | |

It never reads `~/.claude/.credentials.json`, a keychain or an OAuth token, and never calls an Anthropic API.

## Rules the code keeps (and tests check)

- **The reporter** (`deskclock.report`) uses only the standard library. It runs with an absolute interpreter path in
  isolated mode (`python -I`), so a repository Claude works in can't plant modules or `PYTHON*` settings that it would
  load.
  - It writes only: activity word, sanitised folder name, hashed session id, usage numbers, times.
  - Hooks are `async`, print nothing and always exit 0.
- **The service** accepts only a private IP for the clock. It ignores proxy variables and refuses redirects, and never
  sends `/set?clear=image`, which would empty the clock's album. It deletes or overwrites only its own `dc-*` files,
  and never the one on screen.
- **The systemd unit:**
  - `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp`
  - restricted address families
  - `IPAddressDeny=any` with only local-network ranges allowed. systemd enforces this only for system services;
    in a user service it is ignored (systemd logs "not running as root"), so the client's own private-IP check is
    the guard that holds.
- **The macOS LaunchAgent** (`~/Library/LaunchAgents/local.deskclock.plist`, run with `launchctl` in your own login
  session):
  - It runs as you, with no elevated rights, and starts nothing but `deskclock run`.
  - It has none of the systemd unit's sandboxing: no read-only home, no address-family limit, no IP firewall.
    launchd offers no equivalent for a user agent, so the client's own private-IP check is the only
    guard on where it connects.
  - The service's output goes to `~/.local/state/deskclock/deskclock.log`, which holds the same kind of text the
    service prints (no tokens or credentials).
  - `deskclock setup` leaves the agent disabled until you start it, and `deskclock uninstall` unloads it and removes
    the plist and the log.

## The clock itself

The SmallTV-Ultra has no authentication. Anyone on your network can change what it shows, with or without this
program. The pictures carry your usage percentages, Claude's activity word and, unless you turn it off, the project
folder's name. Set `show_project = false` if that matters on your network.

## Reporting a problem

Please open a private security advisory on the repository rather than a public issue.
