# Source: the red-breaker agent's output for driver-load-guard, 2026-12-18

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for driver-load-guard cites it.

---

I found five failures in this gate, each with a failing test. The most serious is that stopping a waiting detached job can leave its background process hung for good, holding the lock every `fleet` command waits on. Each test fails at the gate commit; one control run showed the hang goes away when the stop lands outside the lock. I ran the tests with the uv cache under `$TMPDIR` and `--offline`, and turned the sandbox off for the tests that need tmux, because the sandbox blocks creating tmux's socket.

## Findings
- red-dlg-stop-placer-deadlock: [T8] `fleet stop` on a detached job that is waiting for this Mac's load can make that job's placer hang forever: its stop handler calls `lanes.release()`, which tries to take the lane lock the placer already holds while it reads the load or places the job. The handle then stays "waiting" for good, and the held lock stops every `fleet exec`, `fleet test` and `fleet lanes` on this Mac.
  Kind: a signal handler takes the lane lock its own process may already hold.
  Test: tests/test_red_dlg_stop_placer_deadlock.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg_stop_placer_deadlock.py -q -p no:cacheprovider`.
  Seen: `AssertionError: fleet wait after fleet stop: rc=124; fleet: red-dlg-stop waiting for a lane (this Mac is busy (load 14.0 on 8 cores is over 12.0)...`. The test makes the load read inside the lock take 2 s, using a `sitecustomize.py` it writes in its own temp folder; no file in `fleet_lib` changes. With the slow read turned off, the same test passes in about 1 s.
- red-dlg-detached-runs-not-counted: [T2, T10] Two `fleet exec --detach` runs that fall back to this Mac one after the other do not count each other. The first run's record is written under the process id of the `fleet exec` that admitted it, and that process exits as soon as it prints the handle, so the next caller drops the record as belonging to a dead process. The second job starts on a Mac the first already pushed over the limit. The placer path, where a queued detached job starts here, writes its record the same way.
  Kind: a local run's load record is tied to a process that exits before the run does.
  Test: tests/test_red_dlg_detached_runs_not_counted.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg_detached_runs_not_counted.py -q -p no:cacheprovider`.
  Seen: `second detached job started on a Mac the first already filled (rc=0, out='second\n', ...)`. The setup is load 5.0 on 8 cores, `--cpus 8` and `--wait-max 0`, so 5.0 plus the first job's 8 threads is 13.0, over the 12.0 limit.
- red-dlg-test-shard-here-skips-load-check: [T10] When a worker refuses a shard's hand-off, `fleet test` starts that shard on this Mac without checking the load. With the load at 14.0 on 8 cores and `--wait-max 0`, the suite still runs a shard here, so fleet does run a suite on a busy main Mac. `Run._start_held`, which runs held shards here when no worker can take them, has the same gap.
  Kind: a local fallback path that skips the load check.
  Test: tests/test_red_dlg_test_shard_here_skips_load_check.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg_test_shard_here_skips_load_check.py -q -p no:cacheprovider`.
  Seen: `shards ran on a busy main Mac (rc=1): [...]; fleet: shard 2 runs here: hand-off to w2 failed (...)`.
- red-dlg-can-start-bad-limit: [T1] With `load_max_per_core` set to 0, -1 or text, `fleet status --can-start` quietly uses 1.5, says "safe to start ... yes" and exits 0. `fleet exec` refuses the same file as a config error (exit 125), so a script gets "yes" from a limit nobody set.
  Kind: the status check reads the load limit more loosely than the runs it speaks for.
  Test: tests/test_red_dlg_can_start_bad_limit.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg_can_start_bad_limit.py -q -p no:cacheprovider`.
  Seen: `--can-start said yes with load_max_per_core = 0: 'this Mac: load 1.0 on 8 cores (0.12 per core, limit 1.5): safe to start another local driver or stack: yes'`.
- red-dlg-old-detached-tree-left: [T9] A detached job that started on this Mac before the upgrade has its checkout in `detached/<handle>/tree`. `fleet wait` now removes only `tree.noindex`, so after it collects the job a full copy of the repository stays on disk, and no later command removes it.
  Kind: the rename to `.noindex` leaves the old-name folders behind.
  Test: tests/test_red_dlg_old_detached_tree_left.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg_old_detached_tree_left.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the pre-upgrade job's checkout is still on disk after fleet wait collected it`.

## For intake, not findings
- [T10] The yes/no answer is wrong exactly at the limit for some limit and core-count pairs, because `threshold * cpus` rounds down in floating point. For example, a limit of 1.2 on 12 cores with load 14.4 prints "no: load 14.4 is over 14.4". The real kernel load is a multiple of 1/2048, so it can never land exactly on these limits; only a faked load (`FLEET_TEST_LOAD`) can, which is how a demo would test the boundary.
- `fleet status` and its lane figure only see a rebooted worker's threads as free after some probe runs; status's own background refresh starts only when the last probe is over 10 minutes old.
- `fleet stop` on a local or waiting handle in the moment before its process id is written to the record falls through to `lanes.stop`, which fails with "no lane". The window is milliseconds; I did not reproduce it.
- A SIGTERM to a placer that is in the middle of a dispatch, after the worker accepted the start, writes "stopped" while the lane keeps running on the worker. This is a race I could not pin down in a test.
- `local-jobs/<pid>.json` records are never removed (they are bounded by process-id reuse).

## Attempts that found nothing
- [T1] Unreadable load (NaN, negative, text, an OS error): `--can-start` gave exit 2 and a line saying the run goes ahead; `fleet exec` with a limit of `"x"` refused as a config error (exit 125).
- [T2] Two callers reading the lane figure in the same second: it is a reading, not a reservation; placement and reservation happen under one lock, so a caller that ignores the figure still cannot over-commit a worker.
- [T3, T5] Read `reconcile_probe`: the worker-clock shift (`ts - driver_ts`) and the 2 s plus round-trip margin keep live lanes, and only lanes listed before the probe's SSH call are judged, so a lane still reserved or dispatched during the probe is never dropped. A worker clock minutes off shifts both sides equally. A lane's start time is taken after a successful hand-off, so it cannot fall before the boot.
- [T4] An unreadable boot time parses to `None`; only the "lane missing on host" check runs, and placement goes on.
- [T6] Ran `exec --detach --remote-only --wait-max 0` on a full fleet: exit 120 and no handle. `exec --detach --here` on a busy Mac with a full fleet: started at once and finished with exit 0. The existing tests cover `--wait-max 0` and a lane freeing the second the wait begins, attached.
- [T7] Ran an attached exec on a busy Mac whose only worker went from full to unreachable: exit 120, nothing run. Two queued callers share the reservation lock, and a caller that loses keeps waiting rather than running here.
- [T8] A placer killed with SIGKILL reads as lost, and its reservation is dropped because its process is dead. This is apart from the hang in the findings above.
- [T9] Old records in `test-runs/active/` are still read by `fairshare.records()`; an old record without `wrapper_pid` is still collected by its lock and exit-code file.
- [T10] Read every path that runs here in `_blocking`: `fall_back`, `here()` and `d.host == "local"` all go through `busy_refusal`, attached and detached. The one exception is `--here`, which skips the check by design.

## Files written
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_dlg_stop_placer_deadlock.py
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_dlg_detached_runs_not_counted.py
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_dlg_test_shard_here_skips_load_check.py
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_dlg_can_start_bad_limit.py
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_dlg_old_detached_tree_left.py
