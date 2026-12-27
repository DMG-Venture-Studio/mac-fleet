# mac-fleet plugin for Claude Code

This plugin lets Claude Code use your spare Macs. It drives the `fleet` CLI from the [mac-fleet](https://github.com/DMG-Venture-Studio/mac-fleet) repository through seven skills and a SessionStart hook:

| Skill | What it does |
|---|---|
| `fleet-init` | Checks this Mac, adds workers with `bootstrap.sh`, provisions them with `fleet up` |
| `fleet-audit` | Plans what to offload: on its own for the session's own long work (audit, plan, exec), or for the user as proposals to the shared queue |
| `fleet-board` | Orchestrates across repos and sessions: board, approvals, fair drain, live `fleet top`, parallelism insights |
| `fleet-offload` | Runs slow work (full suites, Docker builds, shards in parallel) on a worker with `fleet exec`, on its own when the fleet is ready; falls back to running here. Job files, agent lanes and branches in `reference/lanes.md`; `scripts/preflight.sh` checks workers can take a job in ~3 s |
| `fleet-capacity` | What the fleet can take now: free lanes, CPU threads, RAM, Docker, architectures, tools (`scripts/capacity.sh`, cached, no SSH) |
| `fleet-doctor` | Diagnoses failures from checks and locally collected logs, and proposes fixes |
| `fleet-orbstack` | Moves each repo's containers from Docker Desktop to OrbStack at a safe point, then retires Docker Desktop |

**Session start.** `hooks/hooks.json` runs `hooks/session-start.sh` when a session starts, clears or compacts. It runs `fleet status` from cached state (no SSH; about 0.1 s, cut off at 1.5 s) and adds up to six lines to the session's context: the verdict (`fleet ready: 2 workers, 10 lanes free (docker, x86_64)`), capacity, when to reach for `fleet exec`, and to run locally if the fleet fails. Offline: one line. Not set up, on a worker Mac, or in a lane: nothing. It never fails a session and never prints errors. Set `FLEET_HOOK=0` in your environment to turn it off.

The plugin carries the `fleet` CLI: `bin/fleet` puts `fleet` on Claude's PATH and runs the copy in `cli/`, so you don't need a checkout of mac-fleet. It needs [uv](https://docs.astral.sh/uv/) on the PATH; uv sets up fleet's Python dependencies the first time, in `~/.cache/fleet`.

Your configuration and state live outside the plugin, so `/plugin update` never touches them: `~/.config/fleet/fleet.toml` (created from the defaults on first run) and `~/.local/share/fleet/state` (fleet's SSH keys, known machines, lanes, logs, the queue). `XDG_CONFIG_HOME`, `XDG_DATA_HOME` or `FLEET_HOME` move them.

Which `fleet` runs:

1. `FLEET_HOME` set to a mac-fleet checkout: that checkout (the old setup).
2. A checkout that ran `./fleet` (it records itself in `~/.config/fleet/home`): that checkout, so contributors run their own code. It records itself only when nothing is recorded or the recorded checkout is gone, never from a `.claude/worktrees/` worktree, and not with `FLEET_NO_RECORD=1`; to switch, delete the file and run `./fleet` in the checkout you want.
3. On a worker Mac: nothing. `fleet` says which worker it is and to run it from the driver; workers never drive.
4. Otherwise the plugin's own copy.

If you used mac-fleet from a checkout before, run `fleet migrate-home --dry-run`, then `fleet migrate-home`, to move its `state/` and `fleet.toml` into the per-user home. Until then the checkout keeps working as before.

To install, in Claude Code:

```
/plugin marketplace add DMG-Venture-Studio/mac-fleet
/plugin install fleet@mac-fleet
```

Then ask "what in this repo could run on my other Macs?" or "why did that lane fail?", or invoke a skill directly, for example `/fleet:fleet-audit`. The session-start hook already tells each session when to reach for `fleet exec`; `fleet roles --user` prints the same rules as a paragraph for `~/.claude/CLAUDE.md` if you want them there too.

The `cli/` folder in the repository holds links to the CLI's files. When Claude Code copies the plugin into its cache, it replaces links that point elsewhere in the marketplace with the files themselves. A marketplace added from a local folder keeps only links inside the plugin, so that copy has no CLI; from a checkout, run `./fleet` once and the plugin uses the checkout instead.

## Keeping every Mac up to date

`fleet doctor` ends with a Versions block: fleet, the lane runner, the fleet plugin, serial-build and Claude Code on each Mac, against the latest. `fleet doctor --fix` shows the plan, asks, and updates what is behind without disturbing running lanes or drivers. `fleet doctor --pin <item>=<version>` puts an older version back and holds it (`--unpin <item>` lets go); each update prints the command that undoes it. `--project <folder>` limits either to the plugin installed for one project, and `--scope <user|project|local|managed>` to one kind of install (`user` is the whole account's).

## Keeping Spotlight out of the clones fleet makes

Spotlight skips any folder whose name ends in `.noindex`; it ignores a `.metadata_never_index` file in a subfolder. Fleet names its own bulky folders that way (a detached job's checkout, a test run's logs and junit, the collected-test cache). For a clone your own tooling makes, name the folder the same way, for example `git clone <url> checkouts/app.noindex`. Nothing here changes a system setting.
