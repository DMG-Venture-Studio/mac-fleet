# driver-load-guard

Builds: a figure callers can size by, and a main Mac that fleet never overloads. `fleet status` (and its JSON) says how many lanes a new caller may take now, as a fair share when other runs are going, and the main Mac's own load with a plain "safe to start another local driver or stack: yes or no" and the reason; a script can ask the same with one command whose exit code is the answer. Fleet's own runs on the main Mac (a local fallback, a detached job with no worker) check that load first and wait or refuse with a fleet error instead of piling on. A detached job that runs on the main Mac stops when it is stopped: the wrapper that runs it no longer outlives a SIGTERM, and every test that starts detached jobs stops them when it ends. Every folder fleet creates on the main Mac sits under a folder Spotlight skips, and the docs show callers how to keep their own clones out of Spotlight the same way. Before starting, a caller sizes up the fleet in one fast command (JSON for scripts): total and free lanes and CPU threads; every run and job going now, with its project, the lanes it holds and when it is predicted to end; and its own planned runs sized without starting them, each with its predicted time at each share it could get. From that it decides: a big run takes most of the fleet beside its own small run, or, when another project's big run holds the fleet, it starts its small run first and queues its big run to start by itself when enough lanes free up. Fleet keeps the queue and starts the queued run, so the caller need not poll.

Demo: An agent reads the lane figure and the safe-to-start answer from `fleet status` and from the one-line check, starts work until the main Mac's load passes the threshold, and sees the answer turn to no with the load named; it then asks fleet to run something here and sees it wait or refuse instead of starting. It lists a folder fleet made on the main Mac and sees it under a folder Spotlight skips. Break it: with the load just under and just over the threshold, the answer flips exactly there; with no workers and a busy main Mac, a run gives up with a fleet error naming the load rather than running anyway.

Depends on: fair-test-placement.

Decided: The fleet stays optional (see `project-scope`). Fleet changes no Spotlight or system setting; it only places its own folders where Spotlight skips them.

Decide by proof: the load threshold for "safe to start" (load per core, measured on the main Mac while a known number of local drivers and stacks run); the criterion is that a session's interactive commands stay responsive below it.

Open: none.

QA: The sizing command against a fleet with another project's run going: it names that run, its lanes and predicted end, and a planned run's predicted time per share; a queued run starts by itself when its lanes free and not before. A test that stops a detached local job with SIGTERM and finds no process left; a check after the suite that no detached job it started is still running. Tests for the lane figure with zero, one and several runs going; the safe-to-start answer at the threshold; the exit-code check; a local run that waits or refuses on a busy main Mac; fleet's main-Mac folders under a Spotlight-skipped folder. The suite passes on the fleet.

Tried to break: the load read failing; the threshold set to zero; two callers reading the lane figure in the same second; a detached job started while the main Mac is busy; a caller that ignores the figure.

Acceptance: A script asks whether it may start another local driver and gets a straight answer, and fleet never runs a suite on a busy main Mac: "The fleet knows when this Mac is full."
