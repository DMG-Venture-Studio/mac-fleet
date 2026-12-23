# fleet exec waits for a lane when the workers are full, instead of running on the main Mac

Date: 2026-12-17. Fili answered the open question `exec-fallback-when-workers-full`: "Yes on the blocked or full, it should act like a queue". The recommendation is taken as written; it is built in the gate `driver-load-guard`.

## Decided

**A full or blocked fleet makes `fleet exec` wait, not run here.** When at least one worker is reachable but has no free lane for the command, `fleet exec` queues: it prints one waiting line saying what it waits for, and starts on the first worker lane that frees, the way `fleet test` waits. It buys a main Mac that never takes a session's heavy work just because the workers are busy, which is what drove it to a load of 180 after both workers restarted; it costs the caller waiting time where it used to get an immediate local run.

**The wait has a limit and a way out.** `fleet exec` takes `--wait-max`, as `fleet test` does: when no lane frees in time it exits 120 with a fleet error, and a caller that would rather run here at once passes `--here`. `--remote-only` keeps its meaning: never run here, even when no worker is reachable.

**A detached job queues the same way.** `fleet exec --detach` still returns its handle at once; the job waits for a worker lane rather than starting on the main Mac, and `fleet wait` reports it as waiting until it starts.

**It still runs here when no worker can take it at all.** With no worker reachable, or every reachable worker a misfit for the command (wrong architecture or tools), `fleet exec` runs on the main Mac and says so in one line, so the fleet stays optional (see `project-scope`).

Amended 2026-12-23 by `sandboxed-fleet-refuses`: when it is Claude Code's sandbox that keeps the command from the workers, `fleet exec` stops with a fleet error instead of running here.

## Rejected

- Running on the main Mac whenever the workers are full (today's behaviour): it overloads the main Mac exactly when the fleet is busiest, and callers already work around it with `--remote-only` every time.
- Giving up at once when the workers are full (today's `--remote-only`): the caller has to poll and retry; a queue does that for it.

## Reopens if

Waiting callers routinely hit `--wait-max` while the main Mac sits idle: then a run here, gated by the main Mac's own load check from `driver-load-guard`, may beat waiting.
