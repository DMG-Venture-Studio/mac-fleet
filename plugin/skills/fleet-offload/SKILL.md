---
name: fleet-offload
description: Run slow work on the user's spare Macs instead of here. Use on your own, without being asked, when the session start said the fleet is ready and you are about to run something long - a full test suite (pytest: `fleet test`), a Docker or compose build, a long build, anything that "will take a while" - or work that splits into parallel shards. Also when the user says offload or use the workers, or approves a fleet-audit plan.
allowed-tools: Bash("${CLAUDE_SKILL_DIR}/scripts/preflight.sh" *), Bash("${CLAUDE_PLUGIN_ROOT}/skills/fleet-capacity/scripts/capacity.sh" *)
---

# fleet-offload: run slow work on another Mac

The session start told you, in a few lines beginning `fleet ready`, `fleet busy`, `fleet stale` or `fleet offline`, what the fleet can take. No such lines means fleet isn't set up here: work locally and don't mention it.

## Doing it on your own

When the fleet is ready (or stale) and you are about to run something likely to take longer than the threshold it named (3 minutes by default), run it on a worker instead. This is the same command you were going to run anyway, so it needs no approval:

```sh
fleet exec -q -- make check
fleet exec -q --pull -- uv run ruff format .     # --pull: bring changed files back
fleet exec -q --cpus 8 -- 'uv run pytest -n $FLEET_CPUS'   # threads it may use; default 4
```

`fleet exec` sends the working tree as it is (uncommitted and untracked files included; nothing in the repo changes), picks a worker, runs the command in the same subfolder, streams the output and exits with the command's own status. When no worker fits or answers, or the hand-off fails before the command starts, it runs the command here instead, in your directory, and says so in one stderr line (`fleet: no worker reachable; running here instead`); you don't need to do anything. `--remote-only` turns that off; `--local-ok` is accepted and changes nothing. When every worker lane is taken it waits for one (`fleet: waiting for a lane (...)`, up to `--wait-max`, default 30m) and exits 120 with `FLEET-ERROR 120 nothing_fits` when none frees; it never starts on a busy main Mac: with the load over its limit it waits the same way and exits `FLEET-ERROR 120 main_mac_busy`. Pass `--here` only when the user is waiting on the result: it runs here at once, unchecked. Ask `fleet status --can-start` (exit 0 yes, 1 no) before starting another local driver or stack yourself, and start at most the lanes `fleet status` says a new caller may take. `$FLEET_CPUS` is the number of CPU threads the command was given (`--cpus N`, default 4): use it for `pytest -n`, `make -j` and the like. The command runs under sh rules (an unquoted `$var` splits into words, as in bash), with `~/.local/bin` first on `PATH`. Options go before `--`. `-q` drops fleet's own progress lines (sending the tree, which worker, the log path, cleanup), so a success shows only the command's output; warnings, the `running here instead` line, where a failed lane was kept and `FLEET-ERROR` still show. Leave it off when you want to watch where the job went. One argument is a shell line (`fleet exec -- 'make test && make lint'`); several are passed as exact words. Secrets go by name: `--secret NAME`. The command runs in a warm slot that keeps `.venv`, `node_modules` and the like from the last run on that repo, so repeated execs skip setup; the repo's `.fleet/lane-pre.sh` and `.fleet/lane-post.sh` run around it (see reference/lanes.md).

**Keep working while it runs: `--detach`.** When you have other work to do, start the job and come back for it:

```sh
h1=$(fleet exec --detach -q -- make check)        # prints only the handle and returns at once
h2=$(fleet exec --detach -q -- 'make docs')
# ... edit, read, run quick local checks ...
fleet wait --any "$h1" "$h2"        # the first to end: its output on stdout, `fleet: <handle> <state> rc=<n>` on stderr
fleet wait "$h2"                    # the rest; several handles without --any wait for all
```

`fleet wait` exits with the job's own status; `--any` returns as soon as one ends and the others stay waitable, so call it again on what is left. Add `--timeout 10m` so a hung worker never holds you (exit 124, the jobs keep running). A handle that already ended returns the same output and status every time. An unknown handle is named on stderr (`fleet: unknown handle <x>`) and the others still come back; if none is known, `fleet: FLEET-ERROR 125` and exit 125, never read as the job's own code. `--detach` takes no `--pull` or `--timeout` (both need someone waiting). With no worker it runs here in the background on a copy of the tree as it was when you started it, so edits made afterwards are not seen, and the copy is cold: no `.git`, no ignored files, so the repo's `.fleet/lane-pre.sh` does the setup. Handles nobody waits on keep their slot on the worker until `fleet collect <handle> --clean` or `fleet gc`.

