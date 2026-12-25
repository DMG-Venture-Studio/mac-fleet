# Source: the red-breaker agent's output for driver-load-guard, 2026-12-24

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for driver-load-guard cites it.

---

Ten findings, each with a test that fails on its own at 10be891. I did not run the live proofs that use the real fleet, so T2 is only partly covered. Test runs needed the command sandbox off, because it blocks tmux sockets and uv's cache.

## Findings
- red-stop-right-after-detach: [T7] `fleet stop` as the very next command after `fleet exec --detach` has queued a job makes `fleet wait` say the job was lost (122) instead of stopped (121), because the background process has no stop handler until its imports finish. Nothing is forced in the test.
  Kind: a stop during a hand-over between processes is not honoured.
  Test: tests/test_red_dlg3_stop_right_after_detach.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_stop_right_after_detach.py -q -p no:cacheprovider`.
  Seen: `fleet: FLEET-ERROR 122 lost: red-dlg3-early-stop stopped waiting without a result`.
- red-stop-while-worker-still-starting: [T7] When the SSH start call and the status check after it both get no answer, a stop can reach the worker before the lane has a session; `lane start` then carries on and the whole job runs, although it was stopped. The test forces both timeouts and a slow session start.
  Kind: a stop during a hand-over between processes is not honoured.
  Test: tests/test_red_dlg3_stop_while_worker_still_starting.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_stop_while_worker_still_starting.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the job ran on the worker after fleet had recorded it as stopped`.
- red-stop-hits-longer-named-lane: [T1] Stopping an ended lane kills a different, running lane whose id begins with the same text (`build` and `build-docs` on one worker), because the runner's tmux lookup matches prefixes. `lane_active` uses the same lookup, while the probe compares whole names, so the two counts can disagree. Automatically generated ids do not collide this way; ids chosen in job files or with `--id` can.
  Kind: the lane runner looks its session up as a tmux pattern, not by exact name.
  Test: tests/test_red_dlg3_stop_hits_a_longer_named_lane.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_stop_hits_a_longer_named_lane.py -q -p no:cacheprovider`.
  Seen: "`fleet stop red3build` left red3build-docs stopped".
- red-lane-id-with-a-dot: A job whose accepted id contains a dot (`v1.2`) is reported lost (122) while it is still running on the worker.
  Kind: the lane runner looks its session up as a tmux pattern, not by exact name.
  Test: tests/test_red_dlg3_lane_id_with_a_dot.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_lane_id_with_a_dot.py -q -p no:cacheprovider`.
  Seen: `fleet: FLEET-ERROR 122 lost: lane red3-v1.2 lost on w1`.
- red-lane-started-during-probe: [T5] A lane started after its worker answered a probe, but before the slowest worker did, is counted by nobody. `fleet status` then offers a new caller a lane that is taken, and placement hands it out; with one worker offline that gap lasts seconds.
  Kind: a lane started while a probe is out is not counted.
  Test: tests/test_red_dlg3_lane_started_during_probe.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_lane_started_during_probe.py -q -p no:cacheprovider`.
  Seen: `w1's one lane is taken, yet the figure is {'free': 1, 'share': 1, 'runs': 0} and placement gives w1`.
- red-exec-wait-max-counted-twice: [T6] An attached `fleet exec` that waits for a lane, then loses its workers on a busy main Mac, waits the whole `--wait-max` again, so a 30-minute limit can hold a session for almost an hour. `fleet test` and detached jobs already carry over the time waited.
  Kind: the wait limit restarts for a second wait.
  Test: tests/test_red_dlg3_exec_wait_max_counted_twice.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_exec_wait_max_counted_twice.py -q -p no:cacheprovider`.
  Seen: `AssertionError: --wait-max 10s waited 19.0s`.
- red-queued-job-dropped-when-worker-goes: [T6] A queued detached job whose only worker goes away at the hand-off ends 125 without ever running, although the main Mac is quiet; the attached path is documented to run here in that case. The hand-off failure is simulated.
  Kind: a queued detached job does not fall back to this Mac after a failed hand-off.
  Test: tests/test_red_dlg3_queued_job_dropped_when_worker_goes.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_queued_job_dropped_when_worker_goes.py -q -p no:cacheprovider`.
  Seen: `fleet: FLEET-ERROR 125 dispatch_error: w1: no answer`.
- red-record-written-over-the-placers: [T7] If `fleet exec --detach` is held off the processor just after starting its background process, its late write turns the job's new record back into `waiting`. The job runs, but `fleet wait` crashes and never returns its output. The test forces the delay by waiting for the background process to finish (at most 10 s); I did not measure how often a busy Mac does this.
  Kind: two processes write one job record and the older state wins.
  Test: tests/test_red_dlg3_record_written_over_the_placers.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_record_written_over_the_placers.py -q -p no:cacheprovider`.
  Seen: `KeyError: 'state'`.
- red-stop-kills-a-reused-pid: [T7] `fleet stop` on a detached job that is already over signals the process id in its record without checking that the job still runs, so after a restart or id reuse it can kill an unrelated program of the user's. The test puts an unrelated process's id in the record.
  Kind: a stop signals a recorded process id without checking that the job is running.
  Test: tests/test_red_dlg3_stop_kills_a_reused_pid.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_stop_kills_a_reused_pid.py -q -p no:cacheprovider`.
  Seen: "`fleet stop` on an ended job killed an unrelated process (exit -15)".
