# Source: the red-breaker agent's output for detach-and-fast-tests, 2026-12-17

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for detach-and-fast-tests cites it.

---

## Findings
- red-delta2-any-order-exit-tail: `fleet wait --any` can still return a later finisher first. A job that ran here (no worker) writes its exit code and end time, and only then does its wrapper process exit and free the lock that `fleet wait` reads as "still running". I measured that gap at 8–15 ms on an idle Mac. A poll inside it sees the job as running, and every repeat poll does too, so the new "poll again until a round finds no new end" loop ends and hands back a job that finished after it. The fix should count a job as ended once its end is recorded, rather than releasing the lock sooner, because a smaller window is still a window. The test holds the earlier job's lock for 0.5 s after its end is recorded, which is the state the wrapper is in during that gap.
  Kind: wait --any hands back a later finisher first.
  Test: tests/test_red_delta2_any_order_exit_tail.py. Reproduce: `uv run --group dev pytest tests/test_red_delta2_any_order_exit_tail.py -q -p no:cacheprovider`.
  Seen: `AssertionError: ('eb\n', ...)  - ea  + eb`
- red-delta2-cache-args-file: pytest 8.2 and later reads extra arguments from a file named with `@` (`@sel.txt`), but the cache key does not include that file. After the file is edited (here, a `--deselect` is removed), the next `fleet test` reuses the old test list. The failing test that is now selected never runs, and the run reports green with exit 0. The same test with `--recollect` passes, which confirms the stale cache is the cause.
  Kind: cached collection reused after a change that alters which tests exist.
  Test: tests/test_red_delta2_cache_args_file.py. Reproduce: `uv run --group dev pytest tests/test_red_delta2_cache_args_file.py -q -p no:cacheprovider`.
  Seen: `AssertionError: ('cached', 0, [], ...)  assert ('pkg/tests/test_math.py::test_broken' in [])`
- red-delta2-cache-p-plugin: a plugin module that the arguments name with `-p selplugin` and that decides which tests exist (through `pytest_collection_modifyitems`) is not in the cache key. After it is edited to stop deselecting a failing test, the next `fleet test` reuses the old list and that test never runs, again with exit 0. The `--recollect` control passes.
  Kind: cached collection reused after a change that alters which tests exist.
  Test: tests/test_red_delta2_cache_p_plugin.py. Reproduce: `uv run --group dev pytest tests/test_red_delta2_cache_p_plugin.py -q -p no:cacheprovider`.
  Seen: `AssertionError: ('cached', 0, [], ...)  assert ('pkg/tests/test_math.py::test_broken' in [])`

## For intake, not findings
- Jobs on a worker have the same kind of gap. The lane runner stamps `ended_at=$(stamp)` before `put` writes `state=done`, so a status poll in between sees "running" although the end time is already set. That gap is tens of milliseconds, and a fix that treats a recorded end as ended may need the same change in `worker/lane`. I wrote no separate test for it: I could not set up that state reliably with the fake worker.
- When one wait covers a job that ran here and a job on a worker, the order compares the driver's clock with the worker's clock, so any clock difference between the two Macs changes the order. That needs unsynchronised clocks, which I would call contrived.
- In one combined run, the earlier red test `tests/test_red_detach_any_order.py` failed once and then passed three times in a row. It is probably flaky under load: its own "make both end inside one second" retry, or the exit gap above.
- The tests that need tmux must run outside this sandbox, which refuses to create the private tmux socket ("Operation not permitted"). They run normally from the project root.

## Attempts that found nothing
- Earlier red tests rerun against the fixes: the poll race, attached `-c`, `--any` within one second and the pytest config names tests ran 6 times in all, with 5 passes and the one flaky failure noted above. The poll race and attached `-c` tests passed.
- The new repeat-poll loop, reading only: it always stops, and every handle still seen running in the last round was observed after all the ended ones had ended, as long as polls report the truth. The only gap I found is the case where a poll says "running" after the end is recorded (the first finding).
- Measured the gap between the end being recorded and the lock being freed for a job here, 5 runs: 8–15 ms.
- `_named_files` with attached and bundled short options, `-c=`, `--config-file`, read against the enumerating test: all keyed. What it misses is files named by `@` and modules named by `-p` (the second and third findings).
- Absolute `-c` paths: a worker cannot read the driver's path anyway, so this was not pursued.

## Files written
- tests/test_red_delta2_any_order_exit_tail.py
- tests/test_red_delta2_cache_args_file.py
- tests/test_red_delta2_cache_p_plugin.py

All three are in `/tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/`. I also made two temporary scratch test files there (a timing measurement and the `--recollect` control) and deleted both.