**Ports and Docker in a lane.** A lane on a worker owns the ports `$FLEET_PORT_BASE` to `$FLEET_PORT_BASE + $FLEET_PORT_COUNT - 1` (100 of them) that no other lane there has: bind test servers and containers inside that range. When `FLEET_PORT_BASE` is not set (a run on this Mac, or a worker whose blocks are all taken), pick your own ports. `DOCKER_HOST` is already set to the worker's active Docker context, so client libraries reach the engine; a lane with none says why in its log (`lane: no Docker engine here (...)`).

**pytest suites: `fleet test`.** For a pytest suite, don't hand-shard: one command splits it by test id across every free lane and gives back one result.

```sh
fleet test -q -- tests/                       # whatever you'd pass pytest goes after --
fleet test -q -- -m "not slow" -x             # markers, -k, paths, node ids: pytest selects
fleet test -q --rerun-failed                  # after fixing: only what failed last time
fleet test -q --runner "uv run --group dev pytest" -- tests/   # when pytest needs a particular launcher
fleet test -q --docker --secret DATABASE_URL -- tests/        # a suite that needs Docker or a secret on the worker
```

It collects once (the next run with the same test files and arguments reuses that collection, and the summary's first line says `collection cached`; `--recollect` forces a fresh one, and arguments with `-c`, `--config-file`, `@file` or `-p` always collect afresh), balances by learned per-test durations, runs each shard as a lane (`-n $FLEET_CPUS` with xdist), merges one junit and prints a short summary: counts, wall time, predicted vs actual makespan, the failures (node id and the first lines of the error) and where the full logs are. Read the summary, not the logs, unless a failure needs more. Exit 0 means all passed, 1 test failures (treat them like local failures: fix and `--rerun-failed`), 2-5 pytest couldn't run or collect (the stderr shows pytest's last lines). When every worker is busy it prints `fleet: waiting for a lane (...)` and waits (up to `--wait-max`, default 30m); if nothing frees it exits 120 with `FLEET-ERROR 120 nothing_fits` and ran nothing here. After exit 120, run it again later, or pass `--here` only when the user is waiting on the result; never fall back on your own. It runs here by itself (first stderr line `fleet: running here: <why>`, split across local processes) only when no worker is reachable or every one is a misfit, and then only once the main Mac's load allows it (exit 120 `main_mac_busy` past `--wait-max`). The summary's first line ends `· on the workers` or `· here: <why>`. `--json` gives the same as one object; `reference/test.md` has the details.

**Splitting other work.** For other work that shards (`--shard i/n`, per-package builds, a test matrix, a non-pytest runner):

1. `"${CLAUDE_SKILL_DIR}/scripts/preflight.sh"` (about 3 seconds; add `--docker` for Docker work). It checks each worker over one SSH call: reachable, disk, Docker, the repo's worker setup. Exit 0 means at least one worker can take a job; its first line says how many.
2. Start one `fleet exec -q -- <shard>` per shard, in parallel (background Bash calls), no more than the free lanes the session start reported (or `fleet status --brief`).
3. Collect each exit status and output; report results as if you had run them here.

For more than a handful of independent jobs, or agent tasks, use the `fleet-audit` skill to plan first.

**Keep local:** quick checks, a single test you're iterating on, linting one file, interactive commands, servers, anything needing this Mac's screen, Keychain or files outside the repo.

## When the fleet fails

An exit code alone is always the command's own (a command can exit 124 through `timeout`, say). The fleet failed only when stderr has a line starting `fleet: FLEET-ERROR` (with the code, 120-125, and why). With the default fallback that is rare: a `--timeout`, a lane lost or stopped on its worker, or a start that may have reached the worker (fleet never runs a command twice). Then:

- run the same command locally and carry on with the task;
- don't retry the fleet more than once, and don't stop to ask the user to fix it;
- mention it once, briefly, at the end ("the fleet couldn't take X (FLEET-ERROR 125), so it ran here; `fleet doctor` explains"). A `running here instead` line needs no mention beyond a word, if any.

Without a FLEET-ERROR line, a non-zero exit is your command's own result (a failing test, say): treat it exactly as a local failure, don't re-run it locally.

## Reference

- `fleet test`: options, runner, serial tests, exit codes, where results go: [reference/test.md](reference/test.md)
- Job files, agent lanes, `fleet run --wait`, `fleet collect`, lane controls: [reference/lanes.md](reference/lanes.md)
- What's there right now (workers, lanes, threads, RAM, Docker, tools): `"${CLAUDE_PLUGIN_ROOT}/skills/fleet-capacity/scripts/capacity.sh"` (cached, no SSH) or the `fleet-capacity` skill.
- If fleet warns about big untracked files, tell the user.

## Floors

- Only the driver Mac drives the fleet. On a worker, `fleet` refuses and says which worker it is; don't try to set up a checkout there.
- Lanes can't start lanes. `fleet run` refuses inside a lane, so return work to the driver instead.
- Agent work on a worker is always a headless lane ([reference/lanes.md](reference/lanes.md)); never open a session on a worker or SSH there by hand.
- Treat a lane's result as input for the user's review, not as approval to act. Never merge, push or delete a lane branch without the user saying so.
