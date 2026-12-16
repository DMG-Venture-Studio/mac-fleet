---
name: fleet-init
description: Set up mac-fleet and add or retire worker Macs. Use when the user wants to start using fleet, connect spare Macs, add a new Mac, check that setup worked, retire a machine, or says "fleet init", "set up the fleet" or "add this Mac".
---

# fleet-init: set up the fleet and add machines

`fleet` is on your PATH while this plugin is enabled. The **driver** is the Mac you're running on. **Workers** are the Macs that run offloaded work. Workers are found through Tailscale.

The plugin carries the CLI, so no clone of mac-fleet is needed. fleet needs `uv` on the PATH (`brew install uv` on Apple Silicon, `sudo port install uv` on Intel); `fleet init` reports it. The user's configuration is `~/.config/fleet/fleet.toml` (created from the defaults the first time `fleet` runs) and fleet's state, keys included, is in `~/.local/share/fleet/state`; `fleet init --json` shows both under `home`. If `fleet` says this copy of the plugin has no CLI, the user should run `/plugin update fleet@mac-fleet`.

If `home.mode` is `checkout`, the user set fleet up from a clone before and its state is still there. Offer `fleet migrate-home --dry-run`, show what it would move, and run `fleet migrate-home` only with their yes.

## 1. Check the driver

Run `fleet init --json`.

- `checks[]`: each item has `ok`, `required` and `fix`. Report any failed required check with its fix, and stop until those are fixed.
- `on_tailnet`: fleet Macs already visible on Tailscale.
- `next`: the remaining steps.

If the user wants `fleet` available in every terminal, run `fleet init --link`. It symlinks into `~/.local/bin`. When fleet runs from the plugin, the link points into the plugin's versioned folder, so it needs `fleet init --link` again after a plugin update.

## 2. Add a worker

The user runs this **on the worker Mac**. It needs their password and a Tailscale login in a browser, so you can't run it for them:

```
curl -fsSL https://raw.githubusercontent.com/DMG-Venture-Studio/mac-fleet/main/bootstrap.sh | bash -s -- <name>
```

`<name>` is lowercase letters, digits and dashes, for example `i9a` or `studio`. Suggest one per machine, then wait until the user says bootstrap finished.

On an Intel Mac, bootstrap installs MacPorts and the base ports rather than Homebrew, because Homebrew has been Tier 3 on Intel since September 2026. It asks for the password and may show a Command Line Tools dialog. If `fleet up` later reports missing ports, give the user the `ssh -t <mac> sudo port -N install ...` line from its output to run. Don't add a sudo rule for `port`.

## 3. Provision

1. Run `fleet up --plan` and show which machines it will touch.
2. Get an explicit yes. `fleet up` installs software and changes settings on every online fleet Mac.
3. Run `fleet up`. On first contact it asks for the worker's password in the terminal. If you have no interactive terminal, ask the user to run `fleet up` themselves.
4. Read the report. Items under a machine are either warnings or steps only a person can do, like approving AlDente's helper or opening OrbStack once. List them for the user as a checklist.
5. Ask the user to run `fleet update` themselves in a terminal window of their own (Claude's shell has no terminal to type into). It runs `fleet up` again (harmless), then walks through the one-time steps doctor finds per worker, each asked y/N: Claude sign-in for agent lanes (`claude setup-token`; fleet reads the token on the worker and checks it with one tiny request), lock screen off, and FileVault off (with the tradeoff). They need the worker's password or a token, so don't run them from your shell and never ask for either in chat. `fleet update --check` shows what's pending and changes nothing.

After any later change (a new mac-fleet release, an edited `fleet.toml`, a repo's new worker setup) the user runs `fleet update` again. If it says the plugin is behind, they run `/plugin update fleet@mac-fleet` first.

Run `fleet up --only <name>` to provision one machine, or `fleet up --dry` to preview changes.

## 3b. Get workers ready for a repo

A worker should never need someone at its keyboard to get a repo's toolchain. If a repo needs pinned tools on the workers (a uv or Node version, a cache, a clone of a sibling repo), set it up through fleet, not by hand on the worker:

1. The repo commits `.fleet/worker-setup.sh`. That repo's own session writes it; don't add it to a repo you weren't asked to change. It must be idempotent and must not use sudo. It runs with a clean environment in the login shell lanes use, with `FLEET_REPO`, `FLEET_MACHINE`, `FLEET_REPO_SHA`, `FLEET_SETUP_DIR` and `FLEET_REPO_GIT` set and stdin closed.
2. With the user's go-ahead, add the repo to their `fleet.toml` (`~/.config/fleet/fleet.toml`; `fleet init --json` shows the path under `home.config`):
   ```toml
   [repos.<name>]
   path = "~/Dev/<name>"   # where the repo is on this Mac
   setup = true
   # setup_timeout = 600   # seconds per worker, default 600
   ```
3. `fleet up --plan` lists each repo's script and the commit it comes from. Only what's committed at HEAD ships.
4. After `fleet up`, each machine's report shows `setup <repo> @<sha>: ok` or the failure with the script's last lines. Full output is in `state/logs/setup/<machine>/<repo>.log`.

Packages that need root (GDAL, Postgres) go in `fleet.toml` under `[base]`, `[roles.*]` or `[machines]`, never in the script; fleet refuses a script that calls sudo. `fleet doctor` then compares the repo's pins with what each worker's SSH and lane shells actually find on PATH.

If the job would rather not depend on the worker's tools at all, its job file can set `[needs] image = "..."` so the lane runs inside that Docker image.

## 4. Verify

Run `fleet doctor --json` and walk through the findings with the `fleet-doctor` skill. Setup is done when there are no `error` findings and every worker shows reachable.

## 5. Tell each repo's sessions who does what

Run `fleet roles` and show the user the paragraph. It says the driver is the only seat, workers run fleet lanes only (no interactive sessions, no unique state), and heavy work goes through the fleet. Offer to add it to the CLAUDE.md of the repo you're in. Edit a repo's CLAUDE.md only with the user's yes, and only the repo they name; `fleet roles` itself never writes files. `fleet roles --plain` drops the Markdown.

Then run `fleet roles --user` and offer to add that paragraph to `~/.claude/CLAUDE.md`, with the user's yes. It tells every session, in any repo, to reach for `fleet exec` for full test suites, Docker builds and multi-minute jobs (and to split long suites into parallel execs), and to keep quick work local.

Workers never host interactive sessions. If a step seems to need someone at a worker, look for a way to do it from the driver first: `ssh -t <worker> ...` for a password or a one-time sign-in, or a lane.

## Retire a machine

Confirm first, then run `fleet rm <name>` followed by `fleet up`. The second run revokes its key on every other machine. If the Mac is still on Tailscale with a `fleet-` name, the next `up` adds it back, so tell the user to rename it or remove it from the tailnet.

## Don't

- Don't run `bootstrap.sh` over SSH. It needs the local user at the keyboard.
- Don't fix a worker's PATH or tools by hand in an SSH session. Put the fix in the repo's `.fleet/worker-setup.sh` or in `fleet.toml`, then `fleet up`, so the next worker gets it too.
- Don't run `fleet up` or `fleet rm` without the user's go-ahead.
- Don't read, copy or print anything in `state/keys/`. `fleet migrate-home` moves that folder without opening the keys; don't move it by hand.
