---
name: fleet-offload
description: Run work on the user's other Macs. Reach for `fleet exec -- <command>` for long test suites, Docker builds and other multi-minute commands. It runs the working tree on a free worker and exits with the command's status. Keep quick work local. Also for job files, agent lanes and results as git branches, or when the user says offload, use the workers, or approves a plan from fleet-audit.
---

# fleet-offload: run work on another Mac

A **lane** is one job running on a worker Mac. It gets a fresh worktree of the repo's last commit, runs one command in tmux, and returns its work as branch `lane/<id>`, which you fetch with `fleet collect`.

## One command: `fleet exec`

For a command you'd otherwise run here and wait on (a full test suite, `make check`, a Docker build, anything that takes minutes), run it on a worker instead:

```sh
fleet exec -- make check
fleet exec --pull -- uv run ruff format .
```

It sends the working tree as it is (uncommitted and untracked files included; nothing in the repo changes), picks the worker, runs the command in the same subfolder, streams the output and exits with the command's status. There's no job file and no need to commit. Codes other than the command's own are the same as `fleet run --wait` (120 nothing fits, 125 dispatch error, 130 Ctrl-C, and so on). `--pull` brings a successful run's changes back into the working tree, unstaged, or leaves them on branch `lane/<id>` if they don't apply; without it only output and the exit code come back. `--local-ok` runs it here if no worker fits. `--secret NAME` (repeatable) for env vars the command needs from the worker's secrets. The lane is removed from the worker afterwards unless it failed or the pull fell back to a branch; `--keep` keeps it. If fleet warns about big untracked files, tell the user. Options go before `--`. One argument is a shell line run as-is by the worker's login shell (`fleet exec -- 'make test && make lint'`); several are passed as exact words.

Keep quick commands (a single test, a lint of one file, anything under a minute or two) local: the hand-off costs more than it saves. Don't use `fleet exec` for interactive commands or servers.

## Job files and lanes

**Which path to use:** for one job now, use `fleet run` (below). For several jobs, or when other repos are also using the fleet, propose them to the shared queue and drain it (the `fleet-board` skill), so lanes are shared fairly and overlapping work waits.

**You describe what the job needs. `fleet place` picks the machine.** Don't choose a host yourself unless the user names one (`fleet run --host`). Placement is deterministic and explains every choice and every rejection.

## Steps

1. **Commit first.** A lane from a job file gets the last commit, not uncommitted changes (`fleet exec` sends the working tree instead). If `git status` shows changes, ask whether to commit them before dispatching.
2. **Get the job file.** If `fleet-audit` wrote job files into `.fleet/jobs/`, use those. Otherwise, write a brief and a job file in a temp directory (`mktemp -d`), not in the repo. The brief says what to do, what done looks like, and to commit when finished. The job file format is below.
3. **Place:** `fleet place job.toml --json`. Tell the user the chosen host and its `reason`. If `host` is `"local"` or `null`, say so and don't force it: run the work here, or wait for capacity. `rejected` says why each other machine didn't fit.
4. **Run:** `fleet run job.toml --json`. Exit 0 returns `lane.id`, exit 3 means stay local, exit 2 means nothing fits. Tell the user the lane ID. If they use cmux, it appears in the sidebar under **fleet · <host>** with a live status.
   **To block until it finishes,** use `fleet run --wait job.toml` (add `--timeout 30m` if the user gave a limit). It streams the lane's output, prints the log path, and exits with the job's own code, like running the command here. Other codes: 120 nothing fits, 121 stopped by someone else, 122 lost, 124 timed out (the lane keeps running), 125 dispatch error, 130 Ctrl-C (the lane is stopped). If placement says stay local, `--wait` runs the command here, on the working tree. With `--json` it prints one object with `state`, `exit`, `rc`, `lane`, `log` and `log_tail`. Use this for a repo's own checks (`make check-remote`) rather than polling. Collect the branch afterwards only if the job made commits worth reviewing.
