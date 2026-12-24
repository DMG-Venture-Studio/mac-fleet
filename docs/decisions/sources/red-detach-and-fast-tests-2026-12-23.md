# Source: the red-breaker agent's output for detach-and-fast-tests, 2026-12-23

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for detach-and-fast-tests cites it.

---

## Findings
- red-wait-during-stop-partial: [T2, T5] A `fleet wait` running while `fleet stop` ends the job hands back only what was printed so far. Asked again, it gives a longer output, so the first answer was wrong and a session acts on half a log.
  Kind: a partly fetched log is taken as the whole output.
  Test: tests/test_red_dlog_wait_during_stop.py. Reproduce: `uv run --group dev pytest tests/test_red_dlog_wait_during_stop.py -q -p no:cacheprovider`.
  Seen: `assert (121, 'first\n') == (121, 'first\nlane: running .fleet/lane-post.sh\nlast\n')`
- red-stop-fetch-fails-output-lost: [T3, T5] The watcher saves a stopping job's log early, then `fleet stop`'s own last fetch gets no answer. The next `fleet wait` hands back the early part without a word and deletes the worker's copy, the only whole one.
  Kind: a partly fetched log is taken as the whole output.
  Test: tests/test_red_dlog_stop_fetch_fails.py. Reproduce: `uv run --group dev pytest tests/test_red_dlog_stop_fetch_fails.py -q -p no:cacheprovider`.
  Seen: `assert 'last' in ['first']`, with `'lane still on the worker:', False`
- red-lost-lane-collect-clean: [T9] A worker is out of reach past the lease while its job runs on, and `fleet wait` saves a partial log once the worker is back. After the job ends, `fleet collect --clean` deletes the worker's whole log and keeps only the partial one.
  Kind: a partly fetched log is taken as the whole output.
  Test: tests/test_red_dlog_lost_lane_collect.py. Reproduce: `uv run --group dev pytest tests/test_red_dlog_lost_lane_collect.py -q -p no:cacheprovider`.
  Seen: `assert 'first\nlast\n' in ['first\n']`
- red-exec-json-cleans-unfetched: [T3] A blocking `fleet exec --json` whose one log fetch gets no answer still cleans the lane. It exits 0 with no warning, and the job's output no longer exists anywhere.
  Kind: a lane is cleaned though its output was never fetched.
  Test: tests/test_red_dlog_exec_json_clean.py. Reproduce: `uv run --group dev pytest tests/test_red_dlog_exec_json_clean.py -q -p no:cacheprovider`.
  Seen: `assert 'only\n' in []`, with `"state": "done", "exit": 0`
- red-test-timeout-cleans-unfetched: [T3] When `fleet test --timeout` stops its shards and the log fetch gets no answer, it still cleans the lane. The output that would show why the shard hung is lost, with no word.
  Kind: a lane is cleaned though its output was never fetched.
  Test: tests/test_red_dlog_test_timeout_clean.py. Reproduce: `uv run --group dev pytest tests/test_red_dlog_test_timeout_clean.py -q -p no:cacheprovider`.
  Seen: `assert (False or False)` (no log on the worker, none saved here); stderr has only the timeout line
- red-logs-empty-after-clean: `fleet logs <handle>` on a job `fleet wait` has already collected prints an empty line and exits 0, though the whole output is saved on this Mac.
  Kind: a missing log on the worker is read as an empty output.
  Test: tests/test_red_dlog_logs_after_clean.py. Reproduce: `uv run --group dev pytest tests/test_red_dlog_logs_after_clean.py -q -p no:cacheprovider`.
  Seen: `assert (0 == 0 and 'short' in [''])`
