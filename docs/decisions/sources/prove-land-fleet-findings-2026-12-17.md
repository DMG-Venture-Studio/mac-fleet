# Source: six fleet failures seen from the prove-land project

What it is: findings from the prove-land project's sessions on 2026-12-17, passed to intake by Fili, who asked that each be ticketed or fixed now if small, and who marked (1), (2) and (6) as his priority.
Who wrote it: the prove-land sessions, relayed by Fili through `/serial-build:intake`.
Acted on by:
- (1): the gate `lane-sizing-by-use` and the open question `idle-lane-expiry`.
- (2): already the work of the gate `driver-load-guard` (`fleet exec` queues when workers are full; fleet never runs work on a busy main Mac) and linked to `exec-anywhere`; those gates are left as they were.
- (3): fixed in the same change: `fleet test --remote-only`.
- (4): fixed in the same change: every detached job a test starts that waits on a file now ends by itself (when the file appears, when its folder is gone, or after five minutes), even when pytest is killed; a test refuses any such wait written without that limit; and the suite stops its remaining detached jobs when it ends, saying so when the sandbox hides the process list. The rest of the same item in `driver-load-guard` (a detached job's wrapper outliving a SIGTERM) stays there.
- (5): the heartbeat is fixed in the same change: a followed lane (`fleet exec`, `fleet run --wait`) that prints nothing for ten minutes gets one line saying so, even under `-q`. The timeout half is not: `fleet exec --timeout` already existed but only stops the wait and leaves the lane running, so stopping the lane when it runs out is in the gate `lane-sizing-by-use`, as one more booked lane doing nothing.
- (6): the gate `build-lanes-on-workers`.
- Fili's priority on (1), (2) and (6): the decision `fleet-work-first`.

Verbatim:

> File each of these as its own roadmap gate or regression, with its evidence. They are failures seen from the prove-land project on 2026-12-17, and Fili asked that each be ticketed, or fixed now if small. Leave the planned driver-load-guard and exec-anywhere gates as they are; fold a finding into one of them only when it is exactly the same thing.
> (1) Booked lanes block work while idle: i9a 0 of 14 free, i9b 7 of 14, 118 of 128 GB RAM free; 20 minutes later 21 of 28 free. Size lanes by measured CPU and RAM, and count or expire a booked lane that uses no CPU.
> (2) fleet exec and fleet test fall back to the M1 when no lane looks free; the M1 reached load 208 and 4.4 GB of swap (exec-anywhere and driver-load-guard cover this, so link them).
> (3) fleet test has no --remote-only.
> (4) Seven 'detached' jobs from the fleet's own test suite leaked on the M1 for 1 to 6 hours (cwd under fleet-state-*/detached/slow*); the test that starts them must reap them.
> (5) fleet exec -q --remote-only -- uv run --locked python tools/check.py --stage stop (prove-land pipeline) ran over an hour with no output; it needs a --timeout and a heartbeat or progress line.
> (6) Host serial-build lanes on workers: run a lane's clone and headless claude -p driver on a worker, so prove-land's lanes.sh is sized by the fleet's free lanes, not the M1's 16 GB (it gets 1 or 2 lanes tonight).
> Mark Fili's priority on (1), (2) and (6): he said tonight 'we've been doing a wild amount of work for us to not leverage our fleet'. Work on one branch and one pull request, and merge when CI is green.

Seen again during this intake (the M1, 2026-12-17): one more detached job from the suite, `slow1797538952796800000` under a `fleet-state-*/detached/` folder, had been running for 8 hours 32 minutes, waiting on a file under a pytest folder that no longer gets written. The session-start line the same evening read "1 worker, 0 lanes free ... 60 GB RAM free; 1 of 2 workers offline".
