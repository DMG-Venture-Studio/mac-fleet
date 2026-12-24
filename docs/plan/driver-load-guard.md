# driver-load-guard

Acceptance: the shipped gate's proofs pass again: a script runs `fleet status --can-start` and gets a straight yes or no with the main Mac's load named; `fleet status` shows how many lanes a new caller may take; and with the main Mac busy or every worker lane full, `fleet exec`, `fleet exec --detach` and `fleet test` wait or exit 120 with a fleet error instead of starting on the main Mac. Fili can then say again: "The fleet knows when this Mac is full."

Demo by: agent (the shipped gate was accepted on its proofs; command-line output with exact checks, nothing to judge by feel)

Supporting (built here though neither the demo nor the acceptance sentence needs it):
- Live proofs that hold on a busy day: all but `tests/proof_fair_placement.sh`, which failed in review, passed when last run, but they time steps by the clock or read a shared fleet once, so they can send this gate back again. It is more than the plan for `detach-and-fast-tests` expected of this gate.
- The probe's count of running lanes: without it `fleet status` can offer a lane whose stopped job is still tearing down.
- `fleet stop` during a queued job's hand-off: without it a lane can be left running that nothing tracks. The old attack list already promised this.

Decided at approval: the four live proofs also get the interrupt handling `detach-and-fast-tests` shipped, so a stopped proof leaves no job holding a worker for 25 minutes. It changes nothing for users and costs one task. Not taken: leaving it to the red lane.

What broke:

- From the source `regression-driver-load-guard`: two proofs failed, both shared with `detach-and-fast-tests` (detached jobs and `fleet wait --any`): the reaper test in `tests/test_detach.py`, and `tests/proof_detach.sh`. That gate repaired both.
- Found in review, load 40 to 88: `tests/proof_fair_placement.sh` failed. It counts a worker's free threads without the ones lanes have reserved, saw 22 where there was room for about one shard, and so its two runs took turns.
- Not in the source and no cause of its failures, found by reading the code: since `lane-env-hygiene`, `lane_active` in `worker/lane` counts a stopped lane while its session still runs its teardown script; the worker probe in `fleet_lib/probe.py`, written to count the same way, does not.

