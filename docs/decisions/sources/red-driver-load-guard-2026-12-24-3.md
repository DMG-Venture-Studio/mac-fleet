# Source: the red-breaker agent's output for driver-load-guard, 2026-12-24

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for driver-load-guard cites it.

---

## Findings
- red-second-ctrl-c-drops-the-stop: A second Ctrl-C while `fleet exec` is still ending the start it was making gives that stop up. The job then runs in full on the worker with no lease on this Mac, so no fleet command here knows it.
  Kind: a stop during a hand-over between processes is not honoured.
  Test: `tests/test_red_dlg5_second_ctrl_c.py`. Reproduce: `uv run --group dev pytest tests/test_red_dlg5_second_ctrl_c.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the interrupted job ran on the worker; leases for it on this Mac: []` (3 of 3 steps fail).
- red-slot-shared-after-ctrl-c: Ctrl-C during a start gives the warm slot back while `lane start` is still working in it. The next job gets the same slot, the old start switches the checkout to its own branch, and the new job exits 0 while `--pull` brings none of its work back. The test holds the old start just before it names its branch; I did not measure how long that gap is in real use.
  Kind: an interrupted start is cleaned up while it is still at work on the worker.
  Test: `tests/test_red_dlg5_slot_shared_after_ctrl_c.py`. Reproduce: `uv run --group dev pytest tests/test_red_dlg5_slot_shared_after_ctrl_c.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the job exited 0 and --pull brought back none of its work`, after `fleet: --pull: the lane changed nothing`.
- red-checkout-left-after-ctrl-c: Ctrl-C while the worker makes a fresh checkout removes the lane's folder first. `git worktree add` then finishes a checkout in `~/.fleet/work/<id>` that nothing removes, and `fleet gc` does not list that folder. The test sets `slots=0` (warm slots off); with the default warm slots this path is reached only when no slot can be used.
  Kind: an interrupted start is cleaned up while it is still at work on the worker.
  Test: `tests/test_red_dlg5_checkout_left_after_ctrl_c.py`. Reproduce: `uv run --group dev pytest tests/test_red_dlg5_checkout_left_after_ctrl_c.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the interrupted job's checkout is still on the worker`.
- red-slow-teardown-left-after-ctrl-c: Ctrl-C just as a job starts, in a repo whose `.fleet/lane-post.sh` takes over 15 s, leaves the lane on the worker for good. Ending the start waits 15 s where `fleet stop` waits 150 s, so the clean step is skipped, and `fleet gc` keeps lanes that have no lease here. The Ctrl-C must land after the job has started but before the start call returns, which is a short window.
  Kind: an interrupted start leaves something on the worker that nothing removes.
  Test: `tests/test_red_dlg5_slow_teardown_left_after_ctrl_c.py`. Reproduce: `uv run --group dev pytest tests/test_red_dlg5_slow_teardown_left_after_ctrl_c.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the interrupted lane is still on the worker, and nothing on this Mac knows it` (takes about 32 s).
- red-id-again-after-ctrl-c: After Ctrl-C late in a start, giving the same `--id` again fails on the worker because the interrupted start's branch is still there. The job then runs on the main Mac, even with `--host` naming the worker.
  Kind: an interrupted start leaves something on the worker that nothing removes.
  Test: `tests/test_red_dlg5_id_again_after_ctrl_c.py`. Reproduce: `uv run --group dev pytest tests/test_red_dlg5_id_again_after_ctrl_c.py -q -p no:cacheprovider`.
  Seen: `hand-off to w1 failed (w1: start lane: fatal: a branch named 'lane/red5id19' already exists); running here instead` (the "opening the session" case fails; "unpacking the payload" passes).
- red-old-stop-answers-for-new-job: `lane status` reports an old stop's mark, kept for an hour, as the state of a later job with the same id. If that later job's start never reaches the worker, the driver believes it may have started, so it runs nowhere. It needs an id given again within the hour and a connection lost at the start.
  Kind: an old stop is taken for the state of a later job with the same id.
  Test: `tests/test_red_dlg5_old_stop_answers_for_new_job.py`. Reproduce: `uv run --group dev pytest tests/test_red_dlg5_old_stop_answers_for_new_job.py -q -p no:cacheprovider`.
  Seen: `assert None is False`, from `Connection refused; lane red5again may have started on w1` (the "new id" control passes).

## For intake, not findings
- `lane stop <id>` run by hand on a worker for an id with no lane now prints `stopped <id>` and exits 0. From reading the code, not run: with no time given, it also refuses every start of that id for an hour.

## Attempts that found nothing
- A lane that moves on during the probe, at every step and every look: ran `tests/test_probe_reads_in_order.py`, all passed. Reading the code, I found no lane with a lease that is missed or counted twice.
- The gate's own five test files: 395 passed. `shellcheck worker/lane` is clean.
- The fixes' own stop tests: ran `tests/test_stop_before_start_arrives.py` and `tests/test_stop_hand_over.py`, 32 passed.
- `fleet stop` on an attached `fleet exec` while its commit is still being sent: a throwaway test. The job never ran and its lease ended `stopped`.
- `lane stop` racing `lane start`: 25 real starts, each stopped 0 to 240 ms in. Every lane ended `stopped`.
- A stop of a queued job whose worker then answers nothing: every call was made to time out. `fleet wait` returned 121.
- A new driver with the lane runner from before the fix, which does not know the extra start argument: the job ran and its exit code came back.
- Empty and leftover stop marks: `lane status` with no folders at all, then with one mark. It exited 0 with the right rows, and the probe counted 0 lanes. The scratch test itself then errored at teardown, because my `gc-scan` call reached the suite's stand-in `docker`; that is not a product failure.
- Whether a fix can make the tests pass: trial fixes in a throwaway copy turned the second Ctrl-C, slow teardown and shared slot tests green. I did not try fixes for the other three.
- Live proof scripts and the fleet-wide suite: not run, because they would occupy the real workers.

## Files written
- tests/test_red_dlg5_second_ctrl_c.py
- tests/test_red_dlg5_slot_shared_after_ctrl_c.py
- tests/test_red_dlg5_checkout_left_after_ctrl_c.py
- tests/test_red_dlg5_slow_teardown_left_after_ctrl_c.py
- tests/test_red_dlg5_id_again_after_ctrl_c.py
- tests/test_red_dlg5_old_stop_answers_for_new_job.py
