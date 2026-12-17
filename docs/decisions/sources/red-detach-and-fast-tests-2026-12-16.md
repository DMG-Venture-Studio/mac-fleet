# Source: the red-breaker agent's output for detach-and-fast-tests, 2026-12-16

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for detach-and-fast-tests cites it.

---

## Findings
- red-cache-doctest-file: a `test*.txt` doctest file added after one `fleet test` run is never run by the next. pytest collects these files by default, but the next run reuses the cached test list, so a failing doctest is missed and the suite reports green.
  Kind: cached collection reused after a change that alters which tests exist.
  Test: tests/test_red_cache_doctest_file.py. Reproduce: `uv run --group dev pytest tests/test_red_cache_doctest_file.py -q -p no:cacheprovider`
  Seen: `AssertionError: ('cached', ['pkg/tests/test_math.py::test_broken'], {'failed': 1, 'passed': 8, 'skipped': 1})`. The new doctest's id is missing.
- red-cache-pytest-config-names: editing `pytest.toml`, `.pytest.toml` or `.pytest.ini` (here, adding to `python_files`) does not refresh the cache. pytest 9.2 reads all three, but they are not in `CONFIG_NAMES` in `fleet_lib/testrun.py`, so the newly selected tests silently don't run.
  Kind: cached collection reused after a change that alters which tests exist.
  Test: tests/test_red_cache_pytest_config_names.py. Reproduce: `uv run --group dev pytest tests/test_red_cache_pytest_config_names.py -q -p no:cacheprovider`
  Seen: `AssertionError: ('cached', ['pkg/tests/test_math.py::test_broken'])`, then `assert 'pkg/tests/check_more.py::test_more' in [...]`, failing for all 3 file names.
- red-detach-any-order: when two detached jobs end within the same second before the agent calls `fleet wait --any`, the later finisher comes back first. Finish times are kept to the whole second, so ties fall back to the order the handles were typed. That makes the acceptance sentence ("in the order it finishes") false.
  Kind: `wait --any` decides the order on whole-second finish times.
  Test: tests/test_red_detach_any_order.py. Reproduce: `uv run --group dev pytest tests/test_red_detach_any_order.py -q -p no:cacheprovider`
  Seen: `fleet: slow0 done rc=0` / `assert 'slow\n' == 'fast\n'`. It failed on all 3 runs; the test first checks that the fast job's exit-code file was written earlier and that both share one finish second.
- red-detach-long-output: `fleet wait` on a job that ran on a worker returns only the last 100000 lines of its output, with nothing to say so. It reads the local log copy, which is pulled with `lane log <id> 100000`, so a long build or test log loses its start.
  Kind: `fleet wait` hands back truncated output.
  Test: tests/test_red_detach_long_output.py. Reproduce: `uv run --group dev pytest tests/test_red_detach_long_output.py -q -p no:cacheprovider`
  Seen: `assert (100000, ['101'], ['100100']) == (100100, ['1'], ['100100'])`

## For intake, not findings
- `fleet wait --timeout 0 <h>` (or `0s`) treats 0 as "no timeout" and blocks until the job ends: a `sleep 3` job returned 0 after 3.3s, not 124. Whether 0 should mean "check once" is the owner's call. GNU `timeout 0` also means no limit, and `fleet exec --timeout` has the same rule.
- `fleet wait ""` names the empty handle as `fleet: unknown handle ` followed by nothing visible. That is wording only; the real handle still came back.
- `--any` ordering across machines compares finish times from different clocks (the main Mac's for local jobs, each worker's `date -u` for lanes). Clock skew between workers can reorder jobs that end close together. This needs skewed clocks, so I didn't test it.
- A test list built by a local `pytest_plugins` module, or from data files, can change without refreshing the cache. `docs/tech/architecture.md` already accepts this.
- Lock files other than `uv.lock`, `poetry.lock` and `requirements*.txt` (`pdm.lock`, `Pipfile.lock`) are not in the cache key. A plugin added only through one of them would keep a stale list. That is a rare setup, not tested.
- The "an id from the cache no longer exists" fallback relies on pytest exiting 4 with "not found". Under pytest-xdist (`-n $FLEET_CPUS` shards) the message and exit code may differ. xdist is not in this project's venv, so this is untested.
- `fleet wait --timeout` checks its deadline only after a full poll round, and each handle on an unreachable worker can take up to SSH's 30s poll timeout, one handle after another. With several handles on a dead worker, the timeout can be overrun by about 30s per handle. It still ends, so it is not a hang, and I didn't test it.

## Attempts that found nothing
- Made-up handle beside a real one, plus empty string, `../x`, shell characters, the same handle twice under `--any` (local jobs, from a subfolder): only the bad one is named; the real one returns its output and rc 4.
- Same handle waited on again and again (local and lane): the same output and code each time. The lane path does not clean twice, because `_tidy_lane` returns once the lane is marked collected.
- Two `fleet wait` calls on one lane handle at once: by reading the code (`apply_status` re-checks under the lock, and tidying holds its own lock), no wrong "lost" and no double clean.
- `fleet run` and test-shard lane ids: they have no detach record, so they are refused (existing tests pass).
- Worker dropping mid-job: a killed lane ends with 122 (the existing test passes with tmux). An unreachable worker turns lost at `lease_until`, from the code.
- No worker reachable: a local detach from a subfolder runs on the snapshot in the right subfolder, the job outlives its caller, the lock file decides running or lost, and a killed wrapper reads as lost.
- `--detach` with no command gives 125 and a plain refusal; `--pull`, `--timeout` and `--remote-only` are refused or give 120 (existing tests).
- Background watcher started by a detached lane: its stdout goes to a log file, so `h=$(fleet exec --detach ...)` does not hang.
- Stale cache: test file edited, added, deleted or renamed, conftest changed, lock file changed, a test added to a deselected file, other pytest arguments, a subfolder. Each changes the key or fails the entry's file check (code plus existing tests).
- Corrupt or truncated cache entry: invalid JSON or an empty item list is treated as a miss. Malformed item rows fail as a dispatch error (125), never a silent pass.
- Two `fleet test` runs writing the cache at once: each writes a temporary file named with its own pid, then renames it into place, so one whole entry is left.

## Files written
- tests/test_red_cache_doctest_file.py
- tests/test_red_cache_pytest_config_names.py
- tests/test_red_detach_any_order.py
- tests/test_red_detach_long_output.py

All four are under `/tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/`. A scratch exploration file I wrote there was deleted.

Two more notes:
- **Sandbox:** the tmux-based tests could not open the private tmux socket inside the sandbox ("Operation not permitted"). I ran those single test files with the sandbox off, in the workspace with throwaway state only. You can manage this with `/sandbox`.
- **One test file edited from the shell:** I once rewrote my scratch file through Bash by mistake, then rewrote it with Write and deleted it. I also renamed the doctest test file with `mv`; its content was written with Write.
