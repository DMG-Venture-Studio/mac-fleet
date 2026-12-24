# Source: the red-breaker agent's output for lane-env-hygiene, 2026-12-23

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for lane-env-hygiene cites it.

---

I found one regression: a Docker context with no engine behind it still goes unnamed when the context is tcp. The socket-file fix only covers unix sockets, so the acceptance's "the lane runner naming the missing engine" is still false for that case.

## Findings
- red-tcp-context-no-engine-not-named: When the worker's active Docker context is a tcp context with nothing listening, the lane runner still exports `DOCKER_HOST=tcp://…` and logs nothing, even though the write check already reads that worker as `docker=0`. A Docker test in that lane fails on a refused connection, and the lane never says the engine is missing. The new ping check in `docker_lane_env` runs only for `unix://` endpoints; tcp and ssh ones are trusted as they stand, and the fix's enumerating test covers only unix-socket modes.
  Kind: lane runner trusts a socket file as a working engine.
  Test: tests/test_red_leh_tcp_context_no_engine_not_named.py. Reproduce: `uv run --group dev pytest tests/test_red_leh_tcp_context_no_engine_not_named.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the lane names no missing engine before the command (it was handed tcp://127.0.0.1:65477); its log: ran host=tcp://127.0.0.1:65477`

## For intake, not findings
- `tmux has-session -t lane-<id>` matches by prefix. I confirmed it on a private tmux server: `has-session -t lane-0101-ab12-1` succeeds when only `lane-0101-ab12-10` exists. A test run names its shards `<id>-1` … `<id>-10`. Since 2ee3d09, `lane_active` trusts `session_alive` whatever the lane's state says. So a finished shard `<id>-1` counts as active while `<id>-10` runs on the same worker, and its warm slot (and any port block left after a kill) stays held. The only effect I found is a cold worktree instead of a reused slot, so no wrong answer. Outside the delta, the same prefix match lets `cmd_stop <id>-1` end with `tmux kill-session -t lane-<id>-1`, which would kill shard `<id>-10`'s session. That code was not touched by these fixes; it is worth its own look.
- `docker_lane_env` gives a unix-socket engine 3 s to answer `/_ping`. A working engine that is slow to wake (for example Docker Desktop leaving Resource Saver) leaves the lane with no `DOCKER_HOST` and falls back to the default socket. Whether 3 s is the right bound is a design choice; I wrote no test.
- A context with `skip-tls-verify=true` and no CA or certificates exports only `DOCKER_TLS=1`. The docker CLI reads that variable, but client libraries (docker-py, the Go client's `FromEnv`) do not, so they would dial without TLS. It needs a remote engine on TLS that does not check client certificates. I wrote no test because no set of environment variables fixes this cleanly for those libraries.
- On a no-engine lane, `docker_apply` is not called, so a `DOCKER_HOST` or `DOCKER_TLS_VERIFY` left in the tmux server's environment stays in the lane. This was the same before the fixes, and the lane does name the missing engine there.

## Attempts that found nothing
- TLS fix (8492599): I read `docker_env` and `docker_apply` for the verified-with-certs, CA-only, skip-verify and ssh cases, and for clearing leftover variables. Each exports what the docker CLI and the Go and Python clients read; the builder's TLS_CASES cover them, and the reproduction passes.
- Socket check (402bb84): socket answers, file only, hangs, missing. In each, the lane gets the socket only when something answers, and otherwise logs a named reason.
- Write check through `docker_volume` and `docker_endpoint` after the multi-line `docker_env` change: the endpoint parse takes the first line only, and `docker_fresh` still compares by endpoint. Nothing found.
- Port block held while a stopped lane's session lives (2ee3d09): I traced `cmd_run`. The block is released only after `lane-post.sh` and after a stop interrupt, and `cmd_stop` waits for the teardown. I found no state where another lane takes the block while the session is alive.
- Slot holding under the new `lane_active`: a dead session in state done, failed or stopped frees the slot; starting with no session for under 10 minutes still holds it. Matches the intent, apart from the prefix match noted above.

## Files written
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_leh_tcp_context_no_engine_not_named.py

The test must run outside the sandbox, because the sandbox blocks the Unix socket that `tests/conftest.py` binds at import, so every test there fails the same way. You can change that with `/sandbox`.
