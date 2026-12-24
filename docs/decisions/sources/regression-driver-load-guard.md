# Source: driver-load-guard stopped passing its proof

Recorded 2026-12-23 by the handoff. The done entry as it stood, then the failing output, verbatim.

---

## The done entry


Date: 2026-12-23

Stage: turbo

Summary: a figure callers can size by, and a main Mac that fleet never overloads.

Proof:

    uv run --group dev pytest -q tests/test_load_guard.py tests/test_exec_queue.py tests/test_stale_lanes.py tests/test_detach.py tests/test_status.py
    shellcheck bootstrap.sh fleet worker/lane tests/proof_detach.sh tests/proof_collect_cache.sh tests/proof_fair_placement.sh tests/proof_load_guard.sh tests/proof_exec_queue.sh tests/proof_stale_lanes.sh
    sh tests/proof_load_guard.sh
    sh tests/proof_exec_queue.sh
    sh tests/proof_stale_lanes.sh
    sh tests/proof_detach.sh
    sh tests/proof_fair_placement.sh
    ./fleet test -q --timeout 10m --wait-max 5m -- tests

Manual: in the stage demo, restart a worker holding lanes; once it answers, `fleet status` shows its threads free, old lanes lost, and a `fleet exec` goes to it.

Tried to break: 28 attempts by the red lane over 3 run(s), raw output filed as red-driver-load-guard-2026-12-18, red-driver-load-guard-2026-12-18-2, red-driver-load-guard-2026-12-18-3; red lane cost: run 1: 7m41s, 180.7k tokens; run 2: 3m 37s, 66.8k tokens; run 3: 2m 13s, 72.3k tokens; findings guarded by their own tests, which the suite runs, so their reproduce commands are not listed: red-dlg-stop-placer-deadlock ([T8] `fleet stop` on a detached job that is waiting for this Mac's load can make that job's placer hang forever: its stop handler calls `lanes.release()`, which tries to take the lane lock the placer already holds while it reads the load or places the job. The handle then stays "waiting" for good, and the held lock stops every `fleet exec`, `fleet test` and `fleet lanes` on this Mac); red-dlg-detached-runs-not-counted ([T2, T10] Two `fleet exec --detach` runs that fall back to this Mac one after the other do not count each other. The first run's record is written under the process id of the `fleet exec` that admitted it, and that process exits as soon as it prints the handle, so the next caller drops the record as belonging to a dead process. The second job starts on a Mac the first already pushed over the limit. The placer path, where a queued detached job starts here, writes its record the same way); red-dlg-test-shard-here-skips-load-check ([T10] When a worker refuses a shard's hand-off, `fleet test` starts that shard on this Mac without checking the load. With the load at 14.0 on 8 cores and `--wait-max 0`, the suite still runs a shard here, so fleet does run a suite on a busy main Mac. `Run._start_held`, which runs held shards here when no worker can take them, has the same gap); red-dlg-can-start-bad-limit ([T1] With `load_max_per_core` set to 0, -1 or text, `fleet status --can-start` quietly uses 1.5, says "safe to start ... yes" and exits 0. `fleet exec` refuses the same file as a config error (exit 125), so a script gets "yes" from a limit nobody set); red-dlg-old-detached-tree-left ([T9] A detached job that started on this Mac before the upgrade has its checkout in `detached/<handle>/tree`. `fleet wait` now removes only `tree.noindex`, so after it collects the job a full copy of the repository stays on disk, and no later command removes it); red-dlg-own-shards-not-counted ([T10] Commit d457af3 makes each shard that falls back here ask the load check for itself, but that check leaves out the shards its own run has just started. The fallback covers held shards and shards whose worker refused the hand-off. With the load at 11.5 on 8 cores (limit 12.0) and `--wait-max 0`, both held shards start here on the same reading. Once the first one has started, any other caller would be told the Mac is over its limit. So a busy main Mac still takes the whole suite, one shard at a time); red-dlg2-stale-retry-counts-own-finished-run ([T10] When `fleet test` finds its cached test list is stale, it stops its first try and runs again in the same process. That retry is now counted against the first try's record for all 8 cores, so the run exits 120 `main_mac_busy` and never runs. This happens on 8 cores at a load of 5.0 (limit 12.0), a load at which the first try and any other caller are let through).

Plan: the plan as shipped is filed as the decision source `plan-driver-load-guard-2026-12-23`.

Accepted: "Standing order of 2026-12-23 (Yes, build until exec-anywhere): the order brief the owner confirmed and the plan both say Demo by: agent, so the gate is accepted on its proofs: the red lane's record is clear and every command in the plan's Proof block passed at 4dccbd14149fa75b7a3bcd771e2ed575bdcac12b. No demo was run, and the owner did not run it."
Accepted by: Fili, through a standing order

<!-- ship-gate 1153322922-4655 -->

## The failing output

    Proofs 'uv run --group dev pytest -q tests/test_load_guard.py ... tests/test_detach.py tests/test_status.py' (1 failed, 375 passed) and 'sh tests/proof_detach.sh' failed, the same two failures as detach-and-fast-tests; driver-load-guard's own proofs (load guard, exec queue, stale lanes) passed. Intermittent, seen on the main Mac at load up to 55 on 8 cores; lane-env-hygiene changed none of the files involved. (1) tests/test_detach.py::test_the_suite_end_reaper_stops_a_detached_job_left_running_here: a detached zsh job survives reap() (assert ['... /bin/zsh -lc ... detached/leaked/tree.noindex ...'] == []), 1 failed in the proof run, passes alone and in most whole-file runs. (2) sh tests/proof_detach.sh: 'FAIL: short again: want short/0, got '\'''\''/0' in the proof run, 'FAIL: first: want short/0, got '\''long'\''/0' on a rerun; fleet exec --detach took 8 to 13 s per job under load, so the jobs did not start together.
