# Source: the red-breaker agent's output for driver-load-guard, 2026-12-18

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for driver-load-guard cites it.

---

I found one regression. When `fleet test` falls back to this Mac shard by shard, each shard's load check leaves out the shards its own run has just started here, so a busy Mac still takes every shard.

## Findings
- red-dlg-own-shards-not-counted: [T10] Commit d457af3 makes each shard that falls back here ask the load check for itself, but that check leaves out the shards its own run has just started. The fallback covers held shards and shards whose worker refused the hand-off. With the load at 11.5 on 8 cores (limit 12.0) and `--wait-max 0`, both held shards start here on the same reading. Once the first one has started, any other caller would be told the Mac is over its limit. So a busy main Mac still takes the whole suite, one shard at a time.
  Kind: a process's own recent local runs are left out of its next load check.
  Test: tests/test_red_dlg_own_shards_not_counted.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg_own_shards_not_counted.py -q -p no:cacheprovider`.
  Seen: `AssertionError: 2 shards started here on a Mac over its limit after the first ... assert 2 <= 1`.
  Cause: `local.recent_local_threads()` skips records whose `pid == os.getpid()`. `record_local_run` now adds each shard to that same process record, so other processes count it but the run's own next `_admit_here` never sees it.

## For intake, not findings
- If `fleet.toml` has a value of the wrong type, for example `[lanes] reserve_gb = [1]` or `lanes = 3`, `config.load` raises TypeError or AttributeError instead of ValueError. `fleet status` and `--can-start` then crash with a traceback, and `--can-start` exits 1, which reads as "no". `fleet exec` crashes on the same file, so the answer is not looser than what the runs do. It only needs a hand-mangled config, and the problem is how the error is worded.
- When a stop signal reaches the waiting job's placer after `lanes.lock()` has set its depth counter but before the file lock is actually held, the stop handler skips the lock and runs `lanes.release()` without it. Hitting this needs signal timing to the microsecond, and the process exits at once anyway. No test written.

## Attempts that found nothing
- [T8] Re-entrant lane lock: checked nesting depth, the threads `fleet test` uses to start shards (each thread opens its own file, so they still exclude each other), and the stop handler, which ends the process with `os._exit` before the interrupted code can overwrite the lease. Nothing reproduced.
- [T2] Moving the detached job's load record to its wrapper: covered the normal path, the waiting-job placer path (it moves the placer's record to the wrapper) and `--here` (no record, nothing to move). A wrapper record keeps the start time the check admitted it at. Nothing wrong found.
- [T2] One process's records adding up: read `record_local_run`. Each new shard resets the start time on the combined record, so earlier shards are counted longer than 60 s. That errs on the safe side, so it is not a finding.
- [T1] `--can-start` against config errors: read `load_unwritten` for a first run (no fleet.toml yet), checkout mode with no fleet.toml, and `FLEET_CONFIG`. In each case it reads and refuses the same file `config.load` does.
- [T9] Old folder names: `remove_noindexed` is used at both places the detached job's checkout is removed. `cache_file` removes the old collect-cache folder. The only other folders named with `.noindex` are temporary folders, which delete themselves. Old `test-runs/<id>` folders stay, but no test-run folder is ever pruned under either name, so the fix made nothing worse.
- [T10] Whole run falling back here: `go_local` admits the run once and then skips the per-shard checks. Read it, no gap there.

## Files written
- /tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/test_red_dlg_own_shards_not_counted.py
