# Source: the red-breaker agent's output for lane-env-hygiene, 2026-12-23

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for lane-env-hygiene cites it.

---

I found one regression. A worker whose Docker socket answers every request with an error (HTTP 500) still has that socket handed to its lanes, and the lane log names no missing engine. The write check already reads that worker as Docker down, so a lane and `fleet status` contradict each other.

The tcp and ssh check added by fix 058c3b3 looks right: an engine that answers, refuses or hangs is handled in a plain lane, in a scoped lane, and from `lane docker-env`. The new 3 s limit does not leak into the lane or shorten the write check. My test, the fix's own test and the earlier red tests ran outside the sandbox, because the sandbox refuses to create local sockets.

## Findings
- red-socket-answering-error-trusted-as-engine: A unix-socket context whose server answers every request with HTTP 500 is still handed to the lane as `DOCKER_HOST=unix://…`, with no "no Docker engine here" line, even though the write check has already recorded `docker=0` for that worker. A user's Docker test in that lane then fails on a 500 and is never told the engine is missing. Docker Desktop's backend proxy answers this way when its engine is not running. The cause is that the unix branch of `docker_lane_env` treats any HTTP reply to `/_ping` as an engine: it calls curl without `--fail` and never looks at the status. The tcp/ssh branch the fix added, and the write check (`docker_volume`, which requires a 2xx status), both look at the engine's answer. The fix's tests only cover a socket that answers 200, a socket file with nothing listening, one that hangs, and a missing one.
  Kind: lane runner trusts a socket file as a working engine.
  Test: tests/test_red_leh_d2_socket_answers_error_trusted.py. Reproduce: `uv run --group dev pytest tests/test_red_leh_d2_socket_answers_error_trusted.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the lane names no missing engine before the command; its log: ran host=unix:///tmp/ecdezur3j/s`

## For intake, not findings
- When a tcp engine refuses with no output, the lane line ends in an empty reason (`no engine answers at \`tcp://…\`: `). This is wording only.
- A working ssh or tcp engine that takes 3 to 10 s to answer `docker volume ls` would get no endpoint in the lane, while the write check, which waits up to 10 s, reads it as up. This needs an unusually slow link or engine. It is a timing setup and I did not test it.

## Attempts that found nothing
- tcp context in a scoped lane (secrets limited to the names the job lists) with an answering engine: ad hoc run with the fix's stand-in docker and `scoped=True`. The lane got `DOCKER_HOST=tcp://127.0.0.1:1`, `DOCKER_KILL_S` did not leak into it, and no stale `DOCKER_TLS_VERIFY` was left.
- Whether the lane's new 3 s limit shortens the write check: ran `docker-check --refresh` against a hanging tcp engine after a lane run. It still gave up at 10 s and recorded `engine did not answer in 10 s`.
- Re-ran the fix's own tests and the earlier red tests (tcp, ssh, socket, stale socket): 34 passed.
- Read the new tcp/ssh branch for errexit, exit-code and subshell mistakes in bash 3.2 (the version macOS ships), the export of `DOCKER_KILL_S` before a function call, and the ssh child being killed with docker's process group. None found.

## Files written
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_leh_d2_socket_answers_error_trusted.py
