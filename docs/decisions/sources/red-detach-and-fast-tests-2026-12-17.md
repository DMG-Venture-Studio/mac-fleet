# Source: the red-breaker agent's output for detach-and-fast-tests, 2026-12-17

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for detach-and-fast-tests cites it.

---

I found two regressions, one in each of two fix areas. Both tests fail now and pass once the bug is fixed. The four earlier red tests now pass (6 passed).

The tests need tmux, and this sandbox blocks the tmux socket. Inside it, `fleet exec --host w1` quietly runs the job locally instead. That is why the first run of the race test hung for an hour: with no worker lane, its trigger never fired. I ran both tests outside the sandbox. You can manage that restriction with `/sandbox`.

## Findings
- red-delta-any-order-poll-race: when a job ends while `fleet wait --any` is still polling another handle over SSH, and that second job ends just after it, `--any` returns the later job. The earlier finisher was polled while still running and is never polled again in that pass, so "hands each back in the order it finishes" is false whenever SSH round trips are slow.
  Kind: wait --any hands back a later finisher first.
  Test: tests/test_red_delta_any_order_poll_race.py. Reproduce: `uv run --group dev pytest tests/test_red_delta_any_order_poll_race.py -q -p no:cacheprovider`.
  Seen: `AssertionError: fleet: rb done rc=0` / `assert 'rb\n' == 'ra\n'` (failed 5 runs out of 5, 3 to 8 s each).
- red-delta-cache-attached-config-option: a config file named with the value attached to the short option (`-cci.ini`, which pytest accepts) is not in the cache key. After `python_files` is edited in that file, the next `fleet test` reuses the old test list, and the newly selected failing test never runs. `_named_files` skips every token that starts with `-`. The same test with `-c ci.ini` passes, so the separate form works.
  Kind: cached collection reused after a change that alters which tests exist.
  Test: tests/test_red_delta_cache_attached_config_option.py. Reproduce: `uv run --group dev pytest tests/test_red_delta_cache_attached_config_option.py -q -p no:cacheprovider`.
  Seen: `AssertionError: ('cached', ['pkg/tests/test_math.py::test_broken'])`.

## For intake, not findings
- `fleet wait` decodes output with `errors="replace"` before printing it (detach.py `wait_main`). Output that is not UTF-8 is changed even though the local copy is now kept byte for byte. Blocking `fleet exec` does the same, and the fixes did not touch that line.
- A lane that ends while the worker stops answering before its log is pulled comes back as `done rc=0` with empty output and nothing to say so: `_pull_log` fails, and `_lane_log` returns `b""`. This existed before these fixes. The log pull's longer timeout (120 s) means a log too large to copy within it also comes back empty instead of cut short. That needs a log of about a gigabyte over a slow link.
- Ordering a local job against a worker job uses two different clocks (the Mac's and the worker's). Jobs that end within the clock skew can come back out of order. This needs clocks that are noticeably apart or jobs ending within milliseconds of each other.
- A lane from a runner older than this fix has whole-second `ended` only. Mixed with a microsecond `ended_at` from a current runner or a local job, the order can come out wrong. This needs a mixed-version fleet, which is temporary.
- The collection cache misses an edit to a pytest plugin module or helper module that is neither a conftest nor a collected test module (`-p mod`, `pytest_plugins = [...]`, a parametrize list imported from a helper). `docs/tech/architecture.md` says on purpose that a test list built from data outside the keyed files can change without a miss. Changing that is the owner's call.
- A config file given by absolute path (`-c /abs/ci.ini`) is not keyed. That path would not exist on a worker, so the setup is contrived.

## Attempts that found nothing
- Re-ran the four earlier red tests (doctest file, pytest config names, `--any` order within one second, long output) against the fixes: 6 passed.
- Microsecond `ended_at` parsing: read `ended_at()`, `_parse_status` (8 columns, empty column for older runners), `apply_status`, and `stamp()` in worker/lane (perl, falling back to `date +%s`). An empty value or no value falls back to `ended`; a lost lane or local job takes the poll time. Nothing wrong found.
- Whole-log pull: `lane log <id> +1` is `tail -n +1`, so the whole log, and `save_lane_log` writes bytes atomically through a temp file and rename. The output comes from `tee -a` and is complete before `state=done` is written. Nothing wrong found.
- Cache key: config file names matched anywhere in the tree, `-c X` and `--config-file=X` (covered by the existing tests and confirmed by my `-c ci.ini` control run), `__pycache__` excluded from the paths, and source modules recorded as collected under `--doctest-modules` (empty ones included). Nothing wrong found beyond the attached `-c` form.
- Submodule paths in the snapshot: `entry_files` returns None when a collected module is not in the tree, so no cache entry is written. Nothing wrong found.

## Files written
- tests/test_red_delta_any_order_poll_race.py
- tests/test_red_delta_cache_attached_config_option.py
