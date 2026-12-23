# Source: detach-and-fast-tests stopped passing its proof

Recorded 2026-12-23 by the handoff. The done entry as it stood, then the failing output, verbatim.

---

## The done entry


Date: 2026-12-17

Stage: regressions

Summary: the behaviour the shipped gate of the same name proved, restored.

Proof:

    uv run --group dev pytest -q tests/test_detach.py tests/test_fleet_test.py tests/test_status.py tests/test_red_detach_any_order.py tests/test_timing_bounds.py
    sh -c 'for i in 1 2 3 4 5 6 7 8 9 10; do uv run --group dev pytest -q -p no:cacheprovider tests/test_red_detach_any_order.py "tests/test_fleet_test.py::test_fleet_test_timeout_stops_the_shards" "tests/test_status.py::test_hook_ready_injects_a_short_block_quickly" "tests/test_status.py::test_hook_says_at_most_one_line_otherwise" "tests/test_detach.py::test_wait_any_hands_back_the_earliest_finisher_even_within_one_second" tests/test_timing_bounds.py || exit 1; done'
    shellcheck bootstrap.sh fleet worker/lane tests/proof_detach.sh tests/proof_collect_cache.sh tests/proof_fair_placement.sh
    sh tests/proof_detach.sh
    sh tests/proof_collect_cache.sh
    ./fleet test -q --timeout 10m --wait-max 5m -- tests
    ./fleet test -q --timeout 10m --wait-max 5m -- tests

Tried to break: 14 attempts by the red lane over 1 run(s), raw output filed as red-detach-and-fast-tests-2026-12-17-3; red lane cost: run 1: 48m, 139k tokens; findings guarded by their own tests, which the suite runs, so their reproduce commands are not listed: red-dfast-warm-up-test-on-loaded-worker (`tests/test_status.py::test_slow_status_warms_up_in_the_background_once` failed the whole-suite proof on i9a. Two whole-suite `fleet test` runs were sharing the workers. The test assumes the fake `fleet` writes its first line before the 1.0 s cut-off kills it, and on a loaded worker it does not. This is the same class this gate set out to remove, so the stop-check suite can still go red under load); red-dfast-default-cutoff-unchecked (every hook test now sets `FLEET_HOOK_TIMEOUT` itself, so nothing checks the hook's own 1.5 s default. A hook whose default is 60 s, which would hold every session start for a minute behind a slow `fleet`, passes the whole suite); red-dfast-timing-check-two-readings (`tests/test_timing_bounds.py` does not refuse `started = time.monotonic(); ...; ended = time.monotonic(); assert ended - started < 1.5`. So a later test can bring the load-sensitive bound straight back); red-dfast-timing-check-imported-clock (`tests/test_timing_bounds.py` only spots a clock written as `time.<clock>()`. The same bound after `from time import monotonic` passes the check).

Plan: the plan as shipped is filed as the decision source `plan-detach-and-fast-tests-2026-12-17-2`.

Accepted: "Standing order of 2026-12-17 (Yes, build until exec-anywhere): the order brief the owner confirmed and the plan both say Demo by: agent, so the gate is accepted on its proofs: the red lane's record is clear and every command in the plan's Proof block passed at 945e0b246827cf820d812759722960d938aa3eda. No demo was run, and the owner did not run it."
Accepted by: Fili, through a standing order

Taken: snapshot-untracked-venv-symlink: "in lane-env-hygiene, have the snapshot leave out an untracked symlink that points outside the repository, with one stderr line naming it, because such a link can never resolve on a worker; this gate fixes only this repository's .gitignore." Taken on its recommendation under the standing order of 2026-12-17; not answered by the owner, who may overrule it through /serial-build:intake.

<!-- ship-gate 779103735-3427 -->

## The failing output

    FAIL: detach-and-fast-tests: sh tests/proof_detach.sh
        FAIL: fleet exec --detach failed: fleet: dispatch failed: lane 1223-73cc already exists
        fleet: FLEET-ERROR 125 dispatch_error: lane 1223-73cc already exists
    FAIL: detach-and-fast-tests: ./fleet test -q --timeout 10m --wait-max 5m -- tests
        fleet test: 1 failed, 1085 passed, 3 skipped, 1 xfailed in 181.0s · 16 shards on i9a · makespan predicted 75.0s, actual 106.5s · collection cached · on the workers
        FAILED tests/test_worker_setup.py::test_fleet_up_report_and_doctor_show_setup_results (tests/test_worker_setup.py:123)
          KeyError: 'cpu'
        junit: /Users/fili/.local/share/fleet/state/test-runs/1223-125506-7ead.noindex/junit.xml (summary.json and shard logs in the same folder)
        rerun only the failures: fleet test --rerun-failed
    FAIL: detach-and-fast-tests: ./fleet test -q --timeout 10m --wait-max 5m -- tests (ran once for detach-and-fast-tests, not run again; its output is above)
    Seen by the handoff: (1) proof_detach: the new lane id 1223-73cc was already taken by a lane from 12:31 the same day; lanes.new_id() is 4 random hex digits and fleet exec does not retry, same code on main. (2) The suite failure: tests/test_worker_setup.py passes alone; in shard 8 it read a host record with no specs.cpu, apparently left by another test (test_status, test_board and test_init_audit_doctor write such records).
