# red-repin-driver-load-guard-2026-12-24

The red-breaker agent's judgement, verbatim, on whether two changed red tests of driver-load-guard still assert the same behaviour.

**Verdicts**
- red-exec-wait-max-counted-twice: **yes**
- red-lane-started-during-probe: **yes**

I ran the old and new version of each test on both trees, with the Bash sandbox off because it blocks tmux sockets. The `new_` copies are byte-identical to the files in the project and in the 10be891 clone.

| Test | 10be891 (before the fix) | Project (with the fix) |
|---|---|---|
| exec wait-max, old | fails | passes |
| exec wait-max, new | fails: second wait took 10.09 s, 7.0 s allowed | passes, 10.0 s in all |
| lane during probe, old | fails | passes |
| lane during probe, new | fails: `(1, 'w1') == (0, None)` | passes |

## red-exec-wait-max-counted-twice: yes

**Stated reason: true.**
- The scanner in `tests/test_timing_bounds.py` reports two violations in the old file, at lines 23 and 27, and none in the new one.
- `tests/test_timing_bounds.py` passes in the project (29 passed).

**Same behaviour.**
- Both versions make `fleet exec` wait for a lane, take the workers away, and then make it wait for a busy main Mac. Both require exit 120 and one shared `--wait-max`.
- The old test bounded the whole call at 15 s. The new one bounds the second wait at `LEFT * 2 + 3` = 7 s, counted from second 8. That is the same 15 s cut-off for the whole call.
- On 10be891 it fails for the bug's own reason. The output shows the lane wait, then "waiting for it to quiet down, up to 10s", so the full limit started again.

**What changed.**
- The workers now go away at 8 s instead of 9 s. A restarted wait therefore ends near 18 s instead of 19 s, still 3 s over the cut-off.
- The 8 s point leaves 2 s, not 1 s, for the run to reach the second wait before the first one expires. That makes an empty pass on a loaded machine less likely.

**No longer checked:** nothing that matters. The first wait is not bounded separately, but an overrun there still counts in the measured time. Neither version catches an overrun of less than about 5 s.

## red-lane-started-during-probe: yes

**Stated reason: true.**
- `_is_worker` in `fleet_lib/status.py` returns true when `~/.fleet/bin/lane` exists, and `summary` then returns before it sets the lane figure.
- I simulated a worker with a temporary home folder holding that file. On the fixed code the old test fails there with `KeyError: 'lanes_for_new_caller'`, and the new one passes.
- The new test still fails on 10be891 in that simulated worker home, with the bug's own assertion. I did not run it on a real worker.

**Same behaviour.**
- The only change is the added `tmp_path` argument and one line pointing `HOME` at a temporary folder. The scenario and every assertion are unchanged.
- The new `HOME` does not bypass the code under test. The fake workers use `FLEET_FAKE_HOME`, and fleet's state paths are set when the module is imported, from the throwaway folders in `tests/conftest.py`.
- On 10be891 it fails for the bug's own reason: w1's only lane is taken, yet the figure says 1 is free and placement gives out w1.

**No longer checked:** nothing. The "this Mac is a worker" answer was never something this test asserted.

I wrote nothing in the project. My only leftovers are two small temporary home folders under the system temp directory.
