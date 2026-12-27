# Source: lane-env-hygiene stopped passing its proof

Recorded 2026-12-26 by the handoff. The done entry as it stood, then the failing output, verbatim.

---

## The done entry


Date: 2026-12-23

Stage: turbo

Summary: three fixes to what a test lane sees.

Proof:

    uv run --group dev pytest -q tests/test_lane_env.py tests/test_status.py tests/test_fleet_test.py
    shellcheck bootstrap.sh fleet worker/lane tests/proof_detach.sh tests/proof_collect_cache.sh tests/proof_fair_placement.sh tests/proof_lane_env.sh
    sh tests/proof_lane_env.sh
    ./fleet test -q --timeout 10m --wait-max 5m -- tests

Manual: in the stage demo, on a worker that moved to OrbStack, run a real repository's Docker tests through `fleet test` and see them pass in lanes; then stop OrbStack on one worker and see `fleet status` show Docker down with the reason and `fleet test --docker` place no shard there.

Tried to break: 24 attempts by the red lane over 3 run(s), raw output filed as red-lane-env-hygiene-2026-12-23, red-lane-env-hygiene-2026-12-23-2, red-lane-env-hygiene-2026-12-23-3; red lane cost: run 1: 5m43s, 160k tokens; run 2: 3m28s, 118k tokens; run 3: 3m19s, 62k tokens; findings guarded by their own tests, which the suite runs, so their reproduce commands are not listed: red-tls-context-loses-tls ([T3] On a worker whose active Docker context is a TLS tcp context, the lane exports `DOCKER_HOST=tcp://…` with no `DOCKER_TLS_VERIFY` or `DOCKER_CERT_PATH`. Once `DOCKER_HOST` is set, the docker CLI and client libraries stop using the context and dial the engine without TLS. So `docker` in a lane, which worked through the context before this gate, now fails, and the write check (`DOCKER_HOST="$ep" docker volume create`) can read a working engine as down); red-stale-socket-not-named ([T1, T9] When a context's socket file is still there but no engine listens on it (an engine that crashed or quit without removing its socket), the write check already reads `docker=0`. The lane runner still decides by the socket file alone: it exports `DOCKER_HOST` at the dead socket and logs nothing. A Docker test in that lane then fails connecting to a socket path, and the lane never names the missing engine. That breaks the acceptance's "a Docker context with no engine behind it … the lane runner naming the missing engine", and it is exactly what the owner's break step says must not happen); red-stopped-lane-port-block-reused ([T5] `fleet stop`, or a cancelled `fleet test`, writes `state=stopped` first and then gives `.fleet/lane-post.sh` up to two minutes to tear down, with the containers still bound to the lane's ports. `port_acquire` counts a lane as holding its block only while it is `running` or `starting`, and judges that by state alone. So the next lane on that worker gets the same block while the stopped lane's session is alive and its containers still listen there: two lanes share one port block, and a rerun right after a cancel hits "port already allocated"); red-tcp-context-no-engine-not-named (When the worker's active Docker context is a tcp context with nothing listening, the lane runner still exports `DOCKER_HOST=tcp://…` and logs nothing, even though the write check already reads that worker as `docker=0`. A Docker test in that lane fails on a refused connection, and the lane never says the engine is missing. The new ping check in `docker_lane_env` runs only for `unix://` endpoints; tcp and ssh ones are trusted as they stand, and the fix's enumerating test covers only unix-socket modes); red-socket-answering-error-trusted-as-engine (A unix-socket context whose server answers every request with HTTP 500 is still handed to the lane as `DOCKER_HOST=unix://…`, with no "no Docker engine here" line, even though the write check has already recorded `docker=0` for that worker. A user's Docker test in that lane then fails on a 500 and is never told the engine is missing. Docker Desktop's backend proxy answers this way when its engine is not running. The cause is that the unix branch of `docker_lane_env` treats any HTTP reply to `/_ping` as an engine: it calls curl without `--fail` and never looks at the status. The tcp/ssh branch the fix added, and the write check (`docker_volume`, which requires a 2xx status), both look at the engine's answer. The fix's tests only cover a socket that answers 200, a socket file with nothing listening, one that hangs, and a missing one).

Plan: the plan as shipped is filed as the decision source `plan-lane-env-hygiene-2026-12-23`.

Accepted: "Standing order of 2026-12-23 (Yes, build until exec-anywhere): the order brief the owner confirmed and the plan both say Demo by: agent, so the gate is accepted on its proofs: the red lane's record is clear and every command in the plan's Proof block passed at b1b6b282c3e26828505c632e68085868e301a15c. No demo was run, and the owner did not run it."
Accepted by: Fili, through a standing order

Taken: docker-down-keeps-plain-shards: "refuse only jobs and shards that need Docker (needs.docker, --docker, a repository's test_needs); a suite with no Docker tests would otherwise lose a worker for nothing. Cost: a repository whose suite dials Docker without declaring test_needs = {docker = true} can still get a shard there and fail, as it can today on a worker with no Docker; fleet doctor's warning names the declaration." Taken on its recommendation under the standing order of 2026-12-23; not answered by the owner, who may overrule it through /serial-build:intake.
Taken: here-shards-port-ranges: "leave them out of this gate, which is about lanes; the fleet-offload skill tells callers a missing FLEET_PORT_BASE means "pick your own ports"." Taken on its recommendation under the standing order of 2026-12-23; not answered by the owner, who may overrule it through /serial-build:intake.
Taken: port-block-size: "keep it; a worker holds at most 8 lanes today; more can come from a later [repos.<repo>] setting." Taken on its recommendation under the standing order of 2026-12-23; not answered by the owner, who may overrule it through /serial-build:intake.

<!-- ship-gate 467746737-5937 -->

## The failing output

    FAIL: lane-env-hygiene: ./fleet test -q --timeout 10m --wait-max 5m -- tests (ran once for fair-test-placement, not run again; its output is above)
    
    Output of that one run:
    FAIL: fair-test-placement: ./fleet test -q --timeout 10m --wait-max 5m -- tests
        fleet: waiting for a lane (i9a: 0 of 16 CPU threads free, job needs 1; i9b: 0 of 16 CPU threads free, job needs 1)
        fleet: FLEET-ERROR 124 timeout: --timeout 10m passed
        fleet test: 245 passed, 1711 not run in 677.3s · 16 shards on i9b · makespan predicted 350.9s, actual 304.7s · durations: 1952 known, 4 guessed · collection cached · on the workers
        200 test(s) did not run, e.g. tests/test_red_dfast_default_cutoff_unchecked.py::test_the_suite_notices_a_session_start_script_whose_default_cut_off_is_a_minute
        junit: /Users/fili/.local/share/fleet/state/test-runs/1226-204323-891e.noindex/junit.xml (summary.json and shard logs in the same folder)
    
    Diagnosis at handoff 2026-12-26 (from fleet's own logs, not re-run): the fleet was shared with many other repos' runs at the time. Same timed-out suite run as fair-test-placement. No assertion failed.
