# mac-fleet: what it is, the first slice, and where things live

Date: 2026-12-16. Decided by Fili in the scoping interview. Source: the interview,
recorded verbatim under decision sources as `scoping-interview-2026-12-16`.

## Decided

**What it is.** Extra compute for Claude sessions on the owner's spare Macs, optional by design.

**The first slice.** Detached jobs and a faster `fleet test`, so sessions launch work and keep going.

**How gates ship.** Every gate is demonstrated by an agent and ships on its proofs once the attack finds nothing; the owner runs one demo per stage. Several gates may be in flight at once.

**Where things live.** The library in `fleet_lib`, the lane runner in `worker`, the plugin in `plugin`, tests in `tests`.

## Rejected

- The owner demonstrating every gate: too many stops for work that has nothing to judge by feel.
- The owner demonstrating only the database template and the overnight runs: the owner chose agent demos throughout.
- One gate at a time: the owner chose several in flight.

## Reopens if

A gate that needs judgement by feel, or a change that touches the owner's machines in a way they would want to watch.
