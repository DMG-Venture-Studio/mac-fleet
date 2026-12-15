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

The plugin's `bin/fleet` puts `fleet` on Claude's PATH. It finds your checkout through `~/.config/fleet/home`, which `./fleet` writes every time it runs, or through `FLEET_HOME`.

To install, in Claude Code:

```
/plugin marketplace add DMG-Venture-Studio/mac-fleet
/plugin install fleet@mac-fleet
```

Then ask "what in this repo could run on my other Macs?" or "why did that lane fail?", or invoke a skill directly, for example `/fleet:fleet-audit`.
