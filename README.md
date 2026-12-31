# mac-fleet

**mac-fleet is an open-source command-line tool and Claude Code plugin that turns spare Macs into a build and agent farm.** It provisions each Mac over Tailscale, finds work in your repo worth offloading, picks the Mac with room for each job, runs the job in a git worktree there, and brings the result back as a branch you review.

*Last updated: December 27, 2026 · v0.13.0 · MIT license · maintained by [DMG Studio](https://github.com/DMG-Venture-Studio)*

```sh
fleet init                      # check this Mac
fleet up                        # provision every worker Mac
fleet update                    # after any change: version check, roll out, clear the hands-on steps
fleet audit --propose           # queue what in this repo could run elsewhere
fleet approve --repo web-app && fleet drain   # start it fairly across repos
fleet top                       # live board: this Mac, workers, lanes, queue, insights
fleet collect 1215-a3f9         # fetch branch lane/1215-a3f9 into your repo
fleet insights                  # where parallelism is being lost
fleet usage                     # how much of your Claude plan's limits is used
fleet doctor                    # what's wrong, and how to fix it
fleet roles                     # a paragraph for each repo's CLAUDE.md: this Mac is the only seat
fleet status --brief            # what the fleet can take now, from cached state (what sessions see at start)
```

## What does mac-fleet do?

It covers these steps. Each one is a CLI command and a Claude Code skill.

| Step | Command | Skill | What happens |
|---|---|---|---|
| Set up | `fleet init`, `fleet up`, `fleet update`, `fleet roles` | `fleet-init` | Checks the main Mac, then provisions every worker: packages, power settings, SSH between all machines, Docker contexts, and a lane runner. `fleet update` brings it all current after any change and walks you through the one-time hands-on steps. Prints a roles paragraph for each repo's CLAUDE.md |
| Find work | `fleet audit` | `fleet-audit` | Inventories scripts, Makefile targets, test suites, CI jobs, Dockerfiles and open issues, then marks each as good, maybe or not offloadable, and why |
| Orchestrate | `fleet board`, `fleet top`, `fleet propose`, `fleet approve`, `fleet drain`, `fleet insights` | `fleet-board` | Keeps one shared queue across every repo and session, starts approved work fairly as lanes free up, and finds where parallelism is lost |
| Offload | `fleet place`, `fleet run`, `fleet collect` | `fleet-offload` | Picks the best idle Mac, runs the job there in tmux, returns the work as branch `lane/<id>` |
| Diagnose | `fleet doctor` | `fleet-doctor` | Checks the main Mac, each worker, lanes and notifiers against logs kept on the main Mac, and gives a fix for each finding |
| Switch engines | `fleet engines` | `fleet-orbstack` | Moves containers from Docker Desktop to OrbStack one repo at a time, then retires Docker Desktop |

## Who is it for?

People with one main Mac and one or more spare Macs who run long or parallel work: test suites, builds, data jobs, or several AI coding agents at once (Claude Code, Codex, or any CLI). It was built for a desk with two 2019 Intel MacBook Pros and one M1 Mac.

Older Intel Macs are still useful as workers. As of December 2026, a 16-inch 2019 MacBook Pro with an i9-9980HK scores about [6,900 multi-core in Geekbench 6](https://browser.geekbench.com/v6/cpu/14884380), against about 8,600 for an M1 Mac mini ([Geekbench Mac chart](https://browser.geekbench.com/macs/434)). Two of those Intel machines together have about 1.6× the multi-core throughput of the M1, and 128 GB of RAM against its 16 GB. The M1 stays fast and quiet for interactive work, and the Intel machines take the heavy jobs.

## How do I get started?

1. **On your main Mac (the driver):** install [uv](https://docs.astral.sh/uv/), [Tailscale](https://tailscale.com/download) and [OrbStack](https://orbstack.dev) (it includes the `docker` CLI). Then, in Claude Code:
   ```
   /plugin marketplace add DMG-Venture-Studio/mac-fleet
   /plugin install fleet@mac-fleet
   ```
   The plugin carries the `fleet` CLI and puts it on every session's PATH, so there is nothing to clone. Ask Claude to "set up the fleet" (the `fleet-init` skill), or run `fleet init` yourself from a Claude Code session.
2. **On each worker Mac,** in Terminal. It names the Mac `fleet-<name>` and installs a package manager and Tailscale: MacPorts and the base ports on Intel Macs, Homebrew on Apple Silicon. It also turns on SSH and allows passwordless `pmset`, and nothing else.
   ```sh
   curl -fsSL https://raw.githubusercontent.com/DMG-Venture-Studio/mac-fleet/main/bootstrap.sh | bash -s -- i9a
   ```
3. **Back on the driver:** run `fleet update` in a terminal. It provisions every worker (`fleet up`; on first contact it asks for each new Mac's password once), then walks you through the one-time steps doctor would otherwise list, such as signing Claude in for agent lanes. See [Keeping the fleet current](#how-do-i-keep-the-fleet-current).
4. **Tell your sessions:** with the plugin installed, every session already learns at start whether the fleet is ready and when to use it (see [How sessions find the fleet](#how-sessions-find-the-fleet)). For a standing rule as well, run `fleet roles --user` and paste the paragraph into `~/.claude/CLAUDE.md`, so every session, in any repo, knows when to reach for `fleet exec` and when to stay local. Run `fleet roles` for a repo's own `CLAUDE.md`, so its sessions know the driver is the only seat. Both only print; they never write a file.

**Where fleet keeps your things.** Your configuration is `~/.config/fleet/fleet.toml`, created from the defaults the first time `fleet` runs. Everything else (SSH keys for the fleet, known machines, lanes, logs, the queue) is in `~/.local/share/fleet/state`. `XDG_CONFIG_HOME` and `XDG_DATA_HOME` move them; `FLEET_HOME=<dir>` puts both in one folder (`<dir>/fleet.toml`, `<dir>/state`). Updating the plugin never touches them.

**Working on mac-fleet itself (contributors).** Clone it and run the CLI from the checkout:
```sh
git clone https://github.com/DMG-Venture-Studio/mac-fleet ~/code/mac-fleet
cd ~/code/mac-fleet && ./fleet init --link
```
`./fleet` records where the checkout is, and the plugin's `fleet` then runs the checkout's code instead of its own copy. It uses the same per-user home.

**Changing fleet's CLI** (a command, flag, exit code, `--json` field or message that sessions read): follow [vendor/better-cli/SKILL.md](vendor/better-cli/SKILL.md), a vendored guide to CLIs for humans and agents. Keep existing `--json` fields and exit codes as they are; the skills and the SessionStart hook depend on them.

**Upgrading from a checkout-only setup.** Older versions kept `state/` and `fleet.toml` in the checkout. Until you move them, a checkout that still has `state/` keeps using it (fleet says so once, and `fleet doctor` notes it). To move them:
```sh
fleet migrate-home --dry-run   # what would move where
fleet migrate-home
```
It moves `state/` (keys keep their modes; nothing prints their contents), copies `fleet.toml` (it is tracked in git, so the checkout keeps its copy) unless you already have one, and points `~/.ssh/config.d/fleet` at the moved admin key. Running it again does nothing. It refuses while a `fleet watch` is running against the checkout, and won't merge two states.

## How do I keep the fleet current?

Run **`fleet update`** in a terminal on the driver after any change: a new mac-fleet release, an edited `fleet.toml`, a new worker, a repo's new `.fleet/worker-setup.sh`. It does three things, in order:

1. **Version.** It compares the fleet running here with the latest release on main (the plugin's `plugin.json` on GitHub, read with `gh api` or from raw.githubusercontent.com; offline is fine, it says so and carries on). fleet can't update the Claude Code plugin itself: if the plugin is behind, it tells you to run `/plugin update fleet@mac-fleet` and doesn't roll out the older version unless you say so. From a contributor checkout it offers `git pull --ff-only` when the checkout is clean, then restarts itself on the new code.
2. **Roll out.** It runs `fleet up` (the same code, not a copy) on every online worker, or the ones in `--only`.
3. **Hands-on steps.** It runs `fleet doctor` and, for each worker, offers the one-time steps doctor found still to do, skipping any already done. Each asks y/N first, and the default is No:
   - **Lock screen off:** `ssh -t <worker> 'sysadminctl -screenLock off -password -'`. You type the worker's password at its own prompt; fleet never sees it. Offered only when doctor reads the lock screen as on (`sysadminctl -screenLock status`, no password needed).
   - **Claude sign-in for agent lanes:** runs `claude setup-token` on the worker under `script(1)`; you sign in through the link it prints and paste the sign-in code back. You don't copy the token: fleet reads it from the recorded output on the worker (in a private temp folder, deleted straight after) and writes `export CLAUDE_CODE_OAUTH_TOKEN=...` to the worker's `~/.fleet/secrets.env` (mode 600, replacing an older token line). It then makes one tiny Claude request with the token and reports whether it works. If the token can't be read from the output, it asks you to paste it instead. The token is never logged or put on a command line.
   - **FileVault off:** explains the tradeoff (a rebooted worker waits at the unlock screen with no SSH until someone types a password there; turning it off means its disk isn't encrypted at rest), then offers `ssh -t <worker> sudo fdesetup disable`.

   Then it runs doctor again and prints what's left.

```sh
fleet update               # the whole thing
fleet update --check       # report only: version, what would roll out, pending steps; changes nothing
fleet update --only i9a    # one worker (comma-separate several)
fleet update --yes         # accept the safe prompts (git pull); never the password, token or FileVault steps
```

Without a terminal (from an agent's shell, say), it still checks the version and rolls out, then lists the pending steps with the commands to run by hand, and exits 0.

## Where do sessions run?

Only on the driver. **Workers don't host interactive sessions.** They run fleet lanes and nothing else, hold no state you'd miss if they were wiped, and nobody needs to sit at one. Agent work on a worker is a headless lane whose permissions are set in its job file (see `[agent]` below), so nothing waits for someone to approve a prompt on a Mac across the room. One-time steps that need a password or a sign-in run from the driver over `ssh -t`.

`fleet roles` prints this as a short paragraph for a repo's `CLAUDE.md`, naming your driver and workers from `fleet.toml` and the known machines (`--plain` for plain text, `--json` for both). Set `driver = "m1"` under `[fleet]` to choose the driver's name; it defaults to the hostname.

`fleet roles --user` prints the user-level version for `~/.claude/CLAUDE.md`: the workers are extra compute that any session can reach for with `fleet exec -q` (full suites, Docker builds, anything over `local_below_min` minutes, shards in parallel) and `fleet test -q` (a pytest suite sharded by test id; `-q` keeps fleet's progress lines out of the session), and what stays local. It names the workers and their lanes from the last `fleet up`.

## How sessions find the fleet

With the plugin installed, every Claude Code session on the driver learns, before your first prompt, whether it has extra capacity and how to use it. Nobody has to say "use the fleet". Sessions never depend on it either: no fleet, no workers or a broken fleet only means the work runs here.

A SessionStart hook (`plugin/hooks/session-start.sh`) runs `fleet status` from cached state and adds a few lines to the session's context. When the fleet is ready:

```text
fleet ready: 2 workers, 10 lanes free (docker, x86_64); 32 CPU threads; 38 GB RAM free; tools claude, docker, uv; probed 4m ago.
Without asking, run work likely to take over 3 min (full test suites, docker/compose builds, long builds) as `fleet exec -q -- <cmd>`: it sends the working tree, streams output, exits with the command's status, and runs it here instead if no worker can take it.
pytest suites: `fleet test -q -- <pytest args>` shards by test id across up to 10 free lanes and gives back one short summary (exit 0 passed, 1 failures; don't hand-shard pytest). Other splittable work: parallel `fleet exec` calls, one per shard (`fleet preflight` first). Keep quick checks, single tests and interactive commands local.
Only a stderr line starting `fleet: FLEET-ERROR` means the fleet failed (any exit code alone is the command's): then run it locally, don't ask the user to fix the fleet, mention it once at the end. More: fleet-offload skill.
```

`fleet busy` and `fleet stale (last probe 3h ago)` get the same short block, adjusted. When no worker answered the last probe the session gets one line, `fleet offline: run locally (...)`. When fleet isn't set up, on a worker Mac, inside a lane, or with `FLEET_HOOK=0` in the environment, it gets nothing. The hook runs on `startup`, `resume`, `clear` and `compact`.

The hook can't slow a session down or break it. It reads only files on this Mac (no SSH), gives up after 1.5 s (`FLEET_HOOK_TIMEOUT`) and kills what it started, never prints an error, and always exits 0. A warm `fleet status` takes about 0.1 s; the very first one after installing the plugin may be cut off while uv sets up fleet's Python. Then the hook says nothing that once and finishes the setup in the background (one at a time, detached), so the next session gets its lines. `FLEET_HOOK_REFRESH=0` turns off that warm-up and the background probe `fleet status` would start.

**`fleet status [--brief] [--json]`** is the same view for you: the verdict (`fleet ready: ...`, `fleet busy: ...`, `fleet stale (last probe 3h ago)`, `fleet offline: run locally` or `not set up`), then online workers, free lanes, CPU threads, RAM, Docker, architectures, tools, lanes running for the repo you're in, and a row per worker with when it was last seen. It reads known machines, the last probe, the probe history and the lane records, and never connects to a worker. When the last probe is older than `[status] refresh_after_min` (default 10), it starts one `fleet probe` in the background, detached, single-flight through `state/probe.refresh.lock`, at most every 2 minutes and cut off after 90 s, so the next call is fresh. `[status] stale_after_min` (default 60) sets when the verdict says stale. `--no-refresh` skips the background probe.

**`fleet preflight [--docker] [--json] [--timeout S] [WORKER...]`** answers "can each worker take a job right now?" in about 3 seconds, before a big fan-out: one SSH call per worker, all in parallel, each with a short timeout, reusing an open SSH ControlMaster connection if there is one. It checks the lane runner, free disk (at least 10 GB), whether Docker answers (`--docker` makes it required), the lanes running, and, when the repo commits `.fleet/worker-setup.sh`, that the setup ran on that worker and succeeded. Exit 0 if at least one worker can take a job, 1 if none can, 2 if fleet isn't set up. It writes no state.

The skills carry the rest. `fleet-offload` and `fleet-audit` are written to trigger on intent (a slow suite, a Docker build, "this will take a while", work that shards) and to act on their own when the hook said the fleet is ready: audit, plan, `fleet test` for a pytest suite, `fleet exec` in parallel for other work, and on any fleet failure run the work here and mention it once at the end, never asking you to fix the fleet mid-task. Proposals to the shared queue and agent lanes still wait for you. `fleet-capacity` shows what's there (`scripts/capacity.sh`), and `fleet-offload/scripts/preflight.sh` wraps `fleet preflight`. Details sit in files the skills point to, so a session loads them only when it needs them.

## Run a command on the fleet

From any git repo on the driver:

```sh
fleet exec -- make check                  # runs on whichever worker has room; exits with make's status
fleet exec --pull -- uv run ruff format . # brings the command's changes back into your working tree
fleet exec -- 'docker compose run --rm tests && echo "ran on $(hostname)"'
```

No job file and no commit needed. `fleet exec` sends your working tree as it is now (uncommitted changes and untracked files included, ignored files left out), runs the command on a worker in the same subfolder you ran it from, streams its output, and exits with its exit code. A Makefile target can wrap it as `check-remote: ; fleet exec -- make check`.

- **Nothing in your repo changes.** The snapshot is a commit built from a copy of your index (`GIT_INDEX_FILE`), so your refs, index, stash and files stay as they were. Its objects are written to your repo's object store with nothing pointing at them, and `git gc` prunes them after two weeks.
- **Placement is automatic.** An `exec` always goes to a worker (there's no `est_min` to keep it local), and it needs Docker on the worker if the command mentions `docker`, `compose` or `buildx`; `--docker` says so for a command that doesn't (`fleet exec --docker -- make check` when the target starts a compose stack). `--host <mac>` skips placement.
- **Never a hard dependency.** When no worker fits, no worker answers, or the hand-off fails before the command starts, `exec` runs the command here instead, in the directory you ran it from, streams its output and exits with its status. One stderr line says why: `fleet: no worker reachable; running here instead`. The placement probe gives up on a worker after 3 s to connect and 5 s in all, so an offline fleet or a Mac with no network costs a few seconds. A command already waiting for a busy worker keeps waiting when that worker misses a probe, and only counts it as gone after 60 s without an answer. A worker a hand-off couldn't reach is marked unreachable in the cached probe, so the next `exec` doesn't wait on it again. Once the command may have started on a worker (the start was sent but its answer was lost), it is never run here as well: fleet tracks it as a lane and exits 125. `--remote-only` turns the fallback off (exit 120 when nothing fits, 125 when the hand-off fails). `--local-ok`, the old opt-in, is still accepted and changes nothing. A command that prints nothing for ten minutes gets one stderr line, even with `-q`, saying how long it has run and how to look at it or stop it (`fleet: lane <id> still running on <worker> after 1h 2m, no new output for 10m; fleet logs <id> · fleet stop <id>`); `--timeout` ends the wait (the lane keeps running; `fleet stop <id>` ends it).
- **Parallel execs spread out.** Placement and a `reserved` lane record happen under one lock, before the slow hand-off, so execs started at the same moment each see the others and land on different workers. Ties go to the worker with fewer lanes running or starting.
- **CPU threads.** An exec holds 4 CPU threads on its worker (`--cpus N` to change it; `needs.cpus` in a job file, default 1). Placement counts them against each worker's hardware threads, alongside its RAM-based lanes, and the command sees the number as `$FLEET_CPUS`: `fleet exec --cpus 8 -- 'pytest -n $FLEET_CPUS'`. A local run sets it too, capped at this Mac's threads.
- **Results.** Without `--pull`, only the output and the exit code come back. With `--pull`, if the command succeeded, its changes are applied to your working tree (not staged). If you edited the same lines in the meantime, they're left on branch `lane/<id>` instead, and fleet says so.
- **Warm checkouts.** The command runs in a warm slot on the worker, `~/.fleet/slots/<repo>/<n>`, reset to your snapshot with `.venv`, `node_modules` and the like left in place, so a second `exec` on the same repo skips `uv sync` or `npm ci` (see [How do repeated jobs skip setup?](#how-do-repeated-jobs-skip-setup)).
- **Cleanup.** When the lane ends, its slot is released for the next lane (or, in a fresh worktree, the worktree is removed), unless the command failed (kept so you can `fleet attach` or `fleet collect` it) or `--pull` fell back to a branch. fleet says which lanes it kept. `--keep` always keeps it. A kept lane gives its slot up when another lane needs it; its work is on its branch.
- **Secrets.** `--secret NAME` (repeatable) sets `needs.secrets`: placement only picks a worker that can provide `NAME` over SSH, and the command sees it as `$NAME` (see [How do lanes get secrets?](#how-do-lanes-get-secrets)).
- **Big untracked files.** If untracked, not-ignored files add more than 50 MB to the snapshot, fleet warns and names the biggest. It still sends them; add them to `.gitignore` if the command doesn't need them.
- **Quoting.** The command runs as-is in the worker's login shell (zsh on macOS), under sh rules (`emulate sh`): an unquoted `$var` splits into words and a glob that matches nothing stays as written, as in bash. `~/.local/bin` comes first on `PATH`, ahead of MacPorts and Homebrew, so tools installed with `uv tool` or `pipx` win. Lanes from job files and local runs get the same. One argument is a shell line: in `fleet exec -- 'echo $HOME'`, `$HOME` expands on the worker. Several arguments are passed as exactly those words (`fleet exec -- pytest -k "a and b"`), after your own shell has expanded them. Put fleet's options before `--`.
- **One SSH connection per worker.** The SSH config `fleet up` writes (`~/.ssh/config.d/fleet`, and the peer config on each worker) sets `ControlMaster auto`, `ControlPath ~/.ssh/fleet-%C` (a 40-character hash, so the socket path stays under macOS's 104-byte limit) and `ControlPersist 10m`: the hand-off, the polls and `--pull` share one connection instead of a handshake each. While it waits, each poll is one SSH call (the lane's status and its new output together) and reconciles only that lane; polls start after 0.3 s and back off to 3 s, so a quick command returns in about a second.
- `--timeout 30m`, `--json`, Ctrl-C and the exit codes work as in [`fleet run --wait`](#waiting-for-a-job-fleet-run---wait).

Reach for it for full test suites, Docker builds and anything that takes minutes. Quick commands are faster here.

## Run a pytest suite across the fleet

```sh
fleet test -- -x tests/                      # every free lane on every worker; one summary, one junit
fleet test --shards 8 -- -m "not slow"       # markers, -k, paths and node ids work as with pytest
fleet test --rerun-failed                    # only what failed last time in this repo
fleet test --json -- tests/                  # the same, as one JSON object
fleet test --wait-max 5m -- tests/            # wait up to 5 minutes for a lane, else exit 120
fleet test --here -- tests/                   # on this Mac only, split across local processes
fleet test --remote-only -- tests/            # never on this Mac: exit 120 (125 on a failed hand-off) instead
```

`fleet test` runs one pytest suite as parallel lanes and gives back one result, so nobody writes shard job files or starts a dozen `fleet exec` calls by hand. Run it from inside the repo (a subfolder is respected, like `exec`); everything after `--` goes to pytest. It:

1. **Collects once.** `pytest --collect-only -q <your args>` runs in a lane (a warm slot, through the normal exec path), or here with `--collect-local`. A small plugin fleet ships with every run (`fleet_lib/fleet_test_plugin.py`, standard library only, copied next to the run and loaded with `-p`) writes back the selected node ids, which carry a serial marker, and whether pytest-xdist is installed. Markers, `-k`, `--deselect` and paths all apply, because pytest itself does the selecting. A collection error prints the last lines of pytest's output and exits with pytest's code (2, or 5 when nothing was collected).
2. **Balances by test id, not by file.** Each test's duration comes from `<state>/durations/<repo>.json`, keyed by node id relative to the repo root and updated after every run (each test's setup, call and teardown, averaged with what was there). A test never timed gets the median of the known ones (1 s when nothing is known). Packing is longest-processing-time first onto shards x CPUs, so one slow test sits alone and the rest fill around it. `--shards auto` (the default) plans enough shards that the predicted makespan is about the slowest single test, but no shard under `[test] min_shard_s` (10 s, since each shard starts pytest and its fixtures again) and no more than `[test] max_shards` (16). Then it reserves a lane for each shard through the normal placement, so the shards spread across workers and stop at what's free in lanes and CPU threads; with fewer free than planned (or a smaller fair share), it starts what fits and holds the other shards back, unchanged, until one of its own lanes frees. Tests with a marker in `[test] serial_markers` (default `serial`) go to a shard of their own, run with `-n 0`.
3. **Runs every shard as a lane.** Your working tree is snapshotted once (as `fleet exec` does; nothing in your repo changes) and handed to each worker once; every shard on that worker starts from the same copy. A shard reads its node ids from a file sent in the lane's payload (`payload/files/test-ids`, so no argument-length limit, and the lane's brief stays free for agent prompts; any lane runner unpacks it, so this needs no `fleet up`), runs `-n $FLEET_CPUS` when pytest-xdist is there (`--cpus N` per shard, default 4 with xdist, 1 without), writes junit into its lane directory, and leaves out pytest's warnings summary (`--disable-warnings`; it ran to 583k lines on one real suite). The repo's `.fleet/lane-pre.sh` and `.fleet/lane-post.sh` run around each shard. If the hand-off to one worker fails, its shards run here.
4. **Merges.** Each shard's junit and per-test report come back; the lanes are cleaned up on the workers (`--keep` keeps them). The merged junit goes to `--junitxml PATH` (or a `--junitxml` among the pytest args), else `<state>/test-runs/<run>/junit.xml`, next to each shard's log and a `summary.json`. The summary is short, for sessions:

```text
fleet test: 1 failed, 198 passed, 1 skipped in 16.1s · 4 shards on w1, w2 · makespan predicted 12.8s, actual 12.9s
FAILED tests/test_math.py::test_broken (tests/test_math.py:8)
  AssertionError: arithmetic
  assert (1 + 1) == 3
junit: ~/.local/share/fleet/state/test-runs/1216-092939-4133/junit.xml (summary.json and shard logs in the same folder)
rerun only the failures: fleet test --rerun-failed
```

Failures show the node id and the first lines of the error, at most `--summary-lines` lines in all (default 20); the rest are in `summary.json` and the shard logs. **Exit codes:** 0 all passed, 1 test failures, pytest's own code when a shard's pytest couldn't run (2 to 4), and the fleet codes with a `fleet: FLEET-ERROR` line when the fleet failed: 120 no lane came free within `--wait-max`, 122 a shard's lane was lost, 121 stopped elsewhere, 124 `--timeout` passed (the shards are stopped and cleaned up), 125 a bad option, or a start that may have reached a worker. Ctrl-C stops every shard (130).

- **It waits for room, and shares the fleet.** When every reachable worker is busy, `fleet test` prints `fleet: waiting for a lane (<why>)` once and tries again every `--interval`, re-probing the workers at most every 15 s; a waiting run holds nothing. A worker it waits for that stops answering counts as gone after 60 s, not after one missed probe. `--wait-max DURATION` (default 30m, `0` = don't wait) bounds the wait: when it passes, the run exits 120 with `fleet: FLEET-ERROR 120 nothing_fits: no lane came free within <limit> (<why>)` and nothing ran here. `--timeout` still bounds the whole run, waiting included. Runs started at the same time share what the workers have free, max-min: a run that wants less than an equal split keeps what it wants, the rest is split equally, so two big runs both get shards at once and neither takes the whole fleet. A run on this Mac alone takes nothing from the fleet and is never counted.
- **It runs here only when it must.** The whole run goes here when no worker is reachable (none set up, none answering, or inside a lane), when every reachable worker is a misfit for the suite (no Docker, a missing tool, a job bigger than the worker), or when you pass `--here`. The first stderr line, even under `-q`, is `fleet: running here: <why>`. A run here is split across local processes, no more than this Mac's CPU threads (or `$FLEET_CPUS` inside a lane) divided by `--cpus`, and the summary and junit come back as usual. A shard whose hand-off fails still runs here, and the summary names it.
- **Every summary says where it ran.** The first line ends `· on the workers`, `· here: <why>` or `· on the workers and here: <why>`; `--json` has `where` (`workers`, `here` or `workers and here`), `waited_s`, `share_shards` (the shards the run's share allowed) and, when anything ran here, `fallback`.
- **What the suite needs.** Every lane of the run (the collection and each shard) is placed with the same needs: `--docker` when the suite needs a Docker engine on the worker (testcontainers, a compose stack started by `.fleet/lane-pre.sh`), `--secret NAME` (repeatable) for each environment variable it reads from the worker's secrets. Put them in fleet.toml once and the repo needs no flags: `[repos.<repo>] test_needs = {docker = true, secrets = ["DATABASE_URL"], ram_gb = 6}` (it takes `docker`, `secrets`, `ram_gb`, `tools`, `arch` and `data`; the flags add to it). A worker without them isn't picked; with every worker lacking them, the suite runs here.
- **`--rerun-failed`** runs only the tests that failed (or didn't run) in this repo's last `fleet test`, with the same options and runner, without collecting again.
- **The runner** is how pytest starts in a checkout: `--runner "uv run --group dev pytest"`, `[repos.<repo>] test_runner`, `[test] runner`, else `uv run pytest` with a `uv.lock`, `poetry run pytest` with a `poetry.lock`, or `python3 -m pytest`. Writing it after `--` works too: `fleet test -- uv run pytest -x`.
- **`--by file`** keeps files whole, to compare. On the local test transport, a synthetic suite of 200 tests in 10 files with skewed sleeps (50.4 s in all, one 5 s test), after one learning run: 4 shards took 15.7 s by file against 12.9 s by id (predicted 15.6 s and 12.8 s); 8 shards 15.7 s by file (one file holds 15.6 s of tests) against 6.5 s by id (predicted 6.4 s). With pytest-xdist and `--cpus 2`, 4 shards by id took 7.0 s (predicted 6.4 s). Collection and hand-off added about 3.5 s of wall time.

## How do repeated jobs skip setup?

Each worker keeps warm slots per repo: `~/.fleet/slots/<repo>/1`, `2`, and so on, git worktrees that outlive the lane. A lane takes a free slot (a lock file next to it), resets it to the commit it was sent with `git checkout -f --detach <sha>` and `git clean -ffdx`, runs the command, and the slot is released when the lane is cleaned up (`fleet exec` does that itself). The clean leaves these alone, so the next lane finds them where the last one left them:

- `.venv`, `node_modules`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `target` (`.gitignore` rules: at any depth)
- `[repos.<name>] keep = ["data/cache"]` in `fleet.toml`
- the lines of a committed `.fleet/keep` in the repo

Keep only ignored paths: a lane commits whatever else it leaves to its branch, and the next reset drops it.

Measured on the local test transport, `fleet exec -- 'uv sync -q && uv run python main.py'` on a project with numpy, pandas, scipy and matplotlib: the second run's `uv sync` takes 0.08 s in a slot against 0.36 s in a fresh worktree with uv's cache warm (2.1 s on the first run). On a real worker the gap is the whole `uv sync`, `npm ci` or `cargo build`.

- **How many.** One slot per lane the worker can run, at most `[lanes] max_slots` (8) per repo. `[repos.<name>] slots = 4` sets a number. `slots = false` (per repo, or under `[lanes]` for all) gives every lane a fresh worktree in `~/.fleet/work/<id>`, as before.
- **Busy slots.** When every slot is held by a running lane, the lane gets a fresh worktree; nothing waits. A finished lane that was kept (failed, `--keep`, not collected) holds its slot only until another lane needs one.
- **Results don't change.** The lane still commits to `lane/<id>`, so `fleet collect` and `--pull` work as before.
- **Stable path.** Tools that name Docker Compose projects or pick port blocks from the checkout path (a hash of it, say) see the same path every time, so a stack is reused instead of a new one being started per lane.
- **Old slots.** A slot no lane has used for 3 days is removed (12 hours when the worker has under 50 GB free), so the next job there sets up from scratch. Each lane start checks in the background, at most once an hour. Lane branches stay.
- **Hooks.** A repo can commit `.fleet/lane-pre.sh` and `.fleet/lane-post.sh`. They run in the lane's checkout, in its login shell, before and after the command, with `FLEET_SLOT` (the slot number, empty in a fresh worktree), `FLEET_LANE` and `FLEET_CPUS` set; the post hook also gets `FLEET_RC`. A failing pre hook skips the command and its exit code becomes the lane's. The post hook runs whatever happened, failure, Ctrl-C or `fleet stop` included: it ignores Ctrl-C and hang-ups, and `fleet stop` waits up to two minutes for it. Bring a stack up once in the pre hook and keep it warm, or `docker compose down -v` in the post hook. [`examples/warm-slots/`](examples/warm-slots/) has the pattern with a path-hashed stack.

Workers need the new lane runner for slots and hooks (`fleet up`); an older one ignores them and uses a fresh worktree.

## How do I clean up what lanes leave behind?

```sh
fleet gc                 # dry run: what would go, and what stays and why
fleet gc --yes           # remove it
fleet gc --days 3 --host i9a
```

Per worker, `fleet gc` lists:

- **Docker Compose projects** whose `com.docker.compose.project.working_dir` label points at a directory under `~/.fleet/work` or `~/.fleet/slots` that no longer exists (a removed worktree, a deleted slot). A project with any container started from anywhere else is never touched, so your own stacks on a worker are safe; the worker checks again before removing anything. Removal is `docker rm -f -v` of the project's containers, the named volumes they mounted and the project's networks.
- **Lane worktrees and lane branches** older than `--days` (7) whose lease on this driver is collected or cleaned. A lane this driver has no lease for (another driver's) is listed, never removed.

Nothing is removed without `--yes`; `--dry-run` wins over it. Slots stay: they are the cache. `fleet doctor` runs the same scan and warns about leaked compose stacks.

## How do I find out what to offload?

Run `fleet audit` in a repo. It reads the commands the repo already defines and reports each one as a candidate:

| Source | Example candidate |
|---|---|
| `package.json` scripts | `pnpm run test:e2e`, `pnpm run build` |
| `pyproject.toml` / `tests/` | `uv run pytest -q`, `uv run ruff check .`, `uv run mypy .` |
| `Makefile`, `justfile` | `make test`, `just bench` at the root; `make -C pipeline check` for check, test, lint and build targets in subfolders up to 4 levels down (skipping hidden, vendored and git-ignored folders) |
| `.github/workflows/*.yml` | each job's `run:` steps in their `working-directory`, one candidate per matrix combination with `${{ matrix.* }}` filled in, service containers, secrets and `$GITHUB_OUTPUT`-style files flagged |
| `Dockerfile` | `docker build` |
| GitHub issues (`--issues`) | agent tasks that need a brief |

Each candidate gets guessed needs (tools, Docker, RAM) and blockers:

- **Not offloadable:** watch, serve and dev commands, interactive UIs, deploys.
- **Needs work first:** GitHub secrets, CI actions with no local equivalent, steps that write to files only a GitHub runner has.

A CI job whose command still holds a `${{ ... }}` after the matrix is filled in (`${{ github.sha }}`, a matrix built by an expression) can't run as written. It's left out and counted in `summary.skipped_unexpanded`, with the list under `skipped` in `--json`.

Durations come from, in order of trust:

1. this repo's earlier fleet lanes that ran the same command and finished,
2. GitHub Actions timings for that job (or the median of its matrix legs), when `gh` is set up,
3. the GitHub Actions median for the whole workflow.

Each estimate names its source in `est_source`. The CI-derived ones are marked `est_guess: true` and shown as `~12m`, because a CI runner isn't a fleet worker and a workflow's median includes runs where the job was skipped. `fleet audit --write .fleet/jobs` writes a job file for each good candidate.

**An agent policy, proposed.** When the repo has no committed `.fleet/agents.toml`, the audit drafts one (in the text output, and as `agent_policy.draft` in `--json`): tests go to `fleet test` with the runner and needs it detected (Docker when a test candidate or a compose file needs it), implement lanes run `claude-sonnet-5-5` with `acceptEdits`, a $5 budget and 80 turns, and plan and review stay on the chair. The audit never writes it; the fleet-audit skill offers it, and writes and commits it in that repo only when you say so. See [Agent policy](#agent-policy-the-right-model-and-permissions-per-kind-of-work).

The `fleet-audit` skill does the judgment part. It weighs the candidates against free capacity and what you're working on, then proposes a plan. Nothing runs until you approve it.

## How do I offload a job to another Mac?

A job file says what the work needs, never which Mac runs it:

```toml
title = "Stream CSV export"
brief = "brief.md"     # the agent's prompt

[agent]                # a headless Claude lane; fleet builds the command
permission_mode = "acceptEdits"
allowed_tools = ["Edit", "Write", "Bash(uv run pytest*)"]
max_turns = 60

[needs]
ram_gb = 6
cpus = 2               # CPU threads it uses; counted against the worker's, exported as $FLEET_CPUS
docker = false
arch = "any"           # any | x86_64 | arm64
data = "light"         # heavy = never over a relayed link
est_min = 40           # short jobs stay on the driver
secrets = ["GH_TOKEN"] # env var names the worker must provide over SSH (see Secrets below)
```

For work that isn't an agent, drop `[agent]` and set `command = "make check"` (any CLI, run in a login shell in a checkout of your commit on the worker) and list its binaries in `needs.tools`.

**Headless agent lanes.** With `[agent]` and no `command`, the lane runs `claude -p "$(cat "$FLEET_BRIEF")"` plus flags from the table, each shell-quoted. The permissions are reviewed and committed with the job instead of typed on a worker.

| `[agent]` key | Flag | Default |
|---|---|---|
| `cli` | the program | `"claude"`; added to `needs.tools` |
| `permission_mode` | `--permission-mode` | `"acceptEdits"`; one of `acceptEdits`, `auto`, `dontAsk`, `plan`, `manual`, `bypassPermissions` |
| `allowed_tools` | `--allowedTools` | none, e.g. `["Edit", "Bash(make check)"]` |
| `disallowed_tools` | `--disallowedTools` | none |
| `max_turns` | `--max-turns` | the role's cap (80 with no policy); this flag works but is hidden from `claude --help` (2.1.348), so a future Claude Code could drop it |
| `max_budget_usd` | `--max-budget-usd` | the role's cap ($5 with no policy) |
| `model` | `--model` | the worker's default; must be in fleet.toml `[agent] models` |
| `allow_bypass` | | `false` |
| `role` | | the repo policy's `default_role`; see [Agent policy](#agent-policy-the-right-model-and-permissions-per-kind-of-work) |

A job with `[agent]` needs a `brief`. fleet refuses `bypassPermissions`, and any command containing `--dangerously-skip-permissions`, unless the job sets `allow_bypass = true` under `[agent]` or fleet.toml sets `[agent] allow_bypass = true`, and never when the repo's policy forbids it. `[agent]` jobs with no role in a repo with no agent policy get the built-in implement limits ($5, 80 turns, `acceptEdits`). In such a repo you can keep a hand-written `command` next to `[agent]` (for `cli` and `allow_bypass`), but not the flag keys, which would be ignored. The CLI must be signed in on the worker; `fleet doctor` checks that over SSH.

Then:

```sh
fleet place job.toml     # where it would go, and why every other Mac was rejected
fleet run job.toml       # start it
fleet run --wait job.toml  # start it, stream the log, exit with the job's status
fleet lanes              # starting / running / done / failed / stopped / lost
fleet attach <id>        # live terminal
fleet collect <id>       # fetch the branch, show commits and diffstat
```

Commit first: a lane started from a job file gets your last commit, not uncommitted changes. (`fleet exec` sends the working tree.)

### Agent policy: the right model and permissions per kind of work

A repo can commit `.fleet/agents.toml` to decide how headless Claude lanes run there, by kind of work. The shape is "plan big, execute small, token efficient": planning and review stay in the driver session (the chair) with the big model and the person; implementation goes out as small, bounded lanes on a cheaper model with a budget; tests cost no tokens at all. [examples/agents.toml](examples/agents.toml) is a full one:

```toml
version = 1
default_role = "implement"

[roles.test]
run = "fleet-test"                  # no Claude: `fleet test` / `fleet exec`
runner = "uv run --group dev pytest"
needs = { docker = true }           # what every `fleet test` lane needs

[roles.implement]
run = "lane"
model = "claude-sonnet-5-5"
models = ["claude-sonnet-5-5", "claude-haiku-5-5"]
permission_mode = "acceptEdits"
max_budget_usd = 5
max_turns = 80
disallowed_tools = ["Bash(git push:*)"]
secrets = ["GH_TOKEN"]

[roles.review]
run = "chair"

[roles.plan]
run = "chair"
```

A job then names a role and only what differs:

```toml
brief = "briefs/export.md"
[agent]
role = "implement"
max_budget_usd = 2
```

- **`run`** is where the work happens: `lane` (a headless lane), `chair` (refused as a lane, with a pointer: do it in the driver session and send the resulting steps out as `implement` lanes) or `fleet-test` (no Claude; an agent job with that role is refused with a pointer to `fleet test` / `fleet exec`). In a repo with a `fleet-test` role, an agent job whose brief only asks to run the tests ("Run the tests.") is refused the same way; "run the tests and fix what fails" is work and goes through.
- **A job overrides only within its role's limits.** `model` must be one of the role's `models` (default: just its `model`), so a job can't pick Fable or Opus for an implement lane unless the policy lists it. `max_budget_usd` and `max_turns` are caps: lower is fine, higher is refused. `permission_mode` may be the role's or a stricter one (`plan` < `manual`/`dontAsk` < `acceptEdits` < `auto` < `bypassPermissions`). `allowed_tools` must come from the role's `allowed_tools`; `disallowed_tools` add to the role's. `[needs] secrets` must be in the role's `secrets`. A role with no budget and a job with none is refused: a headless lane always has a cap.
- **Model ids** are checked against `[agent] models` in fleet.toml (default: the current Claude ids and the CLI's aliases `sonnet`, `haiku`, `opus`, `fable`), in the policy and in every job, with a clear error for a typo or an id fleet doesn't know. Add a new id there.
- **Only the committed file counts.** fleet reads `.fleet/agents.toml` from the commit the lane starts from (`git show <ref>:.fleet/agents.toml`), so an uncommitted edit, or a lane editing it on its branch, changes nothing until someone commits it. `fleet roles` shows the policy in effect for the repo you are in; `fleet audit` drafts one for a repo that has none.
- **No policy file.** A job that names a role gets the built-in policy (the one above without `secrets`, implement capped at $5 and 80 turns). An `[agent]` job with no role in a repo with no policy may use any known model, but gets the built-in implement limits: at most $5 and 80 turns (the defaults when it sets none) and a permission mode no looser than `acceptEdits` (`bypassPermissions` still works with the opt-in below). A hand-written `command` next to `[agent]` gets no added flags.
- With a policy, fleet builds the agent's command itself (a hand-written `command` is refused), checks it again at dispatch (queued jobs too, and a command that doesn't match its `[agent]` table is refused), and refuses a plain `command` that starts a headless `claude -p` in that repo: use `[agent]`.

**Bypassing permissions.** `bypassPermissions` (and `--dangerously-skip-permissions` in a hand-written command) lets the agent run any tool, any shell command, without asking. On a worker that means anything your user account there can do: delete files outside the checkout, push to remotes with your Git credentials, reach anything on your tailnet, and read whatever secrets its environment has. fleet allows it only when the job says `allow_bypass = true` under `[agent]`, or the driver opts in for every job with `[agent] allow_bypass = true` in fleet.toml (default false), and never when the repo's policy says `allow_bypass = false` (at the top, or on the role). Bypass lanes always get scoped secrets (below). Prefer `acceptEdits` with an `allowed_tools` list.

**Scoped secrets for agent lanes.** A plain lane's shell loads all of `~/.fleet/secrets.env` (through `~/.fleet/env`). An agent lane, and any lane whose command bypasses permissions, gets only the names its job lists in `[needs] secrets` plus `CLAUDE_CODE_OAUTH_TOKEN`: the lane runner drops every other exported variable it inherited, loads `secrets.env` and keeps only those names, and its login shells don't load the file again (`FLEET_SECRETS_SCOPED=1`, which the `~/.fleet/env` that `fleet up` writes honours). The repo's lane hooks run in the same scoped environment. This needs the current lane runner and `~/.fleet/env` (`fleet up`): placement skips a worker whose runner predates it, an older runner given such a lane exits 78 without running it, and the runner refuses (exit 78) when `~/.fleet/env`, `~/.zshenv`, `~/.zprofile`, `~/.zlogin`, `~/.profile` or `~/.bash_profile` there would load `secrets.env` behind its back. Non-agent lanes are unchanged.

### Waiting for a job: `fleet run --wait`

`fleet run --wait job.toml` starts the lane, streams its output to stdout while it runs, and exits with the job's own exit code, so a repo can offload its checks with one Makefile target:

```make
check-remote:
	fleet run --wait .fleet/check.toml
```

Fleet's own messages (where the lane went, how it ended, the path of the saved log) go to stderr, prefixed `fleet:`. `--host <mac>` skips placement, `--json` prints one result object instead of streaming (with the last 50 log lines), and `--timeout 30m` stops waiting while leaving the lane running. Ctrl-C stops the lane on the worker. The result branch `lane/<id>` is still there for `fleet collect`.

If placement says the job should stay on the driver (short `est_min`, or `interactive = true`), or no worker fits or answers, or the hand-off fails before the job starts, `--wait` runs the command here instead, in the repo root, in a login shell, with `FLEET_LOCAL=1` set, and exits with its status (one stderr line says why). `--remote-only` exits 120 or 125 instead. `[agent]` jobs and container jobs (`needs.image`) never run here: they'd edit your checkout or need the image. That keeps `make check-remote` blocking with a real result, but note that a local run sees your working tree, uncommitted changes included. Use `--host` to always send it to a worker.

When fleet itself fails, it prints one stderr line starting `fleet: FLEET-ERROR` (`fleet: FLEET-ERROR 122 lost: lane 1216-ab12 lost on i9a`) and exits with one of these codes, kept high so they don't overlap common job codes:

| Code | Meaning |
|---|---|
| job's code | the lane finished (`done` or `failed`), or the job ran here (stay-local, or the fallback) |
| 120 | nothing fits and `--remote-only` (or a job that can't run here): nothing was started |
| 121 | the lane was stopped by someone else (`fleet stop`, the board) |
| 122 | the lane was lost: the worker stopped answering past the lease, or rebooted |
| 124 | `--timeout` passed; the lane is still running |
| 125 | dispatch error: bad job file, unknown host, or the hand-off failed with `--remote-only`, or the start may have reached the worker |
| 130 | interrupted with Ctrl-C; the lane was stopped |

A job that itself exits 120 to 130 (`timeout` exits 124, say) can't be told apart from these by code alone: the `FLEET-ERROR` line is what does. `--json` also reports `state` (`done`, `failed`, `local`, `nothing_fits`, `stopped`, `lost`, `timeout`, `dispatch_error`, `interrupted`), `fleet_error: true` for fleet failures, and `fallback` (why) when the job ran here.

## How do lanes get secrets?

A job lists the environment variable **names** it needs under `[needs] secrets`. Fleet never sees, copies or logs the values; it only checks which names each worker can provide.

**Why not the Keychain?** The macOS login Keychain unlocks when someone logs in at the Mac. A lane runs over SSH with nobody logged in there, so the Keychain is locked: `security find-generic-password` fails or pops a password dialog on a screen nobody is looking at. Moving Keychain items to a worker means a GUI session on that worker and someone approving there. Lanes don't use the Keychain.

Each worker gets secrets one of two ways, both readable over plain SSH:

1. **`~/.fleet/secrets.env` on the worker.** Lines of `export NAME=value`, mode 600. You write it; fleet never reads its values, and `fleet up` leaves it alone. The one exception is `fleet update`, which adds `CLAUDE_CODE_OAUTH_TOKEN` when you sign a worker in through it. `~/.fleet/env` (sourced from `~/.zshenv`) loads it, so plain lanes and `ssh <mac> cmd` see the same variables; agent lanes get only the names their job lists. Don't source `secrets.env` from your own `~/.zshenv` or `~/.zprofile` on a worker: agent lanes refuse to run there. From the driver, without sitting at the worker:

   ```sh
   ssh fleet-i9b 'umask 077; cat >> ~/.fleet/secrets.env'   # paste: export NAME=value, then Ctrl-D
   ```

2. **Doppler (recommended for more than a couple of secrets).** Put one Doppler **service token** in each worker's `~/.fleet/secrets.env` as `export DOPPLER_TOKEN=dp.st....`, install the `doppler` CLI on each worker (Homebrew: `brew install dopplerhq/cli/doppler`; elsewhere Doppler's install script, which can put it in `~/.local/bin` with no sudo; `fleet up` doesn't install it yet), and tell fleet:

   ```toml
   [secrets]
   provider = "doppler"
   # project = "prove-land"   # leave both unset with a service token; it's already scoped to one config
   # config = "ci"
   names = ["GH_TOKEN"]       # checked on every probe, so doctor warns before a job needs them
   ```

   A probe asks Doppler for secret names only (`doppler secrets --only-names`). A lane whose secrets aren't already in its environment runs as `doppler run --no-fallback --only-secrets <missing names> -- <command>`, so only the names the job asked for are injected and no fallback copy is written to disk.

What fleet does with the names:

- `fleet place` and `fleet drain` skip a worker that can't provide a needed secret, and say which: `not i9b: can't read secret DB_URL over SSH`.
- `fleet doctor` warns per job and worker when a named secret can't be read over SSH. It checks `[secrets] names`, every queued job, and any job file you pass with `--job`. It also flags a `secrets.env` other users can read, and a Doppler CLI that is missing or can't list names.
- A lane started with `--host` on a worker that lacks a secret fails at once with exit code 78, naming the missing variables and nothing else.
- Container lanes (`[needs] image`) get the named secrets as `docker run -e NAME`: names only, docker reads the values from the lane's environment.
- `[agent]` lanes: put `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) in `~/.fleet/secrets.env`, and the agent signs in without the Keychain. `fleet update` does this for you, per worker. Agent lanes always get that name, and otherwise only the names their job lists: see [scoped secrets](#agent-policy-the-right-model-and-permissions-per-kind-of-work).
- Values never go into `state/`, logs, events or lane payloads. A command that prints a secret will put it in its own lane log, so don't print them.

## How do I coordinate work across several repos and agent sessions?

Find work per repo, but schedule it for the whole machine. Every repo and session proposes into **one shared queue** on the main Mac, and one orchestrator starts approved work fairly:

1. **Propose.** Run `fleet audit --propose` in each repo, or `fleet propose job.toml` for agent tasks. Proposals record which repo and session they came from (`--by`), and the queue ignores a second copy of the same job.
2. **Approve.** `fleet approve <ids>`, `--repo <name>` or `--all`. Routine work can be approved at proposal time with `--approve`.
3. **Drain.** `fleet drain` starts approved work as lanes free up:
   - The repo with the fewest running lanes per unit of priority goes first, then higher priority, then oldest.
   - A repo at its `max_lanes` waits.
   - A job whose `touches` paths overlap a running lane in the same repo waits.
   - `fleet drain --dry` shows what would start and why everything else waits. `auto_drain = true` in `fleet.toml` lets the background watcher keep draining.

Per-repo limits live in `fleet.toml`:

```toml
[repos.web-app]
max_lanes = 6
priority = 2
```

**Why not let sessions coordinate in conversation?** Each agent session only sees itself, and the conversation is gone when it ends. The board is on disk on the main Mac, so every session reads the same state. That includes which repos have live agent sessions on the main Mac right now: `fleet board` finds running `claude`, `codex`, `aider` and similar processes and maps each to its git repo.

## How do I get a worker ready for a repo without sitting at it?

Each repo says what its workers need, and `fleet up` does it on every worker over SSH. Nobody logs in to a worker to install a toolchain or fix its PATH.

**1. Commit a setup script in the repo** at `.fleet/worker-setup.sh`:

```sh
#!/bin/sh
set -eu
# Pinned uv, installed per user, so it doesn't depend on MacPorts' version.
want=0.12.0
[ "$(uv --version 2>/dev/null | cut -d' ' -f2)" = "$want" ] || \
  curl -LsSf "https://astral.sh/uv/$want/install.sh" | env UV_NO_MODIFY_PATH=1 sh
```

**2. Point `fleet.toml` at the repo:**

```toml
[repos.prove-land]
path = "~/Dev/prove-land"   # where it is on the driver
setup = true
# setup_timeout = 600       # seconds to wait for the script on each worker (default 600)
```

`fleet up --plan` lists each repo's script and the commit it comes from. `fleet up` copies the script to every worker and runs it there. The report shows `setup <repo> @<sha>: ok` under each machine, or the failure with the script's last lines. The full output is saved in `state/logs/setup/<machine>/<repo>.log`, and `fleet doctor` keeps showing a failed setup until a later `fleet up` succeeds.

The contract for the script:

| | |
|---|---|
| What ships | the script as committed at `HEAD` (`git show HEAD:.fleet/worker-setup.sh`). Uncommitted edits never ship. |
| Who runs it | the worker's normal SSH user, never root. fleet refuses a script that calls `sudo`. |
| Environment | cleared, then the same login shell lanes use (`zsh -l`, which reads `~/.zshenv` and `~/.zprofile`). stdin is closed, so nothing can prompt. |
| Variables | `FLEET_REPO` (the repo name), `FLEET_MACHINE` (the worker's short name), `FLEET_REPO_SHA` (the commit the script came from), `FLEET_SETUP_DIR` (`~/.fleet/setup/<repo>`, its working directory, kept between runs), `FLEET_REPO_GIT` (the worker's copy of the repo, `~/.fleet/repos/<repo>.git`, present once a lane has run there) |
| When | on every `fleet up`, so it must be idempotent: check, then change only what's missing. |
| How long | `setup_timeout` seconds (default 600), enforced on the driver through the SSH call, so the worker needs no `timeout` command. A script that runs out of time is reported as failed, and the rest of `fleet up` carries on. |
| Root | packages that need root (GDAL, Postgres) go in `fleet.toml` under `[base]`, `[roles.*]` or `[machines]`, which `fleet up` installs and asks for the password once, from the driver. |

A setup script installs tools. It doesn't need to clone the repo: every lane gets a checkout of your last commit (a warm slot, so its `.venv` or `node_modules` carry over).

**3. `fleet doctor` checks the pins.** For each repo with a `path`, it reads the versions the repo pins: `[tool.uv] required-version` in `pyproject.toml`, `.tool-versions`, `.nvmrc`, `.node-version` and `engines.node` in `package.json`. Then it asks every worker which binary wins and what version it reports, in two shells: the one plain `ssh <mac> <command>` gets, and the one lanes get. Neither reads `~/.zshrc`. A mismatch is a warning that names the binary that wins and any matching copy further down `PATH`:

```
WARN  version pins [i9b]: prove-land pins uv ==0.12.0 (pyproject.toml [tool.uv] required-version), but over SSH
      /opt/local/bin/uv (0.13.10) wins; also on PATH: /Users/me/.local/bin/uv (0.12.0)
      fix: Put /Users/me/.local/bin ahead of /opt/local/bin on PATH in ~/.zshenv ...
```

**Or skip the worker's toolchain altogether.** A job can run inside a Docker image:

```toml
[needs]
image = "ghcr.io/acme/ci:2026-12"   # implies docker = true
```

The lane runs the command with `sh -c` inside that image. That's the job's `command`, or the `claude -p ...` command fleet builds from `[agent]`, so the image must contain the agent CLI for agent jobs. The job's `tools` are then looked for in the image, not on the worker. The worktree is mounted at `/work`, which is the working directory and `$FLEET_WORKTREE`, and the brief is at `/fleet/BRIEF.md`. Whatever the command leaves in `/work` is committed to the lane's branch as usual. The worker needs only OrbStack, and placement only picks Macs where it's running. The image must run on the worker's architecture: Intel workers need `linux/amd64` images, so use multi-arch images or set `arch`.

## Is there a live view?

`fleet top` is an interactive, auto-refreshing board in your terminal:

- **This Mac:** load, free memory, and agent sessions per repo
- **Workers:** lanes in use, memory, load, connection type, power, throttling, OrbStack
- **Repos:** sessions, lanes, approved and proposed work, caps and priority
- **Lanes and queue:** every running lane and open proposal, selectable
- **Insights:** the top parallelism findings

Keys: ↑↓ select · enter attach to a lane / approve a proposal · `a` approve all · `d` drain · `A` toggle auto-drain · `c` collect · `x` stop · `X` reject · `i` insights · `q` quit.

In cmux, give it its own workspace:

```sh
cmux new-workspace --name "fleet board" --command "fleet top"
```

`fleet board --json` gives agents the same snapshot.

## How do I find out where parallelism is being lost?

`fleet insights` reads the logs on the main Mac: probe history, placement decisions, lane durations and queue timestamps. Each finding comes with evidence, sample sizes and one suggestion:

| Insight | What it means | Typical fix |
|---|---|---|
| Main Mac saturated while workers sat idle | this Mac was over 80% load or under 15% free memory while 2+ lanes were free | `fleet audit --propose` in the repos it names |
| Busy repos that never offload | agent sessions ran in a repo in a quarter of probes, with no lanes from it | audit that repo |
| Approved work waited while lanes were free | the stall lasted from one probe to the next | turn on `auto_drain` or keep `fleet top` on `A` |
| Capacity-bound | all lanes were full with work waiting | lower `per_lane_gb` if workers' memory sat unused; otherwise add a worker or cap repos |
| Hot repo | one repo used 60%+ of lane time while others waited | `max_lanes` or `priority` |
| Lanes too short | many lanes finished faster than the hand-off is worth | batch quick checks, or run them locally |
| A Mac keeps being skipped | the same rejection reason over and over, like battery or a missing tool | fix that Mac |
| Held by overlapping paths, held by caps | drain waited on `touches` or `max_lanes` | split work by directory, or raise caps |
| Approval or start waits | median time from proposed to approved, or approved to running | approve routine work at proposal time |

## How do I move from Docker Desktop to OrbStack?

OrbStack's own migration copies containers, images and volumes in one command. The risk is stopping a stack that another agent session is using. `fleet engines` turns the move into a checklist every session can read:

```sh
fleet engines status --all            # each Mac: engines, docker context, Docker Desktop stacks per repo
fleet engines plan                    # one checklist entry per stack (this Mac; --host <worker> for others)
fleet engines handoff web-app         # run by each repo's session at a safe point: stops its stack, keeps the data
fleet engines migrate                 # once every stack is handed off: copy into OrbStack, switch the context
fleet engines resume web-app          # each session starts its stack again, now on OrbStack
fleet engines retire                  # quit Docker Desktop
```

Progress appears on `fleet board` and in a panel in `fleet top`. `fleet doctor` flags two engines running at once, and a docker context still pointing at Docker Desktop. The `fleet-orbstack` skill walks each session through its part. OrbStack's copy leaves Docker Desktop's data in place, so you can delete it once everything runs.

## How does mac-fleet decide which Mac runs a job?

1. **Probe.** `fleet probe` makes one SSH round trip per Mac. It reads memory pressure, load, running lanes, whether the Mac is on the charger, thermal throttling, whether OrbStack is running, installed tools, which repos are already there, and the connection type from `tailscale ping` (local network, direct or relayed). No agent runs on the workers.
2. **Filter.** A Mac is skipped if it's unprovisioned, unreachable, on battery, the wrong chip type, missing a tool or a needed secret, without a running OrbStack when the job needs Docker, out of free lanes or memory, or on a relayed link for a heavy-data job. A Mac with `claude_max_pct` is also skipped for Claude jobs once the Claude account has used that much of its weekly or 5-hour limit (below).
3. **Score.** The rest are ranked by free lanes, free memory, whether the repo is already there, connection type, thermal headroom and load.
4. **Explain.** The pick comes with one line of reasons, and every rejected Mac says why. Interactive jobs and jobs shorter than `local_below_min` (3 minutes by default) stay on the driver.

Lane capacity per Mac is `(RAM − 8 GB) / 4 GB`, so a 64 GB machine gets 14 lanes. You can change both numbers in `fleet.toml`.

**Leaving part of the Claude account to yourself.** `m2 = { claude_max_pct = 50 }` under `[machines]` in `fleet.toml` stops that Mac from starting Claude jobs once the account it is signed in to has used 50% of its weekly or 5-hour limit, whoever used it. The Mac asks Claude Code for the figure (`/usage`, which runs no model) and asks again just before each Claude job, `--host` included. If the weekly figure can't be read, Claude jobs don't start there; the 5-hour limit counts whenever Claude Code reports it. A job already running finishes, so usage can end a little above the number. fleet sees Claude in a job's `[agent]` table, `needs.tools` and command, not inside a script the command calls: give such a job `needs.tools = ["claude"]`.

## How do results come back?

1. **Hand off:** the driver sends your commit to a bare repo on the worker as a git bundle over SSH, then sends the command and brief. It isn't a `git push`, so your repo's push hooks don't run, and any ref can be sent, not only the one checked out.
2. **Run:** the worker resets a warm slot to that commit (or creates a fresh worktree when none is free), runs the repo's `.fleet/lane-pre.sh`, the command in tmux in a login shell, and `.fleet/lane-post.sh`, and commits anything left uncommitted when the command exits.
3. **Collect:** `fleet collect` fetches branch `lane/<id>` into your repo. Nothing merges automatically, and workers never need GitHub credentials.

While a lane runs, a lease file on the driver tracks it, and a background watcher reports state changes. If a worker stops answering for longer than the lease (15 minutes by default), the lane is marked `lost`. Its output is still saved on the driver, and mac-fleet doesn't retry on its own. Lanes can't start other lanes.

## How do I see offloaded work in cmux?

If you use [cmux](https://cmux.com), the included adapter (`adapters/cmux/fleet-cmux`) adds:

- a workspace group per worker, named **fleet · i9a**
- a workspace per lane running `fleet attach <id>`
- a status pill showing starting, running, done, failed or lost
- a notification when a lane finishes or fails

It targets the cmux CLI documented for 0.64.20 and later. Run `adapters/cmux/fleet-cmux doctor` to check which calls your version supports. The core doesn't depend on it: remove it from `[notify]` in `fleet.toml` to turn it off.

## How do I diagnose problems?

`fleet doctor` runs checks and gives a fix for each finding. Add `--collect` to pull a snapshot from every worker, or `--bundle` to get a shareable tarball with no keys.

Everything doctor reads is stored on the driver under `state/logs/` (in the state folder, `~/.local/share/fleet/state` unless you moved it):

| File | Contents |
|---|---|
| `lanes/<id>.log` | each lane's full output, saved when it ends |
| `fleet.jsonl` | every command: arguments, exit code, duration, error |
| `probe.jsonl` | every probe, for trends like flapping, throttling or memory |
| `up-*.log` | full provisioning output |
| `setup/<machine>/<repo>.log` | output of each repo's `.fleet/worker-setup.sh` from the last `fleet up` |
| `workers/<name>.txt` | worker snapshots: lanes, tmux, disk, power, tools, failed-lane tails |
| `notify.log`, `cmux.log`, `watch.log` | notifier and watcher output |

It catches, among other things:

- Claude Code not signed in on a worker, checked over SSH in the same login shell a lane gets (`claude auth status`; no token is read or printed). `fleet update` walks you through signing it in from the driver
- a lock screen that's on for a worker's user (`sysadminctl -screenLock status`, read without a password); `fleet update` offers to turn it off
- an agent CLI that isn't logged in on a worker, from auth errors in lane logs
- outdated lane runners, by hash
- Macs that keep dropping off, from the probe history
- thermal throttling, OrbStack not running, low disk, and Macs on battery
- Docker Desktop and OrbStack running at the same time, or a docker context still pointing at Docker Desktop
- stuck or lost lanes and failing notifiers
- a repo's pinned tool versions (uv, Node and others) that a worker's SSH or lane shell doesn't match, naming the binary that wins
- a repo's `.fleet/worker-setup.sh` that failed or wasn't committed
- secrets a job names that a worker can't read over SSH
- Docker Compose stacks left running by lane checkouts that are gone, and old collected lanes still on a worker (`fleet gc`)
- whether each worker **comes back unattended after a reboot** (below)

### Does each worker come back by itself after a reboot?

`fleet doctor` gives every reachable worker a verdict, **comes back unattended after reboot: yes or no**, with the reasons. It reads, over SSH and without sudo:

- FileVault (`fdesetup status`). With FileVault on, a rebooted Mac waits at the unlock screen with no network and no SSH until someone types a password at it. That makes the verdict **no**.
- Whether `fdesetup authrestart` is supported. If it is, planned reboots can unlock once on the way back up: `ssh -t <mac> sudo fdesetup authrestart`. Unplanned ones (power cut, crash, a macOS update) still stop at the unlock screen, so on a worker whose disk holds nothing that needs encryption at rest, turning FileVault off is the hands-off choice.
- Automatic login. SSH and lanes don't need it, but OrbStack is an app and starts only after a login. Doctor notes this on Docker workers. macOS disables automatic login while FileVault is on.
- `autorestart` from `pmset` (power back on after a power cut). It doesn't affect a reboot, so when it's off on a desktop doctor adds a note rather than a **no**. `fleet up` turns it on for desktops. `[laptop] lid_closed` (`disablesleep`) doesn't affect reboots either.
- Whether Tailscale runs as the boot-time daemon (a launchd system job such as `org.macports.tailscale` or `homebrew.mxcl.tailscale`) or only as the Tailscale app, which starts after a login and leaves the Mac off the tailnet until then.

There's no `fleet reboot` command yet: `authrestart` needs sudo on the worker, so run the line above yourself. `fleet update` offers to turn FileVault off on a worker where it's on, after explaining the tradeoff; the default is No.

## How does mac-fleet compare to other options?

| | mac-fleet | GitHub Actions self-hosted runners | Ray | ssh + tmux by hand | exo |
|---|---|---|---|---|---|
| Runs | any command or agent session, when you ask | CI workflows triggered by GitHub events | Python functions and actors | anything | LLM inference |
| Picks the machine | yes, with reasons | by runner labels | yes | you do | splits one model across machines |
| Results come back as | a git branch | CI status and artifacts | Python objects | whatever you copy back | API responses |
| Intel Macs | yes | yes | [no prebuilt macOS Intel wheels after 2.48](https://discuss.ray.io/t/deprecation-notice-macos-x86-64-wheels/22939) | yes | no; needs Apple Silicon |
| Multi-machine on macOS | yes | yes | [officially Linux-only](https://github.com/ray-project/ray/blob/master/doc/source/cluster/getting-started.md) | yes | [RDMA over Thunderbolt 5 on macOS 26.2+](https://github.com/exo-explore/exo) |
| Agent-friendly | JSON CLI, Claude Code plugin, event stream | no | no | no | OpenAI-compatible API |

mac-fleet doesn't pool CPUs into one machine. No tool can make several Macs act as one, and a VM always runs on a single host. mac-fleet sends whole jobs to whichever Mac has room.

## Can I use it from another agent harness?

Yes. The contract is the CLI, which outputs JSON, plus an event stream.

| Command | Output | Exit codes |
|---|---|---|
| `fleet audit --json` | candidates with needs, blockers, durations (with `est_source`, `est_guess`), verdicts, and the CI jobs left out (`skipped`) | |
| `fleet status --json [--brief]` | cached view: `state`, `verdict`, `totals`, `workers`, `repo.lanes_running`, `probe` (no SSH, under a second) | |
| `fleet preflight --json [--docker]` | per worker `ok`, `why`, disk, Docker, setup; `ok` names the workers that can take a job | 0 some can, 1 none, 2 not set up |
| `fleet probe --json` | live state per machine | |
| `fleet place job.toml --json` | `{host, reason, ranked, rejected, rejected_kinds}` (each kind: `unreachable`, `capacity`, `misfit` or `stale_probe`); host is a name, `"local"` or `null` | 0 placed, 2 nothing fits |
| `fleet run job.toml --json` | `{dispatched, lane}` | 0 started, 3 stay local, 2 nothing fits, 1 error |
| `fleet run --wait job.toml --json` | `{dispatched, state, exit, rc, lane, log, log_tail}` | the job's own code; 120 nothing fits, 121 stopped, 122 lost, 124 timeout, 125 dispatch error, 130 Ctrl-C (stay-local jobs run here) |
| `fleet exec --json [--pull] -- <command>` | as `run --wait`, plus `pull` (`applied`, `branch`, `nothing`, `skipped`) with `--pull`, and `cleaned` or `kept` | the command's own code; same fleet codes as `run --wait` |
| `fleet test --json -- <pytest args>` | `counts`, `failures` (`id`, `message`, `where`), `shards` (host, lane, tests, predicted and actual seconds, state, rc, log), `predicted_makespan_s`, `actual_makespan_s`, `wall_s`, `where`, `waited_s`, `share_shards`, `fallback`, `junit`, `dir`, `exit` | 0 passed, 1 test failures, pytest's 2-5; fleet codes 120, 121, 122, 124, 125 with `fleet_error`; 130 Ctrl-C |
| `fleet lanes --json`, `fleet collect <id> --json` | lane records, branch, commits, diffstat | |
| `fleet board --json` | this Mac, workers, lanes, queue, per-repo rollup, insights | |
| `fleet propose job.toml --json`, `fleet queue --json` | proposals across repos | |
| `fleet drain --json [--dry]` | what started, and why everything else waits | |
| `fleet insights --json` | parallelism findings with evidence and suggestion | |
| `fleet usage --json` | per account, `windows.seven_day` and `windows.five_hour`: `used_pct`, `left_pct`, `resets_at`, `read_at`, `ended`, `at_reset_pct`, `runs_out_at`; a window the plan doesn't report is `null` | |
| `fleet doctor --json` | findings with severity, evidence and fix | 1 if any error |
| `fleet roles --json` | driver, workers, and the paragraph as Markdown and plain text | |

Every command with `--json` also takes:

- `--fields a,b,lane.id`: keep only those keys, of the object or of each item of a list (dotted for nested keys). It implies `--json`. `fleet exec --json --fields exit,state,log_tail -- make lint` is about 90 bytes instead of the whole lane record.
- `--envelope`: the same shape for every command, `{"schema_version": 1, "command", "ok", "exit", "data"}`. A fleet failure in `exec`, `run --wait` or `test` adds `"error": {"code": "FLEET_NOTHING_FITS", "message", "fix", "transient"}`. Plain `--json` keeps the shapes above.

When a command fails with an error instead of a result, `--json` prints `{"schema_version": 1, "command", "ok": false, "exit", "error": {"code", "message", "fix", "transient"}}` on stdout (`code` is `NOT_FOUND`, `INVALID_INPUT`, `USAGE` and so on), and stderr gets `fleet: <message>` and a `fix:` line. Exit codes are as listed above.

Progress lines go to stderr. `-q` (or `FLEET_QUIET=1`) on `exec`, `run --wait` and `test` drops them and keeps warnings, fallbacks, kept-lane lines and `FLEET-ERROR`, so a successful `fleet exec -q -- <cmd>` prints only the command's own output. Off a terminal, `fleet board` and `fleet top` print plain text: no boxes, bars or key legend. `NO_COLOR` is honoured. `fleet help <command>` shows a command's flags, examples and exit codes; `fleet --version`; `fleet completion zsh|bash` prints shell completion (`eval "$(fleet completion zsh)"` in `~/.zshrc`). [docs/cli-audit.md](docs/cli-audit.md) rates the CLI against [better-cli](vendor/better-cli/SKILL.md) and lists what's left.

Each lane event is appended to `state/events.jsonl` and sent as JSON to every command listed under `[notify]`:

```json
{"v": 1, "type": "lane.done", "ts": "2026-12-15T19:59:49Z", "host": "i9a", "text": "lane 1215-a3f9 done on i9a rc=0: Stream CSV export", "lane": {"id": "1215-a3f9", "branch": "lane/1215-a3f9", "rc": "0"}}
```

Event types: `lane.dispatched`, `lane.running`, `lane.done`, `lane.failed`, `lane.stopped`, `lane.lost`, `lane.collected`, plus `queue.proposed`, `queue.approved`, `queue.rejected` and `queue.dispatched`.

## FAQ

**Do I need Tailscale?**
Yes, for now: workers are found through Tailscale. When two Macs are on the same network, traffic between them goes directly over the LAN, so Ethernet still helps.

**Can I mix Intel and Apple Silicon Macs?**
Yes. Placement knows each Mac's chip type, and a job can require `x86_64` or `arm64`. Intel workers build amd64 Docker images natively.

**Can it run Claude Code sessions on another Mac?**
Headless ones, yes; interactive ones, no. A lane with an `[agent]` table runs `claude -p` with the permissions set in the job file, so nobody has to approve anything at the worker. Workers don't host interactive sessions. Claude Code must be signed in on the worker: `fleet doctor` checks it over SSH, and you sign in from the driver with `ssh -t <worker> claude` and /login.

**Does my code leave my machines?**
No. Code moves between your own Macs over SSH. Tailscale coordinates the connections but doesn't carry your repository.

**What happens if a worker sleeps or reboots mid-job?**
The lane is marked `lost` once its lease expires. The output saved so far stays on the driver, and any commits stay on the worker. Run it again with `fleet run`, and placement picks a Mac that's up. `fleet doctor` tells you whether each worker comes back by itself after a reboot.

**I have agents running in several repos. Will offloading from one starve the others?**
Not if the work goes through the queue. `fleet drain` gives each repo a fair share of free lanes, weighted by `priority` and capped by `max_lanes`. `fleet board` shows every repo's sessions, lanes and waiting work in one place.

**Does it merge results automatically?**
No. You get a branch and a diffstat, and merging is up to you.

**Does it work on Intel Macs now that Homebrew has moved them to Tier 3?**
Yes. [Homebrew moved Intel Macs to Tier 3 in September 2026](https://docs.brew.sh/Support-Tiers): no CI and no new bottles. It plans to stop running on Intel in September 2027. So mac-fleet uses [MacPorts](https://www.macports.org) on Intel and Homebrew on Apple Silicon (`package_manager = "auto"` in `fleet.toml`).
- **Command-line tools:** the base set has the same names in both, so one list in `fleet.toml` covers both. `[macports] names` maps any that differ.
- **Apps:** MacPorts has no casks. For apps such as OrbStack and AlDente, fleet downloads the signed DMG that the Homebrew cask points to, checks its SHA-256, and copies the app into `/Applications`. You can pin a download under `[apps.<name>]`.
- **Tailscale:** comes from the MacPorts `tailscale` port and runs at boot.
- **Passwords:** installing ports needs root. `bootstrap.sh` installs the base ports while you're at the keyboard. If `fleet up` finds ports missing later, it prints a `ssh -t <mac> sudo port install ...` line for you to run, rather than adding a sudo rule.

**Can I run `fleet` on a worker?**
No. Workers run lanes; only the driver Mac drives the fleet. If the plugin is installed on a worker, its `fleet` command says "this Mac is fleet worker <name>" and points you back to the driver.

**Can laptops be workers?**
Yes. Provisioning installs AlDente so you can cap the charge for always-plugged-in laptops. A laptop running on battery is never chosen.

**Does it support Linux workers?**
Not yet. Provisioning is macOS-specific, though the lane runner is portable bash.

## Requirements and testing

- **Driver:** macOS with uv, git and Tailscale. Workers: macOS (Intel or Apple Silicon) set up with `bootstrap.sh`. Provisioning uses [pyinfra](https://pyinfra.com).
- **Package managers:** MacPorts on Intel (macOS 13 to 26) and Homebrew on Apple Silicon, chosen per Mac. Set `package_manager` in `fleet.toml` to use one everywhere or to override a single machine.
- **Docker engine:** wherever mac-fleet says Docker, it means the Docker engine, and that engine is [OrbStack](https://orbstack.dev). `fleet up` installs OrbStack on workers, a job's `docker = true` means "only Macs where OrbStack is running", and remote contexts talk to each worker's OrbStack.
- **OrbStack license:** OrbStack is [free for personal use and $8 per user per month for business, commercial or freelance use](https://docs.orbstack.dev/faq), with one license per person across their Macs. If that doesn't fit, remove `orbstack` from the roles in `fleet.toml` and install another engine yourself. Placement only needs a working `docker` socket.
- **Tests:** the suite (`uv run --group dev pytest`) drives the real lane runner end to end against simulated workers: done, failed, stopped, lost and collected, and `fleet run --wait` with each of its exit codes. It also covers fair drain across two repos, auto-drain, the board, insights from synthetic logs, placement, audit, doctor, the Docker Desktop to OrbStack migration against fake `docker` and `orb` commands, MacPorts provisioning and checksum-verified app installs against fake `port`, `curl` and `hdiutil` commands, per-repo worker setup scripts, version pin checks in both worker shells, container lanes against a fake `docker`, the cmux adapter against a fake cmux, and the plugin layout. The plugin and marketplace pass `claude plugin validate`.
- **Not yet covered:** broad testing on real hardware, including a real MacPorts install on an Intel Mac. The cmux adapter is built from cmux's documentation, so check it with its `doctor` command. Reports from real fleets are welcome.

## Security

- `state/keys/` (in `~/.local/share/fleet/state`, or a not-yet-migrated checkout's `state/`) holds a private key for each machine. It lives only on the driver. A checkout's `state/` is gitignored.
- Workers allow passwordless sudo for `/usr/bin/pmset` only. On Intel Macs, installing MacPorts packages still asks for your password.
- On MacPorts Macs, app downloads are checked against the SHA-256 in their Homebrew cask (or the one you pin) before anything is copied. `bootstrap.sh` installs the MacPorts package only after it passes Gatekeeper.
- Every fleet Mac trusts every other fleet Mac over SSH. `fleet rm <name>` followed by `fleet up` revokes a machine.
- Lane commands run as your user on the worker, with whatever that machine's agent CLI is allowed to do. A repo's committed `.fleet/agents.toml` bounds what headless agent lanes there may use (model, permission mode, budget, turns, tools, secrets); agent lanes see only the secrets their job names. `bypassPermissions` needs the job's or the driver's opt-in and lets the agent do anything your account on that worker can: see [Agent policy](#agent-policy-the-right-model-and-permissions-per-kind-of-work).
- A repo's `.fleet/worker-setup.sh` runs as your user on every worker, with no sudo and no terminal. Only what's committed at `HEAD` ships, so review it like any other code in the repo.
- Secrets: fleet handles only their names. Values live in `~/.fleet/secrets.env` (mode 600, written by you) or in Doppler, and never pass through the driver, `state/`, logs or events.

## Project layout

```
bootstrap.sh            run once on each worker Mac
fleet                   CLI entry point (uv); runs from a checkout or from the plugin's copy
fleet.toml              defaults: packages, roles, lanes, offload thresholds, notifiers (copied to ~/.config/fleet)
fleet_lib/              init, roles, agents (agent policy), audit, probe, status, preflight, place, lanes, slots, wait, exec_, testrun
                        (+ fleet_test_plugin, the pytest plugin each `fleet test` run loads), gc, queue, drain,
                        board, top, insights, engines, doctor, update, worker_setup, pins, logs, events, out (--json, --fields,
                        --envelope, -q, plain text off a terminal)
inventory.py, deploy.py pyinfra provisioning
worker/lane             lane runner installed on workers (bash 3.2)
adapters/cmux/          cmux notifier
plugin/                 Claude Code plugin: seven skills (with their scripts), a SessionStart hook, bin/fleet, and cli/ (links to the CLI's files; the
                        plugin cache replaces them with the files, so the installed plugin carries the CLI)
.claude-plugin/         marketplace entry
examples/               job.toml ([agent] lane) + brief.md; agents.toml (a repo's agent policy);
                        warm-slots/ (lane hooks and a path-hashed compose stack)
llms.txt                short overview for AI tools
docs/cli-audit.md       the CLI rated against better-cli, with follow-ups
vendor/better-cli/      contributor guide for CLI changes (Apache-2.0, not shipped in the plugin)
```

## License and maintainers

MIT. Built and maintained by [DMG Studio](https://github.com/DMG-Venture-Studio), an agent-native venture studio. Issues and pull requests are welcome. See [CHANGELOG.md](CHANGELOG.md) for what changed.

`vendor/better-cli/` is [better-cli](https://github.com/yogin16/better-cli) by yogin, Apache-2.0, copied unmodified for contributors (see [NOTICE](NOTICE) and [VENDORED.md](vendor/better-cli/VENDORED.md)). It isn't part of the plugin.
