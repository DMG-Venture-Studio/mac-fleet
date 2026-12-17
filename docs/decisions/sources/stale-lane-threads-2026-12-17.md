# Source: stale lane reservations after a worker reboot

What it is: a finding from the prove-land pipeline session, passed to intake by Fili.
Who wrote it: that session, relayed by Fili.
Acted on by: the gate `driver-load-guard` (Builds, Demo, QA, Tried to break, Open) and the open question `exec-fallback-when-workers-full`.

Verbatim:

> Finding from the prove-land pipeline session after both workers lost power and rebooted (2026-12-17): fleet exec reported 'i9a: 0 of 16 CPU threads free; i9b: 0 of 16 CPU threads free' and fell back to the M1, which reached load 180. Cause: lanes on a worker that went down stay in an active state until their lease runs out, and are only marked lost when reconcile() gets lane status from the returned worker (the watcher or `fleet lanes` triggers it). Placement (place() via lanes.cpus_by_host() in cli.py exec, testrun.py and fairshare.py) does not reconcile first, so dead lanes from before the reboot keep holding CPU-thread reservations. Asked for: placement drops any reservation a worker does not know about or that predates the worker's boot (probe the worker's kern.boottime), and reconcile a host as soon as it is seen reachable again. Requester also says falling back to the M1 is the worst outcome for them and now passes --remote-only. Fit it into the most fitting existing gate (lane-env-hygiene or driver-load-guard) rather than a new one, unless the harness rules say otherwise. Commit on this branch; do not push.