- red-stale-proof-count-lane-cut-off: [T2] Closing the terminal or killing the process group during the last check of `tests/proof_stale_lanes.sh` cuts off its attached `fleet exec`, and the cleanup never stops or cleans that lane. Shown with a stand-in `fleet`; that the real one leaves its lane follows from finding no hangup or terminate handler in `fleet_lib/cli.py`.
  Kind: an interrupted live proof leaves a lane it started.
  Test: tests/test_red_dlg3_stale_proof_count_lane_cut_off.py. Reproduce: `uv run --group dev pytest tests/test_red_dlg3_stale_proof_count_lane_cut_off.py -q -p no:cacheprovider`.
  Seen: `the count's 'fleet exec' was cut off and its lane never stopped`.

## For intake, not findings
- From reading only: a `fleet.toml` with `local = 2` instead of a `[local]` table should raise a TypeError that `--can-start` does not turn into its config error. It would exit 1 ("no") with a raw message instead of 125, which still refuses.
- From reading only: `--wait-max 0` decides from a probe up to 120 s old, so it can refuse just after lanes came free. This looks like the documented `probe_max_age_s` trade-off.
- From reading only: a stop that reads the record just before the hand-off ends and signals just after the placer's last check would print "stopping" and stop nothing. I have no test for that window.

## Attempts that found nothing
- [T1] A lane stopped while its `lane-post.sh` runs: real runner and tmux with a 6 s teardown, probed during and after; counted 1, then 0.
- [T1] 800 finished lane folders under the fast probe: the worker stayed reachable and the count was 0.
- [T2] `sh tests/proof_load_guard.sh` run live on this Mac with its own state folder: passed. The main Mac was not over its load limit at the time.
- [T2] Interrupting the detach, queue, stale-lanes and load-guard proofs at their covered starts: ran `tests/test_proof_detach_interrupted.py`, all passed.
- [T2] Not attempted: the exec-queue, stale-lanes, detach and fair-placement proofs on the real fleet, any proof on a loaded Mac or beside other sessions, and the proofs against a deliberately broken product. They would occupy the owner's workers.
- [T3] `--can-start` with load nan, negative, text and infinite: exit 2. With limit 0, -2 and text, and an unreadable load plus a bad limit: exit 125.
- [T3] A failing load read and a local run with an unreadable load: existing `tests/test_load_guard.py` passed, and the run goes with one line.
- [T4] Two `fleet exec --wait-max 0` processes started together at load 7 of 12 with 6 threads each, attached and detached: exactly one ran, the other exited 120.
- [T4] A run's own shards here, a stopped first try, and two test runs sharing the fleet: `tests/test_red_dlg_*.py`, `tests/test_red_dlg2_*.py` and `tests/test_fair_placement.py` passed.
- [T5] A rebooted worker with its clock 7 minutes slow: the lease from before the boot was lost, the one after it kept.
- [T5] An unreadable boot time, a lane started the second of the boot, and a lease saved during the probe: `tests/test_stale_lanes.py` passed.
- [T6] A full one-lane worker with two queued detached callers: `--wait-max 0`, with and without `--remote-only`, exited 120 and ran nothing. Once the lane freed, the two never ran together and neither ran here.
- [T6] `--here` on a full fleet, a lane freed as the wait begins, and the only worker vanishing during an attached wait: `tests/test_exec_queue.py` passed.
- [T7] `fleet stop` at ten delays from 0.4 s to 1.6 s, before and after the hand-off to a worker: always 121, with no session, active lease or held lock left.
- [T7] SIGKILL on a waiting job's background process: `fleet wait` exits 122.
- [T8] An older run record in `test-runs/active/` and an old one-per-process load record: both counted.
- [T8] A detached job from before the upgrade: `tests/test_red_dlg_old_detached_tree_left.py` passed; it is collected and its `tree` folder removed.
- [T9] The answer at loads 11.999, 12.0 and 12.001 against a limit of 12: yes, yes, no.
- [T9] No worker and a busy main Mac with `--wait-max 0`, attached and detached: exit 120 naming the load, no handle, nothing run. With `--remote-only` it exits 120 without naming the load.
- [T9] A run placed right after the simulated reboot: it went to the worker.

## Files written
- tests/test_red_dlg3_stop_right_after_detach.py
- tests/test_red_dlg3_stop_while_worker_still_starting.py
- tests/test_red_dlg3_stop_hits_a_longer_named_lane.py
- tests/test_red_dlg3_lane_id_with_a_dot.py
- tests/test_red_dlg3_lane_started_during_probe.py
- tests/test_red_dlg3_exec_wait_max_counted_twice.py
- tests/test_red_dlg3_queued_job_dropped_when_worker_goes.py
- tests/test_red_dlg3_record_written_over_the_placers.py
- tests/test_red_dlg3_stop_kills_a_reused_pid.py
- tests/test_red_dlg3_stale_proof_count_lane_cut_off.py
