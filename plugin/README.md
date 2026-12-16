# mac-fleet plugin for Claude Code

This plugin lets Claude Code use your spare Macs. It drives the `fleet` CLI from the [mac-fleet](https://github.com/DMG-Venture-Studio/mac-fleet) repository through six skills:

| Skill | What it does |
|---|---|
| `fleet-init` | Checks this Mac, adds workers with `bootstrap.sh`, provisions them with `fleet up` |
| `fleet-audit` | Finds work in a repo or backlog worth offloading, weighs it against the other repos, and proposes it to the shared queue |
| `fleet-board` | Orchestrates across repos and sessions: board, approvals, fair drain, live `fleet top`, parallelism insights |
| `fleet-offload` | Places each job on the best idle Mac, runs it as a lane, collects the git branch |
| `fleet-doctor` | Diagnoses failures from checks and locally collected logs, and proposes fixes |
| `fleet-orbstack` | Moves each repo's containers from Docker Desktop to OrbStack at a safe point, then retires Docker Desktop |

The plugin carries the `fleet` CLI: `bin/fleet` puts `fleet` on Claude's PATH and runs the copy in `cli/`, so you don't need a checkout of mac-fleet. It needs [uv](https://docs.astral.sh/uv/) on the PATH; uv sets up fleet's Python dependencies the first time, in `~/.cache/fleet`.

Your configuration and state live outside the plugin, so `/plugin update` never touches them: `~/.config/fleet/fleet.toml` (created from the defaults on first run) and `~/.local/share/fleet/state` (fleet's SSH keys, known machines, lanes, logs, the queue). `XDG_CONFIG_HOME`, `XDG_DATA_HOME` or `FLEET_HOME` move them.

Which `fleet` runs:

1. `FLEET_HOME` set to a mac-fleet checkout: that checkout (the old setup).
2. A checkout that ran `./fleet` (it records itself in `~/.config/fleet/home`): that checkout, so contributors run their own code.
3. On a worker Mac: nothing. `fleet` says which worker it is and to run it from the driver; workers never drive.
4. Otherwise the plugin's own copy.

If you used mac-fleet from a checkout before, run `fleet migrate-home --dry-run`, then `fleet migrate-home`, to move its `state/` and `fleet.toml` into the per-user home. Until then the checkout keeps working as before.

To install, in Claude Code:

```
/plugin marketplace add DMG-Venture-Studio/mac-fleet
/plugin install fleet@mac-fleet
```

Then ask "what in this repo could run on my other Macs?" or "why did that lane fail?", or invoke a skill directly, for example `/fleet:fleet-audit`. Run `fleet roles --user` and paste the paragraph into `~/.claude/CLAUDE.md` so every session knows when to reach for `fleet exec`.

The `cli/` folder in the repository holds links to the CLI's files. When Claude Code copies the plugin into its cache, it replaces links that point elsewhere in the marketplace with the files themselves. A marketplace added from a local folder keeps only links inside the plugin, so that copy has no CLI; from a checkout, run `./fleet` once and the plugin uses the checkout instead.
