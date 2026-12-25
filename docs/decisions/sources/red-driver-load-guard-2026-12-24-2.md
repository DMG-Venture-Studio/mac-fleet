# Source: the red-breaker agent's output for driver-load-guard, 2026-12-24

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for driver-load-guard cites it.

---

I found four failures, each a case of a kind the builder fixed that the new enumerating tests miss. I found no regression caused by the fixes themselves. Each test failed on all three runs at 71d0ae8. All four also passed against stand-in fixes in a scratch copy, though my probe fix breaks existing assertions in `tests/test_stale_lanes.py`. Test runs needed the command sandbox off, because it blocks uv's cache. I did not run the live proofs against the real fleet.

## Findings
- red-detach-proof-release-cut-off: [T2] Closing the terminal or killing the process group while `tests/proof_detach.sh` releases its long or medium job cuts off that attached `fleet exec`, so its lane stays on the worker and the cleanup does not know it. The test uses a stand-in `fleet`; separately, a real attached `fleet exec` ended by hangup or terminate left its lane folder and a `running` lease behind, while a real one given Ctrl-C cleaned up.
  Kind: an interrupted live proof leaves a lane it started.
  Test: tests/test_red_dlg4_detach_proof_release_cut_off.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg4_detach_proof_release_cut_off.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the release's 'fleet exec' was cut off, so its lane is never cleaned` (4 of 5 signal cases).
- red-lane-unpacking-during-probe: [T5] A lane whose folder exists but whose payload is still unpacking when its worker is probed is counted by nobody, so its taken lane can be offered again until the next probe. The test holds the unpacking open; the real gap lasts as long as the payload takes to arrive and unpack, which I did not measure.
  Kind: a lane started while a probe is out is not counted.
  Test: tests/test_red_dlg4_lane_unpacking_during_probe.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg4_lane_unpacking_during_probe.py -q -p no:cacheprovider`.
  Seen: `AssertionError: one lane is taken: the worker counted 0, the driver added 0`.
- red-session-opened-during-probe: [T5] A lane that goes from starting to running between the probe's session list and its later search for `starting` folders is counted by nobody, with the same result. The test forces that order with a stand-in `tmux`; the gap was about 20 ms with 170 finished folders on this Mac.
  Kind: a lane started while a probe is out is not counted.
  Test: tests/test_red_dlg4_session_opened_during_probe.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg4_session_opened_during_probe.py -q -p no:cacheprovider`.
  Seen: `AssertionError: one lane is taken: the worker counted 0, the driver added 0`.
- red-stop-before-the-lane-folder: [T7] A stop that reaches the worker before `lane start` has made the lane's folder leaves no mark, so the job then runs in full although it was stopped. The test forces both SSH timeouts and a worker slow to make the folder, so it needs a very slow worker.
  Kind: a stop during a hand-over between processes is not honoured.
  Test: tests/test_red_dlg4_stop_before_the_lane_folder.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg4_stop_before_the_lane_folder.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the job ran on the worker after it had been stopped`.

## For intake, not findings
- For whoever fixes the two probe findings: `tests/test_stale_lanes.py` requires that a folder with no status file is listed but not counted as running. Counting it on the worker, or dropping it from the list, breaks that test.
- From reading only: `start_local` in `fleet_lib/detach.py` writes its record just before it takes the job's lock, the order the fix reversed in `start_waiting`. A `fleet stop` in that gap would find nothing to stop, and a `fleet wait` would say lost. It needs an id chosen with `--id` and a second command before the first has returned, so I count it as contrived.
- From reading only: ids git refuses in a branch name (`v1.`, `a..b`, `x.lock`) are accepted. The hand-off then fails, the job runs on this Mac, and the healthy worker is marked unreachable in the cached probe. It needs such an id.
- From reading only: a worker clock minutes ahead would make `fleet test` take back lanes the probe never counted, and so place too many. The fix rewrote this line in `_pending`, but the old code did the same. It needs a wrong clock on a worker.

## Attempts that found nothing
- The ten earlier findings and the fixes' own new tests: ran `tests/test_red_dlg3_*.py`, `test_stop_hand_over.py`, `test_lane_names.py`, `test_probe_missed_lanes.py`, `test_queued_fallback.py`, `test_wait_budget.py`, `test_proof_attached_start.py` and `test_stale_lanes.py`; 97 passed.
- Regressions around the fixes: ran the load-guard, exec-queue, detach, status, fair-placement and interrupted-proof tests with the older `test_red_dlg_*` and `test_red_dlg2_*` files; 518 passed.
- [T7] `fleet stop` at nine delays from 0 to 1.2 s after a job queued on a busy main Mac: always 121.
- [T6, T7] A queued job whose worker refuses the hand-off, so it falls back to this Mac, stopped at eight delays from 0 to 1.6 s: 121 while waiting, 143 once running here, with no active lease left.
- [T2] The other starts in the five gate proofs, by reading: the queue, stale-lanes and load-guard proofs run every start that can leave a job in a session of its own. The fair-placement proof's attached `--wait-max 0` run does not, but its cleanup stops active lanes by repository path; I did not test that one.
- [T2] Not attempted: any live proof on the real fleet, on a loaded Mac or beside other sessions, because they would occupy the owner's workers.
- [T1] Exact session names and dotted ids: read every use of the lane's session name in the library, adapters and plugin; none still uses the old form.
- [T7] A lane cleaned while its start is still preparing, by reading: the start then fails on the missing folder and the job does not run.
- [T6] The shared `--wait-max`, by reading: the time spent waiting for a lane carries into the wait for this Mac after a failed hand-off, attached and detached.

## Files written
- tests/test_red_dlg4_detach_proof_release_cut_off.py
- tests/test_red_dlg4_lane_unpacking_during_probe.py
- tests/test_red_dlg4_session_opened_during_probe.py
- tests/test_red_dlg4_stop_before_the_lane_folder.py
