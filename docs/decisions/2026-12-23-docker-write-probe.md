# A passing Docker write check is believed for 900 s, a failing one for 60 s

Date: 2026-12-23. Decided by the build of `lane-env-hygiene` on the rule its approved plan set.

## Decided

**A worker's Docker engine is checked for writing at most every 900 s while it passes, and again at the next probe 60 s after it fails.** The plan said: cache a pass for 300 s if the warm check's median is under 1 s and a check every 300 s does not keep OrbStack's engine from idling, otherwise 900 s. The warm median is 0.23 s on i9a and 0.39 s on i9b (source `docker-write-probe-measurements`), but idling could not be observed with other sessions' containers running, so the second condition is not shown and the longer time stands. Cost: an engine that stops taking writes can be given Docker work for up to 900 s after its last good check.

Before a worker's first check has finished, the older test stands (is there an engine socket), so a worker whose engine refuses writes may take one Docker shard in that first window.

## Rejected

- 300 s on the warm timing alone: the plan makes it depend on the idle observation too.
- Stopping the other sessions' containers to take the idle measurement: they are not ours to stop.

## Reopens if

A worker with no containers running is measured and a check every 300 s leaves OrbStack idle, or a run is given a Docker shard on a worker whose engine had stopped taking writes.
