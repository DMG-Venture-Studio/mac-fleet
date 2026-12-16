# Job files and lanes: the longer path

Use this when the work is an agent task, should come back as a branch to review, or should go through the shared queue. For one command you would otherwise run here, `fleet exec` (in SKILL.md) is simpler.

## Which path

**Which path to use:** for one job now, use `fleet run` (below). For several jobs, or when other repos are also using the fleet, propose them to the shared queue and drain it (the `fleet-board` skill), so lanes are shared fairly and overlapping work waits.

**You describe what the job needs. `fleet place` picks the machine.** Don't choose a host yourself unless the user names one (`fleet run --host`). Placement is deterministic and explains every choice and every rejection.

## Steps

1. **Commit first.** A lane from a job file gets the last commit, not uncommitted changes (`fleet exec` sends the working tree instead). If `git status` shows changes, ask whether to commit them before dispatching.
2. **Get the job file.** If `fleet-audit` wrote job files into `.fleet/jobs/`, use those. Otherwise, write a brief and a job file in a temp directory (`mktemp -d`), not in the repo. The brief says what to do, what done looks like, and to commit when finished. The job file format is below.
3. **Place:** `fleet place job.toml --json`. Tell the user the chosen host and its `reason`. If `host` is `"local"` or `null`, say so and don't force it: run the work here, or wait for capacity. `rejected` says why each other machine didn't fit.
4. **Run:** `fleet run job.toml --json`. Exit 0 returns `lane.id`, exit 3 means stay local, exit 2 means nothing fits. Tell the user the lane ID. If they use cmux, it appears in the sidebar under **fleet · <host>** with a live status.
   **To block until it finishes,** use `fleet run --wait -q job.toml` (`-q` drops fleet's progress lines; add `--timeout 30m` if the user gave a limit). It streams the lane's output, prints the log path (with `-q`, only when it fails), and exits with the job's own code, like running the command here. When fleet itself fails it also prints a stderr line starting `fleet: FLEET-ERROR` and exits 120 nothing fits, 121 stopped by someone else, 122 lost, 124 timed out (the lane keeps running) or 125 dispatch error; without that line the code is the job's own. 130 is Ctrl-C (the lane is stopped). If placement says stay local, or no worker fits or answers, or the hand-off fails before the job starts, `--wait` runs the command here, on the working tree, and says why in one line (`--remote-only` exits 120/125 instead). `[agent]` and container (`needs.image`) jobs never run here. With `--json` it prints one object with `state`, `exit`, `rc`, `lane`, `log` and `log_tail`. Use this for a repo's own checks (`make check-remote`) rather than polling. Collect the branch afterwards only if the job made commits worth reviewing.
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
role = "implement"                             # the repo's .fleet/agents.toml fills in model, budget, permissions
permission_mode = "acceptEdits"                # acceptEdits | auto | dontAsk | plan | manual
allowed_tools = ["Edit", "Write", "Bash(uv run pytest*)"]
disallowed_tools = ["WebFetch"]
max_turns = 60
# max_budget_usd = 2                          # caps: the role's, or $5 and 80 turns with no policy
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

**Agent work on a worker is always a headless lane.** Workers don't host interactive sessions: never ask the user to open a session on a worker, and never relay requests to one. Put the agent's permissions in `[agent]` so they're reviewed and committed with the job. With `[agent]` and no `command`, fleet runs `claude -p "$(cat "$FLEET_BRIEF")"` with `--permission-mode`, `--allowedTools`, `--disallowedTools`, `--max-turns`, `--max-budget-usd` and `--model` from the table. Allow only the tools the job needs. fleet refuses `bypassPermissions` and `--dangerously-skip-permissions` unless the job sets `allow_bypass = true` under `[agent]` (or the user set `[agent] allow_bypass = true` in fleet.toml), and never where the repo's policy forbids it; add `allow_bypass` only if the user asks.

**The repo's agent policy.** A committed `.fleet/agents.toml` names roles (`fleet roles --policy` shows them). Set `role` and only what differs: the role gives the model, permission mode, budget and turn caps, tools and the secrets a job may name, and a job may only go stricter or cheaper. fleet refuses, with a pointer, a model the role doesn't list, a budget or turn count above its cap, a looser permission mode, tools or secrets it doesn't allow, a role that runs on the chair (`plan`, usually `review`: do that in this session and send the steps out as `implement` lanes), and an agent job whose brief only asks to run the tests (that is `fleet test`). With a policy, don't write `command` for an agent: fleet builds it. Agent lanes see only the secrets their job lists in `[needs] secrets` plus `CLAUDE_CODE_OAUTH_TOKEN`; name every secret the work needs. A repo with no policy: `fleet audit` drafts one; offer it to the user, don't write it yourself.

For anything else, drop `[agent]` and set `command`. It runs in a login shell inside the lane's worktree, with `$FLEET_LANE` (the ID), `$FLEET_WORKTREE` and `$FLEET_BRIEF` set. It can be any CLI, such as `codex exec ...`, `uv run pytest -x` or `make build`. With `[needs] image`, the command (yours, or the one `[agent]` builds) runs as `sh -c` inside that image instead, with the worktree mounted at `/work` (the working directory and `$FLEET_WORKTREE`) and the brief at `/fleet/BRIEF.md`; the worker needs only OrbStack, and the image must run on its architecture (and contain the agent CLI, for `[agent]` jobs).

The agent CLI must already be signed in on the worker; `fleet doctor` checks that over SSH and says how to sign in from the driver. If a lane fails at once with an auth error, use the `fleet-doctor` skill.

Anything the command leaves uncommitted is committed automatically when it exits, so nothing is lost.

## Warm slots and lane hooks

A lane runs in a warm slot on the worker, `~/.fleet/slots/<repo>/<n>`: the same path each time, reset to the job's commit with `git checkout -f --detach` and `git clean -ffdx`, keeping `.venv`, `node_modules`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache` and `target`. So a second job on the same repo skips `uv sync` or `npm ci`; don't add your own caching. `$FLEET_SLOT` is the slot number (empty when every slot was busy and the lane got a fresh worktree in `~/.fleet/work/<id>`).

- More paths to keep: `[repos.<name>] keep = [...]` in fleet.toml, or a committed `.fleet/keep` (one `.gitignore` pattern per line). Keep only ignored paths; anything else a lane leaves is committed to its branch.
- `[repos.<name>] slots = N` sets the number of slots, `slots = false` turns them off for the repo (`[lanes] slots = false` for every repo).
- `.fleet/lane-pre.sh` and `.fleet/lane-post.sh`, committed in the repo, run in the checkout before and after the command, with `FLEET_SLOT`, `FLEET_LANE`, `FLEET_CPUS` (and `FLEET_RC` for post). A failing pre hook skips the command. The post hook runs even after a failure, Ctrl-C or `fleet stop`. Typical use: bring a Docker Compose stack up once (its project name and ports hashed from the checkout path stay the same per slot) and keep it warm, or `docker compose down -v` at the end. The repo's `examples/warm-slots/` shows it.
- Leftovers: `fleet gc` (dry run) lists compose projects started from a lane checkout that is gone, and lane worktrees and branches older than 7 days that were already collected; `fleet gc --yes` removes them. It never touches a compose project with a container from outside `~/.fleet`. Run it with `--yes` only when the user agrees.

## Controls

| Command | Effect |
|---|---|
| `fleet stop <id>` | Interrupts the lane. Confirm first. |
| `fleet attach <id>` | Live terminal, for the user rather than you |
| `fleet collect <id> --clean` | Also releases the lane's slot (or removes its worktree) on the worker; the branch stays |
| `fleet gc` | Lists what lanes left on workers (leaked compose stacks, old lanes and branches); `--yes` removes it. Ask first |
| `fleet probe --json` | Fresh capacity view if placement looks off |
