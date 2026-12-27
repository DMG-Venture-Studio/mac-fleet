# Source: detach-and-fast-tests stopped passing its proof

Recorded 2026-12-26 by the handoff. The done entry as it stood, then the failing output, verbatim.

---

## The done entry


Date: 2026-12-24

Stage: regressions

Summary: the behaviour the shipped gate of the same name proved, restored.

Proof:

    uv run --group dev pytest -q tests/test_detach.py tests/test_exec_robust.py tests/test_fleet_test.py tests/test_status.py tests/test_red_detach_any_order.py tests/test_timing_bounds.py
    sh -c 'for i in 1 2 3 4 5 6 7 8 9 10; do uv run --group dev pytest -q -p no:cacheprovider tests/test_red_detach_any_order.py "tests/test_fleet_test.py::test_fleet_test_timeout_stops_the_shards" "tests/test_status.py::test_hook_ready_injects_a_short_block_quickly" "tests/test_status.py::test_hook_says_at_most_one_line_otherwise" "tests/test_detach.py::test_wait_any_hands_back_the_earliest_finisher_even_within_one_second" "tests/test_detach.py::test_a_late_second_reconcile_leaves_the_saved_output_whole" "tests/test_detach.py::test_the_suite_end_reaper_stops_a_detached_job_left_running_here" tests/test_timing_bounds.py || exit 1; done'
    shellcheck bootstrap.sh fleet worker/lane tests/proof_detach.sh tests/proof_collect_cache.sh tests/proof_fair_placement.sh
    sh tests/proof_detach.sh
    sh tests/proof_collect_cache.sh
    sh -c './fleet test -q --remote-only --timeout 40m --wait-max 30m -- tests && ./fleet test -q --remote-only --timeout 40m --wait-max 30m -- tests'

Tried to break: 30 attempts by the red lane over 2 run(s), raw output filed as red-detach-and-fast-tests-2026-12-23, red-detach-and-fast-tests-2026-12-24; red lane cost: run 1: 18 min, 159k tokens; run 2: 8 min, 179k tokens; findings guarded by their own tests, which the suite runs, so their reproduce commands are not listed: red-wait-during-stop-partial ([T2, T5] A `fleet wait` running while `fleet stop` ends the job hands back only what was printed so far. Asked again, it gives a longer output, so the first answer was wrong and a session acts on half a log); red-stop-fetch-fails-output-lost ([T3, T5] The watcher saves a stopping job's log early, then `fleet stop`'s own last fetch gets no answer. The next `fleet wait` hands back the early part without a word and deletes the worker's copy, the only whole one); red-lost-lane-collect-clean ([T9] A worker is out of reach past the lease while its job runs on, and `fleet wait` saves a partial log once the worker is back. After the job ends, `fleet collect --clean` deletes the worker's whole log and keeps only the partial one); red-exec-json-cleans-unfetched ([T3] A blocking `fleet exec --json` whose one log fetch gets no answer still cleans the lane. It exits 0 with no warning, and the job's output no longer exists anywhere); red-test-timeout-cleans-unfetched ([T3] When `fleet test --timeout` stops its shards and the log fetch gets no answer, it still cleans the lane. The output that would show why the shard hung is lost, with no word); red-logs-empty-after-clean (`fleet logs <handle>` on a job `fleet wait` has already collected prints an empty line and exits 0, though the whole output is saved on this Mac); red-proof-interrupt-leaks-job ([T8] If `tests/proof_detach.sh` is terminated while `fleet exec --detach` is starting a job, its cleanup never stops that job. The job then holds a worker lane for up to 40 minutes. The trap runs before the new handle joins `$handles`); red-collect-race-exit-code ([T2, T9] If a `fleet wait` cleans a lane while `fleet collect --clean` on the same lane is fetching its branch, `collect` records the outcome as `collected`. Every later `fleet wait` then exits 1 for a job that succeeded, so a session is told finished work failed. `ensure_log` now refreshes the lease in place, and `collect` copies that refreshed state into `outcome`); red-part-silent-after-collect ([T9] Only part of a job's output was saved and the worker then lost the lane. The first `fleet wait` warns and names `fleet collect --clean` as the next step. After that command, `fleet wait` hands back the same part with no warning, so a session takes half a log for all of it. `ensure_log` drops the warning once the lease is `collected`, even when `log_whole` was never set); red-first-lane-never-whole ([T9] If the runner of the lane that started a worker's tmux server is killed, `fleet collect --clean` refuses to clean that lane for as long as other lanes keep the server alive. The tmux server keeps that first lane's `lane _run <id>` on its command line, so the new `pgrep` check takes the server for the dead runner); red-proof-hangup-leaks-job ([T8] Closing the terminal while `tests/proof_detach.sh` is starting a job (SIGHUP to its process group) ends the script without stopping that job. On a real worker it could then hold a lane for up to 40 minutes. The fix and its test cover only SIGINT and SIGTERM).

Plan: the plan as shipped is filed as the decision source `plan-detach-and-fast-tests-2026-12-24`.

Accepted: "Standing order of 2026-12-24 (Yes, build until exec-anywhere): the order brief the owner confirmed and the plan both say Demo by: agent, so the gate is accepted on its proofs: the red lane's record is clear and every command in the plan's Proof block passed at d57d0e382a29db6290ba1992246ce4c490fe17ac. No demo was run, and the owner did not run it."
Accepted by: Fili, through a standing order

<!-- ship-gate 1887492515-5234 -->

## The failing output

    FAIL: detach-and-fast-tests: sh -c './fleet test -q --remote-only --timeout 40m --wait-max 30m -- tests && ./fleet test -q --remote-only --timeout 40m --wait-max 30m -- tests'
        fleet: FLEET-ERROR 124 timeout: --timeout 40m passed
        fleet test: 1093 passed, 4 skipped, 1 xfailed, 858 not run in 2488.2s · 16 shards on i9a, i9b · makespan predicted 347.9s, actual 371.6s · durations: 1952 known, 4 guessed · collection cached · on the workers
        200 test(s) did not run, e.g. tests/test_fair_placement.py::test_two_runs_started_together_both_get_workers_and_neither_over_its_share
        junit: /Users/fili/.local/share/fleet/state/test-runs/1226-213202-808c.noindex/junit.xml (summary.json and shard logs in the same folder)
    
    Diagnosis at handoff 2026-12-26 (from fleet's own logs, not re-run): the fleet was shared with many other repos' runs at the time. The first of the two suite runs passed 1093 tests and left 858 not run when its 40m limit passed; its predicted length was about 6 minutes, so most of the time was probably spent waiting. No assertion failed.