- red-proof-interrupt-leaks-job: [T8] If `tests/proof_detach.sh` is terminated while `fleet exec --detach` is starting a job, its cleanup never stops that job. The job then holds a worker lane for up to 40 minutes. The trap runs before the new handle joins `$handles`.
  Kind: an interrupted start leaves its job running.
  Test: tests/test_red_dlog_proof_interrupted.py. Reproduce: `uv run --group dev pytest tests/test_red_dlog_proof_interrupted.py -q -p no:cacheprovider`.
  Seen: `assert 'stop job-1' in ['probe', 'status --json', 'exec --detach ...']`. The real script against a simulated worker, terminated after 3 s, also left `lane-1223-1561` running.

## For intake, not findings
- From reading the code, not run: a `fleet` process killed between writing the temporary log and renaming it would leave a `.<id>.log.*.tmp` file in the lane log folder, and I saw nothing that sweeps it. No output is lost.
- `fleet collect <id>` without `--clean` does not save the log. If `fleet gc` later removes the lane, the output is gone; `fleet wait` then says so, but still exits 0.
- The test suite cannot start inside the Claude Code command sandbox, because `tests/conftest.py` binds a Unix socket under `/tmp`. I ran the tests outside the sandbox.

## Attempts that found nothing
- [T1] Two and five real processes on one ending lane (`wait`, `watch`, `lanes`, `board`, a second `wait`), with repeated `fleet lanes` beside them, 4 rounds each: the saved log was always the whole 20,000 lines and no `.tmp` file stayed.
- [T2] Two `fleet wait` processes at once, then two more after cleaning, for 150,000 lines with exit 4, no final newline, non-ASCII text, and a job that printed nothing: same output and exit code each time.
- [T3] For `fleet wait`, a log fetch that timed out, then one that dropped part way with exit 255: it said it could not fetch, kept the lane, and the next wait gave the whole output.
- [T4] The mover's fetch fails while another process's succeeds: I ran only the builder's own forced-order test for this (in `tests/test_detach.py`, 289 passed) and read `apply_status`; I found no order that loses the output.
- [T5] `fleet stop` on a job printing every 10 ms with a real `fleet watch` running, 3 rounds: the saved log matched the worker's byte for byte.
- [T6] Saving a 300 MB log through `keep_log` while timing the lane lock: the lock was held 0.0002 s of 0.07 s.
- [T7] `reap()` with nothing of its own running, with look-alike processes under a sibling state folder and a real-looking fleet path, and with a process starting 20 ms after its first kill: it spared the outsiders and ended the late one.
- [T8] `tests/proof_detach.sh` against a simulated local worker, not the real fleet: it passed unloaded, and passed with 14 busy processes (load 17 to 35). It failed, as it should, against `wait --any` changed to typed order and to started order. Terminated at 6, 10 and 16 s it left nothing running. With a stand-in `fleet` reporting 2 free lanes and the 30-minute limit cut to 5 s, it named the full fleet.
- [T9] `fleet gc`, `collect --clean`, `collect` then `gc`, and `fleet stop` on a vanished lane, each with the output never saved, then `fleet wait`: it gave the output or said it was gone.
- [T10] Beside a real handle: an empty string, `../`, `$(...)`, `;`, a newline, a leading space, `-`, wrong case, an accent and 5,000 characters. The real job came back each time and nothing was executed.
- [T10] The earlier red tests for the stale cache (doctest file, `pytest.toml`, attached `-c`, `@args` file, `-p` plugin) and for finishing order, with `tests/test_exec_robust.py`: 27 passed, 1 expected failure.
- [T11] `fleet wait --any not-a-handle <real handle>`: only `not-a-handle` was named unknown; the real job came back with its output and exit 5.
- Not run: the plan's live proofs on the real fleet (`proof_detach.sh`, `proof_collect_cache.sh`, the whole suite twice). SSH credentials are outside what this session was given.

## Files written
- tests/test_red_dlog_wait_during_stop.py
- tests/test_red_dlog_stop_fetch_fails.py
- tests/test_red_dlog_lost_lane_collect.py
- tests/test_red_dlog_exec_json_clean.py
- tests/test_red_dlog_test_timeout_clean.py
- tests/test_red_dlog_logs_after_clean.py
- tests/test_red_dlog_proof_interrupted.py
