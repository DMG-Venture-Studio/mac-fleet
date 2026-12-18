# Source: the red-breaker agent's output for driver-load-guard, 2026-12-18

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for driver-load-guard cites it.

---

I found one regression: the fix in commit aac578d makes a `fleet test` retry get refused because of the run that came before it in the same process.

## Findings
- red-dlg2-stale-retry-counts-own-finished-run: [T10] When `fleet test` finds its cached test list is stale, it stops its first try and runs again in the same process. That retry is now counted against the first try's record for all 8 cores, so the run exits 120 `main_mac_busy` and never runs. This happens on 8 cores at a load of 5.0 (limit 12.0), a load at which the first try and any other caller are let through.
  Kind: a process's own finished local runs keep counting in its next load check.
  Test: tests/test_red_dlg2_stale_retry_counts_own_finished_run.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg2_stale_retry_counts_own_finished_run.py -q -p no:cacheprovider`.
  Seen: `fleet: FLEET-ERROR 120 main_mac_busy: load 13.0 on 8 cores is over 12.0; --here runs it here now` (it comes right after `the cached collection is dropped. Collecting afresh and running once more`).

  Why it happens: the first try goes to this Mac and is admitted for every core. That writes 8 threads into this process's record in `local-jobs/`. The first try's shards are then stopped, but the record stays. The retry is admitted through the same check, which since aac578d counts this process's own record, so it reads 5.0 + 8 = 13.0.

  It is a regression: I put back the pre-fix `fleet_lib/local.py` (from 3104b9f) in a scratch copy and the same test passes. The test asserts the correct behaviour (the retry runs and exits 1 for the suite's one failing test), so it would pass under a fix that drops the stopped try's record.

## For intake, not findings
- To run `uv` in this sandbox I had to set `UV_CACHE_DIR` to a folder under `$TMPDIR`, because `~/.cache/uv` is not writable here. This is about the environment, not the gate.

## Attempts that found nothing
- [T10] Starting two runs here from one process through each pair of entry points (load check called directly, and a test shard falling back here): checked against the fix's enumerating test. Each second check counts the first, so nothing new.
- A detached job started here (`fleet exec --detach`, no workers): the record is checked, written, then passed to the wrapper process by `hand_over_local_run`. Read `detach.start_local` and `_spawn_wrapper`. No double count, and nothing left under the caller's pid.
- The background process that waits for a detached job's lane, then goes local: it is admitted under its own pid and passes the record to the wrapper. Read `detach.placer`. Nothing found.
- Could `fleet exec` check the load twice for the same run, so it would now refuse itself? Read `_blocking`. `fall_back` checks once and then calls `here(checked=True)`, `here()` called directly checks once, and `--here` skips the check. Nothing found.
- `fleet test` with the whole run here: `go_local` checks once and `_start_here` skips the check when `self.local` is set. Nothing found.
- The pre-check for `--detach` in `busy_refusal`: it runs before this process has any record, so the change does not affect it. Nothing found.

## Files written
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_dlg2_stale_retry_counts_own_finished_run.py
