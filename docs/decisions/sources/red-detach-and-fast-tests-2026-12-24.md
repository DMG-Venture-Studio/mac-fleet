# Source: the red-breaker agent's output for detach-and-fast-tests, 2026-12-24

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for detach-and-fast-tests cites it.

---

## Findings
- red-collect-race-exit-code: [T2, T9] If a `fleet wait` cleans a lane while `fleet collect --clean` on the same lane is fetching its branch, `collect` records the outcome as `collected`. Every later `fleet wait` then exits 1 for a job that succeeded, so a session is told finished work failed. `ensure_log` now refreshes the lease in place, and `collect` copies that refreshed state into `outcome`.
  Kind: a concurrent clean overwrites how the job ended.
  Test: tests/test_red_delta_collect_wait_race.py. Reproduce: `uv run --group dev pytest tests/test_red_delta_collect_wait_race.py -q -p no:cacheprovider`.
  Seen: `assert (1, 'short\n') == (0, 'short\n')`, with stderr `fleet: rdelta-race collected rc=0`.
- red-part-silent-after-collect: [T9] Only part of a job's output was saved and the worker then lost the lane. The first `fleet wait` warns and names `fleet collect --clean` as the next step. After that command, `fleet wait` hands back the same part with no warning, so a session takes half a log for all of it. `ensure_log` drops the warning once the lease is `collected`, even when `log_whole` was never set.
  Kind: a partly fetched log is taken as the whole output.
  Test: tests/test_red_delta_part_second_wait.py. Reproduce: `uv run --group dev pytest tests/test_red_delta_part_second_wait.py -q -p no:cacheprovider`.
  Seen: `assert ('first\n' == 'first\n' ...`: the output matches, but the list of warnings is empty.
- red-first-lane-never-whole: [T9] If the runner of the lane that started a worker's tmux server is killed, `fleet collect --clean` refuses to clean that lane for as long as other lanes keep the server alive. The tmux server keeps that first lane's `lane _run <id>` on its command line, so the new `pgrep` check takes the server for the dead runner.
  Kind: a finished lane is taken for one still printing.
  Test: tests/test_red_delta_killed_runner_clean.py. Reproduce: `uv run --group dev pytest tests/test_red_delta_killed_runner_clean.py -q -p no:cacheprovider`.
  Seen: `fleet: w1: could not fetch all of lane rdelta-first's output; ... tries again`, exit 1. `pgrep` still listed a process ending in `lane _run rdelta-first`.
- red-proof-hangup-leaks-job: [T8] Closing the terminal while `tests/proof_detach.sh` is starting a job (SIGHUP to its process group) ends the script without stopping that job. On a real worker it could then hold a lane for up to 40 minutes. The fix and its test cover only SIGINT and SIGTERM.
  Kind: an interrupted start leaves its job running.
  Test: tests/test_red_delta_proof_hangup.py. Reproduce: `uv run --group dev pytest tests/test_red_delta_proof_hangup.py -q -p no:cacheprovider`.
  Seen: `assert 'stop job-1' in ['probe', 'status --json', 'exec --detach ...']`.

## For intake, not findings
- When a lane's folder is gone from the worker, `fleet wait` prints "no longer has lane" twice, then `couldn't clean up lane ...: w1: clean: exit 1`. `fleet collect --clean` also exits 1 there, although it has already marked the lane collected. This is wording and exit code only.
- From reading the code, not run: leases saved before this change have no `log_whole`. If the worker is unreachable, `fleet wait` on such an old handle would print the whole saved output but call it "only a part".

## Attempts that found nothing
- [T1, T2] Many processes on one ending lane: ran three `fleet wait`, three `fleet lanes` and two `fleet watch` at once. The jobs were 120,000 lines, no final newline, no output, and exit 7. Every wait gave the right output and code, a later wait gave the same, and no `.tmp` file was left.
- [T5] `fleet wait` during `fleet stop` on a job that takes over 3 s to handle Ctrl-C, with and without a printing `.fleet/lane-post.sh`: the wait returns early with a part, but says so each time and keeps the lane. The last wait without a teardown script carried no part warning.
- `fleet stop` on a failed job that `fleet wait` had already collected: the next `fleet wait` gave the same output and code.
- The builder's own tests, `tests/test_lane_log_whole.py` and `tests/test_proof_detach_interrupted.py`: all 40 pass.
- Read only, not run: a log fetch racing the worker's clean, `fleet gc` removing a branch after its lane could not be cleaned, and how `fleet test` uses the refreshed lease. I saw no failure in any of them.
- Not attempted in this delta run: T3, T4, T6, T7, T10 and T11 as separate attacks, and the live proofs on the real fleet.

Each finding's test failed on both runs in the workspace. All four passed in a throwaway copy with small sketch fixes. The tests had to run outside the command sandbox, because it blocks the unix socket that `tests/conftest.py` opens. They use their own throwaway state and tmux server.

## Files written
- tests/test_red_delta_collect_wait_race.py
- tests/test_red_delta_part_second_wait.py
- tests/test_red_delta_killed_runner_clean.py
- tests/test_red_delta_proof_hangup.py
