## Red

Red run: 2026-12-17, 17 attempts, 4 findings. Source: `red-fair-test-placement-2026-12-17`. Cut from `fe88063`. Cost: 8m 51s, 212k tokens.

- red-fair-ram-busy-pool: a run alone on the fleet waits out `--wait-max` and exits 120 with nothing run, even though one worker has two lanes free, because a second worker that is short of free RAM for the suite's `ram_gb` is counted in its share as if its lanes were usable. Adding that worker makes `fleet test` hang where it would otherwise have run at once. Kind: `the fair-share pool counts lanes placement will refuse`. Test: `tests/test_red_fair_ram_busy_worker_blocks_lone_run.py@bb46a06a264403fea4c276710f1bf1cfbf89bc05`. Reproduce: `uv run --group dev pytest tests/test_red_fair_ram_busy_worker_blocks_lone_run.py -q -p no:cacheprovider`.
- red-fair-serial-outside-share: two runs start together on a suite with a `serial`-marked test. The first places its share of 2 lanes, then puts its serial shard on a third lane outside that share. The second run is still owed 2 lanes but only 1 is free, so it places nothing. With `--wait-max 0` it exits 120; with the default limit it waits until the first run's shards end. That breaks the acceptance sentence. A control run without the serial test passes. Kind: `a run takes lanes beyond its counted share`. Test: `tests/test_red_fair_serial_shard_outside_share.py@a5c5ebaf8f835a30f2d494d0f5cebd784c1d839e`. Reproduce: `uv run --group dev pytest tests/test_red_fair_serial_shard_outside_share.py -q -p no:cacheprovider`.
- red-fair-wait-max-twice: `--wait-max` limits the collection's wait and the shards' wait separately, so one run can wait about twice the limit. With the stop check's `--wait-max 5m`, a session could be held for about ten minutes. Kind: `the wait limit is not carried across a run's waits`. Test: `tests/test_red_fair_wait_max_counted_twice.py@ed5fcadd2204d3dbd44f8839bfd78d6db73d2351`. Reproduce: `uv run --group dev pytest tests/test_red_fair_wait_max_counted_twice.py -q -p no:cacheprovider`.
- red-fair-finished-placer-claims-share: a run that has finished placing keeps its record as `placing` with all its planned shards. A run arriving later gets half the pool and leaves a free lane idle while the first run holds only one lane. The newcomer gets 2 shards where 3 lanes are free and nobody else wants them. Kind: `a run's claim outlives its placing`. Test: `tests/test_red_fair_finished_placing_still_claims_share.py@7661ee45777577d8eb6bc844768a30693163c569`. Reproduce: `uv run --group dev pytest tests/test_red_fair_finished_placing_still_claims_share.py -q -p no:cacheprovider`.

Attempts that found nothing:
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
