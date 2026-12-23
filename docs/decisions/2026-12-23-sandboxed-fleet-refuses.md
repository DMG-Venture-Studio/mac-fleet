# A fleet run blocked by Claude Code's sandbox stops with an error, instead of running on the main Mac

Date: 2026-12-23. Fili, answering a list of recommendations that held this one: "agreed to all, coordinate please." Source: `fleet-currency-and-consumers-2026-12-23`. Built in the gate `consumer-ready`.

## Decided

**A fleet command that the sandbox keeps from the workers runs nothing and says how to fix it.** Claude Code can run a session's commands in a sandbox that hides `~/.ssh` and blocks network connections. There, fleet may not start at all; where it does start, every worker looks unreachable, so by today's rule the work runs on the main Mac with a line blaming the workers. Fleet instead exits with a `fleet: FLEET-ERROR` line that names the sandbox and the ways on. It buys heavy work that goes to the workers after one retry; it costs the session that retry.

**It rests on that behaviour, not on the count it was proposed with.** The request gave the sandbox as the cause of about 1,312 failed placements from the prove-land project. Fleet's own log says otherwise: those were the worker i9b timing out, nearly always while the worker i9a had too few CPU threads free. How often the sandbox blocks fleet is not known, so this change is not expected to win those placements back.

**The fleet stays optional.** The error is for a caller that can fix it in one step. A session that may not leave the sandbox runs the command itself, or passes `--here`, and carries on (see `project-scope`). When it is built, the floor in CLAUDE.md that a session which cannot reach a worker runs the work locally gains this exception: when the sandbox is what blocks fleet, the session first reruns the fleet command outside it, and runs the work locally only if it may not. A worker that is really unreachable changes nothing: fleet falls back as before.

**Fleet never changes a user's settings and never approves its own way out of the sandbox.** It names the setting; the user adds it. Running outside the sandbox still goes through Claude Code's own permission check.

This narrows one point of `exec-queues-when-workers-full`: "no worker reachable" no longer includes "this command was not allowed to try".

## Rejected

- Falling back to the main Mac with a clearer line: the work still lands on the Mac the fleet exists to relieve.
- Fleet adding itself to the sandbox's exceptions: that loosens a user's security setting without their say.

## Reopens if

Fleet mistakes a worker that is really down for a sandbox block, or sessions that cannot leave the sandbox keep hitting the error and rerunning with `--here`.
