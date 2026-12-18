# Source: the red-breaker agent's output for detach-and-fast-tests, 2026-12-17

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for detach-and-fast-tests cites it.

---

## Findings
- red-dfast-warm-up-test-on-loaded-worker: `tests/test_status.py::test_slow_status_warms_up_in_the_background_once` failed the whole-suite proof on i9a. Two whole-suite `fleet test` runs were sharing the workers. The test assumes the fake `fleet` writes its first line before the 1.0 s cut-off kills it, and on a loaded worker it does not. This is the same class this gate set out to remove, so the stop-check suite can still go red under load.
  Kind: a test's wall-clock assumption that holds on an idle Mac and fails on a loaded worker.
  Test: tests/test_red_dfast_warm_up_test_on_loaded_worker.py. Reproduce: `uv run --group dev pytest tests/test_red_dfast_warm_up_test_on_loaded_worker.py -q -p no:cacheprovider`
  Seen: `assert False` / `where False = _wait_for(<function test_slow_status_warms_up_in_the_background_once.<locals>.<lambda>>)` (on the fleet: `FAILED tests/test_status.py::test_slow_status_warms_up_in_the_background_once (tests/test_status.py:382)`, run 1217-190648-d721). The test stands in for load with a fake `fleet` that takes 1.5 s to start. It passes with one plausible fix (cut-off 3.0 s, fake sleep 20 s).
- red-dfast-default-cutoff-unchecked: every hook test now sets `FLEET_HOOK_TIMEOUT` itself, so nothing checks the hook's own 1.5 s default. A hook whose default is 60 s, which would hold every session start for a minute behind a slow `fleet`, passes the whole suite.
  Kind: a test loosened so far that the promise it stood for is no longer checked.
  Test: tests/test_red_dfast_default_cutoff_unchecked.py. Reproduce: `uv run --group dev pytest tests/test_red_dfast_default_cutoff_unchecked.py -q -p no:cacheprovider`
  Seen: `AssertionError: no test fails when the session-start script's default cut-off is 60 s instead of 1.5 s`. It passes once a default-limit test is added to test_status.py (checked in a copy).
- red-dfast-timing-check-two-readings: `tests/test_timing_bounds.py` does not refuse `started = time.monotonic(); ...; ended = time.monotonic(); assert ended - started < 1.5`. So a later test can bring the load-sensitive bound straight back.
  Kind: the wall-clock check misses a common way of writing a duration.
  Test: tests/test_red_dfast_timing_check_two_readings.py. Reproduce: `uv run --group dev pytest tests/test_red_dfast_timing_check_two_readings.py -q -p no:cacheprovider`
  Seen: `AssertionError: a bound on `ended - started` (two stored time.monotonic() readings) passed the check` / `assert []`.
- red-dfast-timing-check-imported-clock: `tests/test_timing_bounds.py` only spots a clock written as `time.<clock>()`. The same bound after `from time import monotonic` passes the check.
  Kind: the wall-clock check misses a common way of writing a duration.
  Test: tests/test_red_dfast_timing_check_imported_clock.py. Reproduce: `uv run --group dev pytest tests/test_red_dfast_timing_check_imported_clock.py -q -p no:cacheprovider`
  Seen: `AssertionError: a bound on `monotonic() - started` after `from time import monotonic` passed the check` / `assert []`.

## For intake, not findings
- Two whole-suite `./fleet test -q --timeout 10m --wait-max 5m -- tests` runs started at once, while the fleet already had 13 of 28 lanes busy. One run ended 124 (`--timeout 10m passed`, 58 not run). It spent 57 s waiting for a lane and 72 s collecting, and its shard 12 on i9a (CPU limited to 58%) sat in `test_fleet_test_end_to_end` for over 4 minutes. That test takes about 16 s idle and 60 to 74 s on this Mac with 32 busy processes. The timeout behaved as designed, but the stop check can fail with 124 when two sessions finish together.
- The wall-clock check also misses: a bound inside a helper that takes the duration as a parameter (`def check(s): assert s < 1`), `datetime.now() - t` bounds, `import time as tm`, and a `while ... else: pytest.fail(...)` setup retry. All are rarer forms; the brief allows naming them for intake.
- `tests/test_status.py::test_preflight_checks_each_worker_in_parallel` still bounds `r["secs"] < 3`. That figure is the product's own wall-clock measure, so the check does not see it. It passed every run here, loaded runs included.
- `fleet wait --any "" real` names the empty handle as `fleet: unknown handle ` with nothing after it. This is wording only.

## Attempts that found nothing
- Rewritten any-order tests against a build where `detach.ended_at` reads only the whole-second `ended`: `test_red_detach_any_order.py` and both "later finisher first" cases of `test_wait_any_hands_back_the_earliest_finisher_even_within_one_second` fail, as they should.
- The same tests against a wrapper that no longer writes `ended_at`: all 5 fail.
- Proof files under load (12 `yes` processes on the 8-core M1): `test_red_detach_any_order.py`, the timeout test, `test_timing_bounds.py`, `test_status.py` and `test_detach.py`, 3 rounds, 318 passed each time.
- Proof files under load on the fleet: two concurrent whole-suite runs passed all of them except the warm-up test above.
- Timeout test with collection made slow (a suite `conftest.py` sleeping 12 s, so collection and the shard both pay 12 s): it passed with 124, `--timeout 30s passed`, shard `stopped`, and no `collection timed out`. If `--timeout` stopped nothing, `test_long` would sleep 300 s and exit 0, which fails the `rc == 124` check.
- Hook tests with a slow fake `fleet` (sleep 10, sleep 8): the 5 s allowance for a 1.0 s limit still fails a hook that ignores its explicit limit. With a fast `fleet` the ready block appears. `test_cli_brief_json_and_fast` measures CPU time and still bounds it at 1.5 s.
- Re-introducing the old `--wait-max` double-count (per-wait budget, last nap not counted): `test_red_fair_wait_max_counted_twice` still fails on `waited_s` 6.9 > 4.5, so its loosened wall bound lost nothing.
- `.venv` as a symlink (this workspace) and as a folder (a copy): `git check-ignore` ignores both, and both concurrent fleet runs from the symlink workspace collected on the workers (71.8 s and 66.9 s).
- Handles: `fleet wait --any "" ../real "real;rm -rf x" '$(id)' real` names each bad one as unknown and still hands back `real` (rc 4, `hi`). Waiting on it again returns the same output. Two `fleet wait dup` at once both got `dup` and rc 2.
- Output over 100000 lines (`seq 1 150000`) comes back whole. All existing cache red tests (doctest file, pytest config names, attached option, `@args` file, `-p` plugin), the long-output test and the poll-race test passed (178 passed).

## Files written
- tests/test_red_dfast_warm_up_test_on_loaded_worker.py
- tests/test_red_dfast_default_cutoff_unchecked.py
- tests/test_red_dfast_timing_check_two_readings.py
- tests/test_red_dfast_timing_check_imported_clock.py