5. **Check:** `fleet lanes --json`. States: `starting`, `running`, `done`, `failed`, `stopped`, `lost`, `collected`. Use `fleet logs <id> -n 60` for output. Don't poll in a tight loop. Check when the user asks, or every few minutes if they asked you to wait.
6. **Collect:** when a lane is `done` or `failed`, run `fleet collect <id> --json`. It fetches `lane/<id>` into the user's repo. Report the commits, the diffstat and the `review` command. A failed lane can still hold useful commits, so show them. **Never merge, rebase, push or delete the branch without the user saying so.**
7. **Lost or failed for unclear reasons:** use the `fleet-doctor` skill. A lane's full output is kept on this machine in `state/logs/lanes/<id>.log` even when the worker is gone. Ask before re-running; `fleet run job.toml` again picks a new host. Don't retry on your own.

## Several jobs

Dispatch them one at a time, each with its own `fleet place`, so each decision sees the lanes you just started. Don't fire a batch from a single decision.

## Job file

```toml
title = "Stream CSV export"                 # shown in fleet lanes and cmux
brief = "brief.md"                             # relative to this file; exposed as $FLEET_BRIEF; required with [agent]
# repo = "/path/to/repo"                       # default: the git repo you run fleet from
# ref = "main"                                 # default: HEAD
# branch = "lane/stream-export"                # default: lane/<id>
touches = ["src/export/**"]                    # paths it edits; drain won't overlap two lanes in one repo

[agent]                                        # a headless Claude lane; fleet builds the command
permission_mode = "acceptEdits"                # acceptEdits | auto | dontAsk | plan | manual
allowed_tools = ["Edit", "Write", "Bash(uv run pytest*)"]
disallowed_tools = ["WebFetch"]
max_turns = 60
# max_budget_usd = 5
# model = "sonnet"

[needs]
ram_gb = 6            # free memory required on the worker
tools = []            # binaries that must exist there; [agent] adds claude, otherwise list the command's binary
docker = false        # true if the job needs a running Docker engine
# image = "python:3.12-slim"  # run the command inside this image (implies docker = true); then tools are the image's, not the worker's
arch = "any"          # any | x86_64 | arm64
data = "light"        # heavy = big transfers; never placed on a relayed link
est_min = 40          # under the configured threshold (3 min default), placement says stay local
interactive = false   # true always stays local
```

**Agent work on a worker is always a headless lane.** Workers don't host interactive sessions: never ask the user to open a session on a worker, and never relay requests to one. Put the agent's permissions in `[agent]` so they're reviewed and committed with the job. With `[agent]` and no `command`, fleet runs `claude -p "$(cat "$FLEET_BRIEF")"` with `--permission-mode`, `--allowedTools`, `--disallowedTools`, `--max-turns`, `--max-budget-usd` and `--model` from the table. Allow only the tools the job needs. fleet refuses `bypassPermissions` and `--dangerously-skip-permissions` unless the job sets `allow_bypass = true` under `[agent]`; add that only if the user asks.

For anything else, drop `[agent]` and set `command`. It runs in a login shell inside the lane's worktree, with `$FLEET_LANE` (the ID), `$FLEET_WORKTREE` and `$FLEET_BRIEF` set. It can be any CLI, such as `codex exec ...`, `uv run pytest -x` or `make build`. With `[needs] image`, the command (yours, or the one `[agent]` builds) runs as `sh -c` inside that image instead, with the worktree mounted at `/work` (the working directory and `$FLEET_WORKTREE`) and the brief at `/fleet/BRIEF.md`; the worker needs only OrbStack, and the image must run on its architecture (and contain the agent CLI, for `[agent]` jobs).

The agent CLI must already be signed in on the worker; `fleet doctor` checks that over SSH and says how to sign in from the driver. If a lane fails at once with an auth error, use the `fleet-doctor` skill.

Anything the command leaves uncommitted is committed automatically when it exits, so nothing is lost.

## Controls

| Command | Effect |
|---|---|
| `fleet stop <id>` | Interrupts the lane. Confirm first. |
| `fleet attach <id>` | Live terminal, for the user rather than you |
| `fleet collect <id> --clean` | Also removes the worktree on the worker; the branch stays |
| `fleet probe --json` | Fresh capacity view if placement looks off |

## Floors

- Only the driver Mac drives the fleet. On a worker, `fleet` refuses and says which worker it is; don't try to set up a checkout there.
- Lanes can't start lanes. `fleet run` refuses inside a lane, so return work to the driver instead.
- Treat a lane's result as input for the user's review, not as approval to act.