- [ ] Start only when `docs/done/detach-and-fast-tests.md` exists on this branch; otherwise stop and say that gate must ship first. Then run `tests/test_detach.py` and `tests/proof_detach.sh`; a failure there stops this gate and goes to `/serial-build:intake` against that one. Nothing of its repair is redone here.
- [x] `fleet_lib/probe.py`: count every lane folder whose tmux session is alive, whatever its state, and one `starting` for under 600 s with no session, as `lane_active` does. Start no process per folder: match `lane-<id>` in the session list with a shell `case`, find the `starting` folders with one `grep -l`, and read `created_epoch` only for those. The workers hold about 170 finished folders each, and one `grep` per folder took the probe past its 5 s limit on i9b, which makes a healthy worker read as unreachable. Time the old and new scripts on both workers; the new one must not be slower. Workers need no `fleet up`.
- [x] `tests/test_stale_lanes.py`: a `stopped`, `done` or `failed` lane with a live session is counted, one without is not; the 200-folder test has mostly `stopped` folders; and one test runs the same folders through the probe and through `lane_active`, so the two cannot part again (source a copy of the runner in the test's home, as in `bash -c '. "$0" features >/dev/null; lane_active x' <home>/.fleet/bin/lane`; the stand-in `tmux` answers `has-session` from the same list as `list-sessions`).
- [ ] `placer` in `fleet_lib/detach.py`: from the moment `lanes.dispatch` is called until the process exits, a SIGTERM or SIGINT only sets a flag; the handler takes no lock and makes no SSH call. Before that it acts at once, as now.
  - The main flow acts on the flag once the hand-off has ended, however it ended. When a lease in an active state exists (saved normally, or by a start that got no clear answer), it stops that lane on its worker and the handle ends as `stopped` (121); when none exists, it writes `stopped`. If the worker cannot be reached, the record stays a lane, so `fleet wait` and a second `fleet stop` still work on it.
  - The flag is checked last after the record is saved, with both signals blocked from that check to the exit, so a later `fleet stop` finds the process gone and stops the lane itself.
  - A hand-off to this Mac: `fleet stop` on a `local` record with no `wrapper_pid` yet waits up to 10 s for it, then signals it. Otherwise `fleet stop` still prints `stopping` and returns at once.
  - Tests in `tests/test_detach.py`, forced with events: a stop between the worker's start and the saved lease; a stop during a start that then times out; a stop on a local record before its wrapper has written its pid. Each finds no lane and no process left.
- [ ] `tests/proof_load_guard.sh`. The three refusals: no `waiting for` line and under 120 s, instead of 10 s. The yes must name the load too. New, under the low limit: each of the three commands with `--wait-max 5s` and a job that would write a marker file. Attached `fleet exec` and `fleet test` say `this Mac is busy` and `waiting for`, then exit 120 `main_mac_busy`; the detached one prints a handle whose `fleet wait` exits 120 `main_mac_busy`; no marker appears.
- [ ] `tests/proof_exec_queue.sh`, on a full fleet:
  - `fill` starts sleepers of 4 threads while one fits, then of 1 thread, until `fleet place --fresh` finds no host for a 1-thread job, and runs before every try of the three steps below. Each has `--remote-only --wait-max 0`, so none is ever queued; exit 120 only means no room. Sleepers last 25 minutes and are stopped in parallel. One deadline covers it all: 20 minutes from the first sleeper to the last one stopped; past it the script fails, saying how many sleepers it started and how long that took. Its header says other sessions' new runs wait meanwhile.
  - The figure: `fleet place --fresh`, the figure, `fleet place --fresh` again. It fails only when both placements found no host and the figure was not 0 ("may take 0 of 0"); otherwise it is another try.
  - The refusal, attached and with `--detach`: exit 120 with `FLEET-ERROR 120 nothing_fits` (`main_mac_busy` fails: a busy Mac would hide a run that tried to start here), no `waiting for` line, under 120 s, no handle printed.
  - The wait: an attached `fleet exec`, a detached one and a small `fleet test`, each with `--wait-max 30m`. Each says `waiting for a lane` within 2 minutes (polled) for a reason that names a full worker, never this Mac's load. Then the sleepers stop and all three finish on a worker (`fleet wait --timeout 35m`).
  - Tested jobs ask for `--cpus 1`. One that ran on a worker too early spoils the try, since a lane was free: the step's other jobs are stopped and it is tried again, at most 5 times. One that ran on this Mac, or `running here` on stderr, fails at once.
  - The last check (the figure is at least 1 again) waits up to 10 minutes, not 60 s.
- [ ] `tests/proof_stale_lanes.sh`: wait up to 30 minutes, not 5, for a worker with two free lanes, then keep other sessions out of both checks.
  - The lost leases: the sleeper, both leases and `fleet probe` use a state folder of the script's own (`FLEET_STATE` in its temp folder, holding copies of only `known.json` and `hosts/*.json`, never `keys`; `FLEET_NO_WATCH=1`). Threads in use on the worker read 2 before the probe and 0 after. The cleanup stops the sleeper with that same state before deleting it.
  - The count: one `fleet exec` on the worker runs the probe's own script (`probe.PROBE_SCRIPT`, written into the throwaway clone) with `HOME` set to a temporary folder there, whose `.fleet/lanes` holds only a `running` folder with no session: 0. With a copy of this lane's own folder (its session is alive): 1. With that copy's state changed to `stopped`: still 1. The lane removes the folder; nothing is written into the worker's real lanes folder.
- [ ] `tests/proof_fair_placement.sh`:
  - Take `lanes_for_new_caller.free` after a fresh probe and wait up to 30 minutes for at least 8. Each of the two runs asks for that many shards of 2 threads, at most 14, not half as many: the figure counts one-thread lanes, so this many always want at least all the room, and a run that ignores its share leaves the other waiting or breaks the half-the-fleet check.
  - Step (1): each test sleeps 20 s, not 5. A try in which either run says `waiting for a lane` before its first shard starts does not count: other sessions took the room, or one run took it all. Wait for 8 again and repeat, at most 5 times, then fail naming both causes.
  - Step (3): the holding run lasts at least 20 minutes and is started again if it ended; wait up to 10 minutes for its first shard; at most 6 tries. After every try, `running here`, a shard on this Mac, or any exit but 0 and 120 fails at once; only exit 0 with every shard on a worker is another try.
- [ ] All four live proofs changed here handle an interrupt as `tests/proof_detach.sh` does: its HUP/INT/QUIT/TERM traps (the cleanup's too), `starting` and `started`, and `apart` for every `--detach` start and background run (`exec`ed, so `$!` stays the run's own pid). `tests/test_proof_detach_interrupted.py` also interrupts `tests/proof_exec_queue.sh` in a sleeper's start and a waiter's, and the starts in `tests/proof_stale_lanes.sh` and `tests/proof_load_guard.sh`: every job started is stopped.
- [ ] Show that the live proofs still catch what they guard. In a scratch clone, break the product one way at a time, see the script that guards it fail, and list the results in the commit message: `--wait-max 0` ignored; the load check skipped, for each of the three commands; `--can-start` always yes; `fleet exec`, `fleet exec --detach` and `fleet test` running here on a full fleet, once with the load under the limit and once over it; the figure stuck at 0 and at 1; a rebooted worker's lease kept; the probe counting a folder with no session, and not counting a stopped lane with one; one run taking all it wants, with the figure between 8 and 16 and on an empty fleet.
- [ ] `docs/tech/architecture.md`, in "A probe reconciles the leases of the worker it reached": the probe counts a lane while its session is alive, whatever its state, the same rule as `lane_active`.
- [ ] Run every command of the Proof block on the running product, the break step's included, and fix what the run shows. Run the four live proofs changed here twice in a row, once with the main Mac's load above 12 (its limit of 1.5 per core) and once while a whole-suite `fleet test` from another checkout uses the fleet. Stop every process they started before the next task.
- [ ] Run /serial-build:red on this gate, from a fresh session and never the builder's; its fixer fixes every red finding it reproduces.

Proof (the commands done will re-run; each must pass before the gate ships):

    uv run --group dev pytest -q tests/test_load_guard.py tests/test_exec_queue.py tests/test_stale_lanes.py tests/test_detach.py tests/test_status.py
    shellcheck bootstrap.sh fleet worker/lane tests/proof_detach.sh tests/proof_collect_cache.sh tests/proof_fair_placement.sh tests/proof_load_guard.sh tests/proof_exec_queue.sh tests/proof_stale_lanes.sh
    sh tests/proof_load_guard.sh
    sh tests/proof_exec_queue.sh
    sh tests/proof_stale_lanes.sh
    sh tests/proof_detach.sh
    sh tests/proof_fair_placement.sh
    ./fleet test -q --remote-only --timeout 40m --wait-max 30m -- tests

These are the old entry's commands. The whole-suite line has longer limits, because `--timeout` counts the wait for a lane, and `--remote-only`, so it cannot pass on the main Mac alone. Two checks are looser: a refusal may take up to 120 s, not 10, if it prints no waiting line; and the count of session-less folders runs the probe's script on the worker, not `fleet probe`. `tests/proof_load_guard.sh` holds the owner's break step: no worker and a busy main Mac give a fleet error naming the load, attached and detached.

Manual: in the stage demo, restart a worker holding lanes; once it answers, `fleet status` shows its threads free, old lanes lost, and a `fleet exec` goes to it.

Tried to break (the red lane attempts at least these):
- A lane stopped while its `.fleet/lane-post.sh` runs: counted until its session ends, never after. Hundreds of finished folders: the probe stays inside its limit.
- Each changed live proof on a loaded main Mac and while other sessions fill and free lanes: it passes or names the full fleet. Interrupted, it leaves no job, lane or folder. Against a product broken as listed above, it fails.
- The load read failing (exception, negative, not a number): `--can-start` exits 2, a local run goes with one line. The limit zero, negative or text: a config error, from `--can-start` too.
- Two callers reading `--can-start` or the figure in the same second, or two local runs starting then: the second counts the first; so do detached runs and a run's own shards here, but not a stopped first try. Two test runs that ignore the figure still get only fair shares.
- A worker rebooting under lanes; an unreadable boot time; a lane started the second it booted, or during the probe; a worker clock minutes off: no live lane dropped, no lane from before the boot kept.
- A full fleet with `--remote-only`, `--here`, `--wait-max 0`; a lane freeing the second the wait begins is taken; two queued callers, one lane freeing: one takes it, neither runs here. The only worker going unreachable: the job runs here after the load check, and says so.
- A waiting detached job: `fleet stop` at any moment, the hand-off included, leaves no lane, process or held lock; SIGKILL on its background process reads as lost.
- An older fleet's run record in `test-runs/active/`, or a detached job from before the upgrade: still counted, still collected, its old `tree` folder removed.
- The owner's break step: a run placed the second a restarted worker answers goes to it; the answer flips exactly at the limit; with every lane full, nothing starts here; `--wait-max 0` exits 120 without waiting; no worker and a busy main Mac give a fleet error naming the load, attached or detached.

Blocking open questions: none

New open questions (written to docs/open/ on approval): none

Review: stopped after the second pass, the most this project allows. Pass 1 (3 reviewers): 15 major and 8 minor findings, folded. Pass 2 (the fold only): "Fold and approve", 2 major and 1 minor, folded with the reviewer's own text. At approval, one pass on what `detach-and-fast-tests` changed: "Fold and approve", 1 major, folded.
