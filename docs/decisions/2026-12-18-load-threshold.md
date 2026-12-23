# The main Mac's load limit ships as 1.5 per core, not yet measured

Date: 2026-12-18. Answered by Fili on the question the build of `driver-load-guard` raised when the measurement could not be taken.

## Decided

**`[local] load_max_per_core` defaults to 1.5, recorded as unmeasured.** The plan asked for the limit to be measured: `tests/measure_load_threshold.sh` runs k CPU burners (a stand-in for local drivers and stacks) for k = 0, 4, 8, 12, 16, 24, reads load1 per core once it settles, and times `git status` and `python3 -c pass`; the limit is the load per core of the last k where both stay within twice idle. It needs an idle baseline (load1 under 1.0), and the main Mac never got there: other sessions held it at load 7 to 10 for the script's 10-minute wait, so a number measured then would be wrong. Fili chose to ship the plan's stated default instead ("yes clear the hold and ship driver load guard", answering whether to ship with the 1.5-per-core limit recorded as not yet measured). On the M1's 8 cores that is a load of 12.

## Rejected

- Measuring in a session started when nothing else runs on the main Mac: right, but it would hold the gate until such a time comes; it can still be run later.
- Measuring on an idle worker: a different CPU from the main Mac's, so the number would not carry over.

## Reopens if

`tests/measure_load_threshold.sh` is run on an idle main Mac (source `load-threshold-measurements`), or a session's interactive commands are slow while `fleet status --can-start` still says yes.
