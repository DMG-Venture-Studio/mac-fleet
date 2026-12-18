# held-shards-wait-max

When a `fleet test` run has already run some of its shards (the pieces its tests are split into) and the rest are held back because they were beyond its fair share of the workers, and another run takes the lanes this run freed, the held shards wait for a lane again under what is left of `--wait-max`, the limit on how long a run waits for a lane. If that runs out, the run exits 120 (`FLEET-ERROR 120 nothing_fits`): the tests that ran are reported, the held ones are counted "not run". Should held shards be bound by `--wait-max`, run here on the main Mac, or keep waiting until `--timeout`?

It matters because a run that was half done ends with the same exit and message as a run that never started, and the user must rerun to cover the tests it did not run. The red-fixer raised it while making the owner's structural change to fair-test-placement, after the red lane's last allowed round on that code, so no red finding covers it.

Recommendation: keep the limit, so a busy fleet never makes a run wait longer than the user asked or fall back to the main Mac, and have the summary's first line say how many tests ran and how many were held and not run, so a partial run reads as partial. It costs one line of output and changes no placement.
