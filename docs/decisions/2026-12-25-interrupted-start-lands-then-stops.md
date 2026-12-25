# An interrupted start finishes, then the job is ended the way fleet stop ends it

Date: 2026-12-25. Fili, asked whether to make both changes below: "Yea, this is a soft touchdown right? Ramp down don't halt?" The answer was yes: the start lands, then the job is wound down cleanly; it is ended, not left running. Source: `driver-load-guard-red-stop-answer-2026-12-25`. Built in the gate `driver-load-guard`, after two rounds of fixes to interrupted starts each left another case broken.

## Decided

**An interrupt during a start never undoes the start halfway.** On Ctrl-C, a closed terminal or a terminate signal while a job is being started on a worker, fleet lets the start finish and then ends the job on the one path `fleet stop` uses: the stop signal, the repo's `.fleet/lane-post.sh` teardown with the time `fleet stop` allows it, then the branch, the folder and the lease removed. A second interrupt does not cut that short. It buys one way to end a job, so an interrupted start leaves no job, checkout or branch on a worker and never shares its place with the next job. It costs the person who pressed Ctrl-C a wait: the rest of the start, then the teardown.

**Each start carries a one-time token, and a stop names the token of the start it ends.** An earlier stop can then never answer for, or refuse, a later job given the same id.

**A stop that matches no start on the worker says there is no such lane, exits with an error and leaves no mark.** This is for `lane stop` run by hand on a worker, where a mistyped id used to print `stopped` and block that id for an hour. It answers the open question `lane-stop-unknown-id`, which asked whether it should say so. Fleet's own stop names its token, so it still refuses a start that has yet to arrive.

## Rejected

- Another round of fixes, one per reported case: two rounds had each closed the reported cases and left their neighbours.
- Accepting the risk: an interrupted start could leave a job running that no fleet command knows, or lose the next job's work.

## Reopens if

The wait after Ctrl-C is long enough that people kill fleet outright, which skips the wind-down, or a job is found on a worker after its start was interrupted.
