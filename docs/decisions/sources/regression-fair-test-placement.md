# Source: fair-test-placement stopped passing its proof

Recorded 2026-12-23 by the handoff. The done entry as it stood, then the failing output, verbatim.

---

## The done entry


Date: 2026-12-17

Stage: turbo

Summary: `fleet test` that never quietly runs a whole suite on the main Mac.

Proof:

    uv run --group dev pytest -q tests/test_fleet_test.py tests/test_fair_placement.py
    shellcheck bootstrap.sh fleet worker/lane tests/proof_detach.sh tests/proof_collect_cache.sh tests/proof_fair_placement.sh
    sh tests/proof_fair_placement.sh
    ./fleet test -q --timeout 10m --wait-max 5m -- tests

Tried to break: 32 attempts by the red lane over 3 run(s), raw output filed as red-fair-test-placement-2026-12-17, red-fair-test-placement-2026-12-17-2, red-fair-test-placement-2026-12-17-3; red lane cost: run 1: 8m 51s, 212k tokens; run 2: 4m 51s, 124k tokens; run 3: 3m 44s, 83k tokens; findings guarded by their own tests, which the suite runs, so their reproduce commands are not listed: red-fair-ram-busy-pool (a run alone on the fleet waits out `--wait-max` and exits 120 with nothing run, even though one worker has two lanes free, because a second worker that is short of free RAM for the suite's `ram_gb` is counted in its share as if its lanes were usable. Adding that worker makes `fleet test` hang where it would otherwise have run at once); red-fair-serial-outside-share (two runs start together on a suite with a `serial`-marked test. The first places its share of 2 lanes, then puts its serial shard on a third lane outside that share. The second run is still owed 2 lanes but only 1 is free, so it places nothing. With `--wait-max 0` it exits 120; with the default limit it waits until the first run's shards end. That breaks the acceptance sentence. A control run without the serial test passes); red-fair-wait-max-twice (`--wait-max` limits the collection's wait and the shards' wait separately, so one run can wait about twice the limit. With the stop check's `--wait-max 5m`, a session could be held for about ten minutes); red-fair-finished-placer-claims-share (a run that has finished placing keeps its record as `placing` with all its planned shards. A run arriving later gets half the pool and leaves a free lane idle while the first run holds only one lane. The newcomer gets 2 shards where 3 lanes are free and nobody else wants them); red-fair-d1-serial-floor-over-share (when two `fleet test` runs start together on two free lanes and one run has `serial`-marked tests, that run takes both lanes and the other gets none (exit 120 with `--wait-max 0`; with the default limit it waits until the first run's shards end). That makes the acceptance sentence false: both runs do not get worker shards before either's first shard ends, and one run takes more than its share); red-fair-d2-one-lane-share-drops-xdist (on a pytest-xdist suite with `--cpus 4`, a run whose fair share is one lane (two runs on two free lanes, or one run with one lane free) runs every test in one shard with one CPU and `-n 0`, though its lane holds four threads. Its parallel tests run one at a time, about four times slower than its share allows, so the acceptance's "both finish on the workers in about their fair time" is false. Before the fix the same run ran its parallel tests with four processes); red-fair-d2-one-lane-share-records-all-serial (after a run with a one-lane share, the last-run file that `fleet test --rerun-failed` reads lists every test as serial-marked, not only `test_alone`. Rerunning the failures then runs tests that are not marked serial (here `test_broken`) as serial: one process on one lane, never split).

Plan: the plan as shipped is filed as the decision source `plan-fair-test-placement-2026-12-17`.

Accepted: "Standing order of 2026-12-17 (Yes, build until exec-anywhere): the order brief the owner confirmed and the plan both say Demo by: agent, so the gate is accepted on its proofs: the red lane's record is clear and every command in the plan's Proof block passed at 38b0599b5996196f6a8a6bf93cc4f52f8cdef68d. No demo was run, and the owner did not run it."
Accepted by: Fili, through a standing order

Taken: wait-structural-misfit: "run here, split across local processes, with the first-line notice naming the misfit, because waiting cannot help and the local run is split, bounded and announced. It widens the roadmap's "runs here only when no worker is reachable or asked"." Taken on its recommendation under the standing order of 2026-12-17; not answered by the owner, who may overrule it through /serial-build:intake.
Taken: fair-share-cap-measurement: "decide max-min outright (it holds for any number of runs) and measure only that it meets the criterion with the small run planned first; a third review pass found this where pass 2 folded, so it is not folded again." Taken on its recommendation under the standing order of 2026-12-17; not answered by the owner, who may overrule it through /serial-build:intake.

<!-- ship-gate 2706342944-4816 -->

## The failing output

    FAIL: fair-test-placement: sh tests/proof_fair_placement.sh
        Traceback (most recent call last):
          File "<string>", line 22, in <module>
        AssertionError: one run had ended a shard before the other started any: {'A': 1798048988, 'B': 1798049002} {'A': 1798049000.375443, 'B': 1798049014.280113}
        run A: 8 shards on workers, share 4, started 1798048988, first ended 1798049000
        run B: 8 shards on workers, share 4, started 1798049002, first ended 1798049014
        FAIL: (1) the two runs did not share the fleet
    FAIL: fair-test-placement: ./fleet test -q --timeout 10m --wait-max 5m -- tests (ran once for detach-and-fast-tests, not run again; its output is above)
    Seen by the handoff: run B started 14 s after run A, after A's first shard had ended. The cause is not established; driver-load-guard changes fleet_lib/testrun.py, so check that first. The suite failure it shares is in the detach-and-fast-tests regression source.
