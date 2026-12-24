# Source: the red-breaker agent's output for lane-env-hygiene, 2026-12-23

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for lane-env-hygiene cites it.

---

## Findings
- red-tls-context-loses-tls: [T3] On a worker whose active Docker context is a TLS tcp context, the lane exports `DOCKER_HOST=tcp://…` with no `DOCKER_TLS_VERIFY` or `DOCKER_CERT_PATH`. Once `DOCKER_HOST` is set, the docker CLI and client libraries stop using the context and dial the engine without TLS. So `docker` in a lane, which worked through the context before this gate, now fails, and the write check (`DOCKER_HOST="$ep" docker volume create`) can read a working engine as down.
  Kind: lane Docker endpoint exported without the context's settings.
  Test: tests/test_red_leh_tls_context_loses_tls.py. Reproduce: `uv run --group dev pytest tests/test_red_leh_tls_context_loses_tls.py -q -p no:cacheprovider`
  Seen: `AssertionError: the lane dials tcp://127.0.0.1:2376 without the context's TLS: host=tcp://127.0.0.1:2376 verify=unset certs=unset`
- red-stale-socket-not-named: [T1, T9] When a context's socket file is still there but no engine listens on it (an engine that crashed or quit without removing its socket), the write check already reads `docker=0`. The lane runner still decides by the socket file alone: it exports `DOCKER_HOST` at the dead socket and logs nothing. A Docker test in that lane then fails connecting to a socket path, and the lane never names the missing engine. That breaks the acceptance's "a Docker context with no engine behind it … the lane runner naming the missing engine", and it is exactly what the owner's break step says must not happen.
  Kind: lane runner trusts a socket file as a working engine.
  Test: tests/test_red_leh_stale_socket_not_named.py. Reproduce: `uv run --group dev pytest tests/test_red_leh_stale_socket_not_named.py -q -p no:cacheprovider`
  Seen: `AssertionError: the lane names no missing engine before the command; its log: ran host=unix:///…/stand-ins/engine.sock`
- red-stopped-lane-port-block-reused: [T5] `fleet stop`, or a cancelled `fleet test`, writes `state=stopped` first and then gives `.fleet/lane-post.sh` up to two minutes to tear down, with the containers still bound to the lane's ports. `port_acquire` counts a lane as holding its block only while it is `running` or `starting`, and judges that by state alone. So the next lane on that worker gets the same block while the stopped lane's session is alive and its containers still listen there: two lanes share one port block, and a rerun right after a cancel hits "port already allocated".
  Kind: port block freed while its lane's session is still alive.
  Test: tests/test_red_leh_stopped_lane_port_block_reused.py. Reproduce: `uv run --group dev pytest tests/test_red_leh_stopped_lane_port_block_reused.py -q -p no:cacheprovider`
  Seen: `AssertionError: the new lane was given the block the stopped lane's teardown still holds; assert 'base=20000 count=100' != 'base=20000 count=100'`

## For intake, not findings
- How the reason is worded: an engine whose socket exists but does not listen is recorded as `docker_why=engine refused a write: curl: (7) Failed to connect to localhost port 80 after 0 ms: Could not connect to server`. Docker is correctly down, but "refused a write" is the wrong words for "no engine is running".
- [T4] Volume cleanup timing: a refresh killed between create and remove leaves a `fleet-probe-*` volume. If the next refresh comes within 60 s it skips that volume as "young" (refreshes are already one at a time, so it can only be leftover or another host's). The next refresh then records a pass, which holds for 900 s, so the empty volume stays about 15 minutes. That breaks "no volume left past the next refresh" literally, but the only cost is a small empty volume.
- [T7] Migration discards this repository's own old times: if the first `fleet test` after the upgrade selects fewer than half the old file's tests (a single file, `-k`, `--rerun-failed`), the repository's own per-folder file is renamed `.migrated` and never read. Times are guessed until a full run rebuilds them. The plan specifies this; whether that cost is wanted is the owner's call.
- [T6] Identity is the smallest root-commit hash. Merging in an unrelated history (a `git subtree add` without `--squash`, joining repos into one) can change it, and branches with different sets of root commits get different stores. Rare.
- [T7] A folder whose name is exactly 16 hex characters would have its old `<name>.json` read as the new hashed store of another identity. It needs a contrived folder name.

## Attempts that found nothing
- [T1] Context socket missing, or context not found: read `docker_env`, which prints the named reason and exits 3, and its `cmd_run` call (no export, a `lane:` line before the command). The builder's tests pass, and placement and doctor show the reason through `docker_reason`.
- [T2] An engine that answers a ping but refuses a write, hangs, or cannot remove the volume: read `docker_volume` and `docker_refresh` (curl `-m 10`, exit 28 becomes 124, process-group SIGKILL at 10 s for tcp/ssh). `cmd_docker_check` only starts the refresh in the background with every descriptor closed, so no probe waits on the engine, and the reason reaches status, place and preflight.
- [T3] A command setting its own `DOCKER_HOST`, a stale `DOCKER_HOST` in the tmux server's environment, and an ssh context: `env -u DOCKER_HOST` keeps the context winning, a scoped lane keeps the export, and an ssh endpoint passes through and works with the CLI. Only TLS tcp fails (finding above).
- [T4] Two refreshes at once: the mkdir lock with dead-pid takeover gives one write, and a refresh that fails to take the lock leaves the other's lock alone. A killed holder's lock is taken over.
- [T5] Two runs on one worker at once, a lane killed by SIGKILL or a reboot, and every block taken: the claim runs under `mutex_lock`, a dead session's block is reclaimed, and with all 100 held the lane runs without the variables and logs one line. Only a stopped lane still in its teardown fails (finding above).
- [T6] No remote, no commits, https/ssh/`git@` remotes, a clone of another checkout's folder, two repos with one folder name, a worktree and a clone: read `repo_identity` and `normal_url`. All behave as specified; an `ssh://host:22` form keeps its port, which matters only for a repo with no commits.
- [T7] Old per-folder file from this repo or another of the same folder name: the migration runs only in `plan_durations`, under the lock, once, and renames the file either way; `save_durations` never migrates, and a file whose identity differs is ignored.
- [T8] Two checkouts' runs finishing together: `save_durations` reads, merges and writes under one flock on `durations/.lock`, with a per-pid temp file and an atomic replace, so both runs' timings are kept.
- [T9] A worker with no docker CLI at all: `docker_env` prints `no Docker engine here (no docker CLI)` and the refresh records it as `docker_why`. A docker CLI with no engine and a dangling `/var/run/docker.sock` link reads as "socket … missing", which names the context. The stale-socket case is the finding above.
- Supporting: `fleet doctor` and `fleet preflight --docker` both read `docker_why` through `place.docker_reason`, and preflight calls the same `lane docker-check` as the probe, so they cannot contradict `fleet status`.

## Files written
- tests/test_red_leh_tls_context_loses_tls.py
- tests/test_red_leh_stale_socket_not_named.py
- tests/test_red_leh_stopped_lane_port_block_reused.py

All three fail now with the lines shown. I ran them outside the sandbox because it blocks the conftest's socket and temp-folder setup. The TLS test uses the real docker CLI, but only against a temp `DOCKER_CONFIG`, with commands that never reach an engine. It skips where there is no docker CLI or openssl.
