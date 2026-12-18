# Source: the red-breaker agent's output for fair-test-placement, 2026-12-17

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for fair-test-placement cites it.

---

I found two regressions, both introduced by the latest fix (390cb7f). When a run with `serial`-marked tests gets a share of one lane, it now packs every test into one shard and marks that shard serial. Both tests pass on the code from before that fix (6b4ad98) and fail at 390cb7f.

## Findings
- red-fair-d2-one-lane-share-drops-xdist: on a pytest-xdist suite with `--cpus 4`, a run whose fair share is one lane (two runs on two free lanes, or one run with one lane free) runs every test in one shard with one CPU and `-n 0`, though its lane holds four threads. Its parallel tests run one at a time, about four times slower than its share allows, so the acceptance's "both finish on the workers in about their fair time" is false. Before the fix the same run ran its parallel tests with four processes.
  Kind: a one-lane share runs and records every test as serial.
  Test: tests/test_red_fair_d2_one_lane_share_drops_xdist.py. Reproduce: `uv run --group dev pytest tests/test_red_fair_d2_one_lane_share_drops_xdist.py -q -p no:cacheprovider`.
  Seen: `assert max(s.cpus for s in par) == 4` ... `where 1 = max(...)`.
- red-fair-d2-one-lane-share-records-all-serial: after a run with a one-lane share, the last-run file that `fleet test --rerun-failed` reads lists every test as serial-marked, not only `test_alone`. Rerunning the failures then runs tests that are not marked serial (here `test_broken`) as serial: one process on one lane, never split.
  Kind: a one-lane share runs and records every test as serial.
  Test: tests/test_red_fair_d2_one_lane_share_records_all_serial.py. Reproduce: `uv run --group dev pytest tests/test_red_fair_d2_one_lane_share_records_all_serial.py -q -p no:cacheprovider`.
  Seen: `AssertionError: ['pkg/tests/test_io.py::test_lane_env', 'pkg/tests/test_math.py::test_even[0]', ...] == ['pkg/tests/test_io.py::test_alone']`.

## For intake, not findings
- In the one-lane case `place()` returns early, so the run never prints its "N of M shards fit on the workers now; packing into N" line. That is wording only.
- In this sandbox, tests that start a fake worker in tmux fall back to running here ("Operation not permitted" creating the tmux socket, or "fork failed: Device not configured" outside the sandbox). That also makes `test_two_runs_started_together_both_get_workers_and_neither_over_its_share` fail here. It is this environment, not the product.

## Attempts that found nothing
- The earlier red test (`tests/test_red_fair_d1_serial_floor_over_share.py`): run at 390cb7f, passes.
- All 14 `BEYOND_CASES`, the cases checking that a run never takes a lane beyond its share (with and without serial tests, beside unplanned and planned runs, one, two and three lanes): run, all pass.
- Read through: the serial shard takes a reserved parallel lane when its own lane is refused and the share is larger than the parallel shards (`room > target`). After `placed.pop()` the parallel shards are repacked into fewer and each reserved lane is given to exactly one shard. No lane is left unused or used twice.
- Read through: a share exactly equal to the number of parallel shards wanted, with serial tests. The serial shard takes the last parallel lane, the rest are repacked into one fewer shard, and every test id is kept.
- Read through: a suite of serial tests only (`targets = shards[:1]`, `serial = None`). This path is unchanged by the fix and keeps the one-lane path.
- Read through: shard id files after `_pack_together`. `start()` rewrites `shard-1.ids` with every id, so no test is lost.

## Files written
- /var/folders/sf/wn616q4x1hzcvvxv1gkhmvlr0000gn/T/serial-build-501/1984470028/red-clones/run/tests/test_red_fair_d2_one_lane_share_drops_xdist.py
- /var/folders/sf/wn616q4x1hzcvvxv1gkhmvlr0000gn/T/serial-build-501/1984470028/red-clones/run/tests/test_red_fair_d2_one_lane_share_records_all_serial.py
