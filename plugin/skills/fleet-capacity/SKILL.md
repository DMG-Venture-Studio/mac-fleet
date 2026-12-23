---
name: fleet-capacity
description: See what spare compute the user's other Macs offer right now - free lanes, CPU threads, RAM, Docker, architectures, tools - before deciding whether to parallelize, shard a suite or offload a long build. Use when asking "how much capacity is there", "can this run in parallel", "is the fleet up", or when the session-start fleet line is missing details you need.
allowed-tools: Bash("${CLAUDE_SKILL_DIR}/scripts/capacity.sh" *), Bash("${CLAUDE_PLUGIN_ROOT}/skills/fleet-offload/scripts/preflight.sh" *)
---

# fleet-capacity: what the fleet can take

```sh
"${CLAUDE_SKILL_DIR}/scripts/capacity.sh"            # verdict, totals, one row per worker (cached, no SSH, < 1 s)
"${CLAUDE_SKILL_DIR}/scripts/capacity.sh" --json     # the same, machine-readable
"${CLAUDE_SKILL_DIR}/scripts/capacity.sh" --live     # probe every worker first (several seconds)
```

The first line is the verdict: `fleet ready: 2 workers, 28 lanes free (docker, x86_64)`, `fleet busy: ...`, `fleet stale (last probe 3h ago)`, `fleet offline: run locally` or `not set up`. The cached view is refreshed in the background when it is older than 10 minutes, so a second look a minute later is fresher.

Read it as:

- **lanes free**: how many jobs can start now. Shard a suite into at most that many `fleet exec` calls.
- **a new caller may take N of M free lanes**: N is your fair share beside the test runs already counted (`lanes_for_new_caller.share`); start at most N shards, not M.
- **this Mac: ... safe to start another local driver or stack: yes/no**: the main Mac's load against its limit (`main_mac`). `fleet status --can-start` prints it as one line and exits 0 yes, 1 no, 2 unreadable, 125 fleet.toml invalid (every run refuses it too); ask it before starting another local driver or stack here.
- **CPU threads / RAM free**: across online workers; one lane is roughly one job's worth (`per_lane_gb` in fleet.toml).
- **docker**: at least one online worker has a running Docker engine, so Docker and compose builds can go there.
- **arch**: `x86_64` workers can build and test amd64 images natively; `arm64` ones match Apple Silicon.
- **tools**: binaries found on workers (`claude` means headless agent lanes can run there).
- **lanes running for this repo**: work this repo already has out; don't start the same thing twice.

`--json` fields: `state` (`ready`, `busy`, `stale`, `offline`, `not_set_up`, `worker`), `verdict`, `totals` (`workers`, `online`, `lanes_free`, `lanes_capacity`, `cpu_threads`, `ram_gb`, `ram_free_gb`, `docker`, `archs`, `tools`), `workers[]` (per worker, with `online`, `last_seen_age_s`, `error`), `repo.lanes_running[]`, `probe.age_s`, `main_mac` (`safe`, `load1`, `cpus`, `load_per_core`, `threshold`, `why`), `lanes_for_new_caller` (`free`, `share`, `runs`).

Before a big fan-out, confirm workers can really take jobs now: `"${CLAUDE_PLUGIN_ROOT}/skills/fleet-offload/scripts/preflight.sh"` (one SSH per worker in parallel, about 3 s). To run the work, use the `fleet-offload` skill.

If the verdict is `offline` or `not set up`, just work locally. Don't ask the user to fix the fleet in the middle of a task; if it matters, mention it once at the end (`fleet doctor` explains what's wrong).
