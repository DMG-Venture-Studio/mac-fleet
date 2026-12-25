# The live proof of fleet-stays-current may update one idle worker at every handoff

Date: 2026-12-25. Fili, asked "Do you approve the fleet-stays-current plan with all three recommendations?", this being the first of them, answered, verbatim: "yes i do". Source: `fleet-stays-current-approval-2026-12-25`. Built in the gate `fleet-stays-current`.

## Decided

**`tests/proof_stays_current.sh` may run `fleet doctor --fix --only <worker>` on one idle worker, at this gate's handoff and at every later one.** The fix changes the worker's lane runner (the script that runs each job there) through `fleet up --only`, and its Claude Code and plugins when they are behind. The floor in CLAUDE.md says `fleet up` never runs without the owner's standing approval or a go-ahead; this is that approval, for this script on one idle worker and nothing else. It buys a real proof that the fix works; it costs one worker a few minutes at each handoff, and the script ends with that worker current or says that it is not.

## Rejected

- Proving the fix with stand-in workers only: nothing would then show that a real worker is updated and put back.

## Reopens if

The proof leaves a worker behind or broken, or disturbs a lane.
