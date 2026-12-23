# A busy main Mac with no free worker refuses fleet runs; `--here` runs them at once

Date: 2026-12-17. Answered by Fili at the approval of the plan for `driver-load-guard`, on the open question `no-worker-busy-mac` with the plan's recommendation.

## Decided

**With no worker able to take it and the main Mac over its load limit, a fleet run waits, then refuses.** `fleet exec`, `fleet exec --detach`, `fleet run --wait` and `fleet test` wait up to `--wait-max` for the load to drop or a lane to free, then exit 120 with `fleet: FLEET-ERROR 120 main_mac_busy: load <load1> on <cpus> cores is over <limit>; --here runs it here now`. Today such a run starts on the main Mac at once.

**`--here` runs the work on the main Mac at once, with no load check.** The caller who needs the work done now still can, by asking for it.

**The floor in CLAUDE.md is reworded** from "a session that cannot reach a worker runs the work locally and carries on" to "a session that cannot reach a worker runs the work locally, at once with `--here` when the main Mac is busy, and carries on". The fleet stays optional: nothing needs a worker, but a busy main Mac is no longer loaded further without the caller asking.

What it buys: the gate's acceptance sentence, "The fleet knows when this Mac is full", and its break step (no workers and a busy main Mac give a fleet error naming the load). What it costs: a session that relied on fleet silently falling back to a busy main Mac now gets exit 120 after `--wait-max` and must rerun with `--here` or run the command itself.

## Rejected

- Run here once `--wait-max` passes: it keeps the old floor word for word, but a busy main Mac still gets the run, so the gate's acceptance sentence and break step do not hold.

## Reopens if

Sessions regularly hit `main_mac_busy` with no worker in reach and rerun with `--here` anyway: then the wait only adds delay, and the fallback should run here after a short wait instead.

## Owner's answer

Fili, 2026-12-17, verbatim: first "approved" (the plan), then, asked this question with the recommendation above, "yes".
