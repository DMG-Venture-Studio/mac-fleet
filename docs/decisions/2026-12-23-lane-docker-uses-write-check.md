# A lane is given the worker's Docker engine only when the recorded write check says Docker works

Date: 2026-12-23. Fili, at the stop after two rounds of red-lane fixes in the gate `lane-env-hygiene`. The red lane is the fresh agent that tries to break a gate before it ships.

Asked, verbatim: "Shall I take the structural fix, with the lane runner using the write check's recorded result instead of its own check?" The option offered as structural and recommended: "the lane runner stops judging the engine itself and uses the write check's recorded result; when that says no Docker, the lane gets no DOCKER_HOST and a 'no Docker engine here' line saying why; one decision in one place removes the class." The alternative offered: "accept the risk."

Fili answered, verbatim: "please". The session took that as yes to the recommended structural fix.

## Decided

**One check decides whether a worker has Docker, and a lane follows it.** The write check creates and removes a small volume on the worker's Docker engine and records the result, which already decides where Docker work is placed. The lane runner had a second check of its own, and three red runs in a row found an engine that one called down and the other handed to a lane: a dead socket file, a tcp address where nothing listens, and a socket that answers only errors. The lane runner now has no check of its own. When the record says no Docker, the lane gets no `DOCKER_HOST` and its log says `no Docker engine here` with the recorded reason, before the command runs.

**A lane never runs on a missing or outdated record.** Decided by the session, as the choice left the case open: when there is no record for the endpoint the worker's Docker context names now, or the record is older than the times in `docker-write-probe` (which sets how long a passing and a failing check are believed), the lane has the write check made, waits for it, and uses what it records. A lane therefore starts later by one check when the record is outdated: well under a second on an engine that answers, and longer, within the check's own time limits, on one that hangs.

**Cost: an engine that dies just after a passing check is still handed to lanes until that pass expires, up to 900 s.** Placement already carries the same cost. A socket file that is gone, or a context that now names another endpoint, is still noticed at once.

## Rejected

- Accepting the risk: a Docker test would go on failing on a connection error in a lane that never says the engine is missing.
- A third fix to the lane runner's own check: two checks of one fact can always disagree on the next kind of broken engine.

## Reopens if

Lanes are often handed an engine that died within the 900 s, or waiting for the check visibly delays lanes that do not use Docker.
