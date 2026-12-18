# Source: the red-breaker agent's output for fair-test-placement, 2026-12-17

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for fair-test-placement cites it.

---

## Findings
- red-fair-d1-serial-floor-over-share: when two `fleet test` runs start together on two free lanes and one run has `serial`-marked tests, that run takes both lanes and the other gets none (exit 120 with `--wait-max 0`; with the default limit it waits until the first run's shards end). That makes the acceptance sentence false: both runs do not get worker shards before either's first shard ends, and one run takes more than its share.
  Kind: a run takes lanes beyond its counted share.
  Test: tests/test_red_fair_d1_serial_floor_over_share.py. Reproduce: `uv run --group dev pytest tests/test_red_fair_d1_serial_floor_over_share.py -q -p no:cacheprovider`.
  Seen: `fleet: FLEET-ERROR 120 nothing_fits: no lane came free within 0 (w1: no free lanes (0 running, 2 starting, capacity 2))` / `assert 120 != 120`.
  Cause: the fix in ac2220a calls `share_now(..., least=2 if serial else 1)`. The fair split of 2 lanes between 2 runs is 1 each, and `least=2` raises the serial run to 2. `_try_place` then places 1 parallel shard, and `_reserve_serial` finds the second free lane, so the serial shard gets a lane of its own. The code already has a fallback that puts the serial shard next to a parallel shard on the same lane; using it here would leave the other run its lane. Whenever the runs' shares, after this floor of two, add up to more than the free pool, the same thing happens. With 3 runs on 3 free lanes, one of them serial, one run gets nothing.
  Control: I ran the same test in a copy of the workspace with run A started as `-m "not serial"`. It passes, and run B gets its lane.

## For intake, not findings
- When I ran the suite in this sandbox, `test_a_run_waits_for_a_lane_then_runs_on_the_workers` and `test_two_runs_started_together_both_get_workers_and_neither_over_its_share` in `tests/test_fair_placement.py` failed. The cause is the sandbox: it refuses to let tmux create its socket (`error creating .../tmux-501/default (Operation not permitted)`). This is not a product bug.

## Attempts that found nothing
- The wait limit spread across the collection wait and the shard wait (aaef04a): I read `_until_room`. Each wait's budget is `wait_max - waited_s`. The last nap is counted when a wait succeeds. `--wait-max 0` refuses before it waits at all. A StaleCollection retry carries `waited_s` over through `carried_waited_s`. I found no route where a wait is counted twice or missed.
- `_until_room` setting a placed run's record back to `placing` after a wait: it only does so when `state == "waiting"`, and a successful placing has already written `placed`. So the record is not counted again.
- The pool against placement's own check (b1a8090): I read `pool_slots` against `_reject` and `cpu_busy`. When the probe already counted a held lane, the pending count goes negative after subtracting it, but that adds the held lane back correctly. Thread usage is `max(cpu_used, running+pending)`, which matches placement. A lane held on a worker short of RAM is still not counted as free, which errs on the safe side. The loop bound of `capacity + hl` cannot be exceeded while `_reject` checks free lanes.
- A run's claim ending when its placing ends (771e4d8): the record goes to `placed` in the same lock hold as the reservations. A placed run is left out of `counted`, and its leases count as used through the pending count, so a newcomer gets every free lane. A collection lane (`test.collect`) is not counted among a run's shard lanes. A cancelled or failed run's record is removed in `main`'s `finally`.
- The serial shard placed in the same lock hold (ac2220a): when the parallel placing falls short, only the parallel reservations are removed, and the serial shard has not been reserved yet. When the shards are repacked to fewer, the serial shard's ids file gets a new index that does not collide with a parallel shard's file, and `start()` writes it again. A suite whose tests are all serial goes through the `targets = shards[:1]` path with `serial=None`, which is fine.
- The four earlier red tests and `tests/test_fair_placement.py`: 76 passed. The only 2 failures are the tmux sandbox ones listed above.

## Files written
- tests/test_red_fair_d1_serial_floor_over_share.py (absolute: /var/folders/sf/wn616q4x1hzcvvxv1gkhmvlr0000gn/T/serial-build-501/1984470028/red-clones/run/tests/test_red_fair_d1_serial_floor_over_share.py)
