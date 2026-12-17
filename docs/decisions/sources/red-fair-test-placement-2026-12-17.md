# Source: the red-breaker agent's output for fair-test-placement, 2026-12-17

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for fair-test-placement cites it.

---

I found four failures in the fair-share and waiting logic, and wrote a failing test for each. A note on the environment first: this machine can't open pseudo-terminals, so tmux can't start lanes on the fake workers. The project's own lane tests fail the same way here (for example `test_a_run_waits_for_a_lane_then_runs_on_the_workers`). None of my four tests depends on a lane actually starting: they check placement decisions, exit codes, `share_shards` or the wait loop. Each fails here for the reason given, and passes once fixed whether or not lanes can start. I ran them outside the sandbox because uv's cache and tmux are refused inside it.

## Findings
- red-fair-ram-busy-pool: a run alone on the fleet waits out `--wait-max` and exits 120 with nothing run, even though one worker has two lanes free, because a second worker that is short of free RAM for the suite's `ram_gb` is counted in its share as if its lanes were usable. Adding that worker makes `fleet test` hang where it would otherwise have run at once.
  Kind: the fair-share pool counts lanes placement will refuse.
  Test: tests/test_red_fair_ram_busy_worker_blocks_lone_run.py. Reproduce: `uv run --group dev pytest tests/test_red_fair_ram_busy_worker_blocks_lone_run.py -q -p no:cacheprovider`.
  Seen: `fleet: FLEET-ERROR 120 nothing_fits: no lane came free within 3s (w1: no free lanes (0 running, 2 starting, capacity 2); w2: 3 GB free, job needs 8)`.
- red-fair-serial-outside-share: two runs start together on a suite with a `serial`-marked test. The first places its share of 2 lanes, then puts its serial shard on a third lane outside that share. The second run is still owed 2 lanes but only 1 is free, so it places nothing. With `--wait-max 0` it exits 120; with the default limit it waits until the first run's shards end. That breaks the acceptance sentence. A control run without the serial test passes.
  Kind: a run takes lanes beyond its counted share.
  Test: tests/test_red_fair_serial_shard_outside_share.py. Reproduce: `uv run --group dev pytest tests/test_red_fair_serial_shard_outside_share.py -q -p no:cacheprovider`.
  Seen: `fleet: FLEET-ERROR 120 nothing_fits: no lane came free within 0 (w1: no free lanes (0 running, 2 starting, capacity 2); w2: no free lanes ...)`.
- red-fair-wait-max-twice: `--wait-max` limits the collection's wait and the shards' wait separately, so one run can wait about twice the limit. With the stop check's `--wait-max 5m`, a session could be held for about ten minutes.
  Kind: the wait limit is not carried across a run's waits.
  Test: tests/test_red_fair_wait_max_counted_twice.py. Reproduce: `uv run --group dev pytest tests/test_red_fair_wait_max_counted_twice.py -q -p no:cacheprovider`.
  Seen: `AssertionError: (6.884839773178101, 7.093754053115845)`: 6.9 s waited against a 4 s limit.
- red-fair-finished-placer-claims-share: a run that has finished placing keeps its record as `placing` with all its planned shards. A run arriving later gets half the pool and leaves a free lane idle while the first run holds only one lane. The newcomer gets 2 shards where 3 lanes are free and nobody else wants them.
  Kind: a run's claim outlives its placing.
  Test: tests/test_red_fair_finished_placing_still_claims_share.py. Reproduce: `uv run --group dev pytest tests/test_red_fair_finished_placing_still_claims_share.py -q -p no:cacheprovider`.
  Seen: `assert ((2)) >= 3` on `share_shards`.

## For intake, not findings
- **First line out of order:** without `-q`, with a dirty working tree and every worker unreachable, the first stderr line is `fleet: sending your working tree as ...`, and `fleet: running here: no worker reachable` comes second. The docs say "the first stderr line, even under -q, is `fleet: running here`". Under `-q`, the more-than-50 MB untracked-files warning would also come before it, because the snapshot is taken before the decision to run here. This is ordering and wording only.
- **Local split goes one over its bound:** with serial tests and a thread budget equal to `--cpus` (for example `$FLEET_CPUS=2 --cpus 2` inside a lane), the run starts one parallel shard plus the serial shard at the same time. That is 2 processes and 3 threads against a bound of 1 process and 2 threads. The overshoot is small; a test would also have to prove the two run at the same time to survive a fix that runs them one after the other.
- **Hand-off fallback is unbounded:** shards whose hand-off fails run here all at once, each with up to `os.cpu_count()` threads, with no overall limit. For example, 8 shards × 4 threads land on an 8-thread Mac. The plan keeps this "as today", so it is outside this gate, but it contradicts "never swamp this Mac".
- **Mixed `--cpus`, fragmentation:** when the second run's `--cpus` is more than half a worker's threads, the first run's 1-thread shards spread across workers and leave no single worker enough free threads for the second run. It needs that unusual setup (`--cpus 8` on 8-thread workers).
- **`whole_here` inside a lane:** when collection fails here, `whole_here` exports `FLEET_CPUS=os.cpu_count()` instead of the lane's `$FLEET_CPUS`. It only matters if the suite reads `$FLEET_CPUS` itself.

## Attempts that found nothing
- Every worker busy but reachable: covered by the builder's test (waits, then 120, nothing here). On reading, the pool equals what's free when no other run is counted.
- Every worker unreachable: scratch run; goes here with the notice, split locally. Line order is under intake.
- A worker dropping during a wait: `_until_room` re-probes and `outcome` sends the run here; covered by the builder's test.
- `--wait-max 0`, negative, malformed: `parse_duration` only accepts plain numbers with s/m/h; the builder's tests cover 0, `-5m`, `soon` and an empty value.
- `--wait-max 1m` with `--timeout 2s` and busy workers (scratch run): exit 124 after 2.03 s, with the waiting line kept under `-q`.
- A cancelled wait: SIGTERM is mapped to KeyboardInterrupt, reservations are released and the record is removed in `finally`; builder's test.
- A killed run's record: `records()` drops records of dead processes and `all_leases` drops reservations of dead processes.
- Three runs at once: `max_min` over three equal runs gives equal shares.
- A 1-shard or `--here` run beside a full run: `local` records aren't counted; a planned 1-shard run leaves the full run the rest.
- The stale-collection retry counting itself twice: it removes its record before retrying and carries `waited_s` forward.
- `--cpus` above every worker's threads, and Docker beside a busy worker that has it and a free one that doesn't: misfit and capacity kinds are routed correctly on reading; builder's tests.
- A run inside a lane: goes here, and `run_local` is bounded by `$FLEET_CPUS` (serial case under intake).
- Two runs in the same second with no serial tests: both get their share (my control run passed).

## Files written
- tests/test_red_fair_ram_busy_worker_blocks_lone_run.py
- tests/test_red_fair_serial_shard_outside_share.py
- tests/test_red_fair_wait_max_counted_twice.py
- tests/test_red_fair_finished_placing_still_claims_share.py

All four are in `/tmp/claude-501/serial-build-501/1984470028/red-clones/run/tests/`.
