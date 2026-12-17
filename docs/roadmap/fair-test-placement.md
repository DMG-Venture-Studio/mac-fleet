# fair-test-placement

Builds: `fleet test` that never quietly runs a whole suite on the main Mac. When no worker has room it waits for one, printing a "waiting for a lane" line, up to a time limit it is given; it runs here only when no worker is reachable at all or when asked to with a flag, and then it still splits the suite across local processes and says on its first line that it is running here and why. Two runs at once share the workers: one run's claim on CPU threads is capped while another run waits, so the second gets a fair share of shards instead of none. Every run's summary says where it ran (workers or here) and the reason for any fallback.

Demo: An agent starts one large split test run that claims every worker CPU thread, then a second run from another checkout. It sees the second print a waiting line and then get shards as the first run's shards finish, or a fair share at once when the cap applies, never the whole suite on the main Mac; both summaries name where they ran. Break it: with every worker unreachable, a run says on its first line that it is running here and why, and splits locally; with the waiting time limit set short, it gives up with a fleet error instead of running everything here.

Depends on: detach-and-fast-tests.

Decided: The fleet stays optional: with no worker reachable the work still runs, here (see `project-scope`).

Decide by proof: the cap on one run's share while another waits (half of the free threads per run, or a split by number of queued runs); measured by two concurrent runs' finish times on the real fleet; the criterion is that neither run finishes later than it would alone by more than its fair share.

Open: none.

QA: Tests for: waiting instead of falling back when workers are busy but reachable; the time-limit flag; the run-here flag; a local fallback that splits across processes; the first-line notice; the summary's where-and-why fields; two concurrent runs both getting shards. The suite passes on the fleet.

Tried to break: every worker busy but reachable; every worker unreachable; a worker dropping while a run waits; collection itself finding no room; two runs started in the same second; a run cancelled while waiting; the time limit at zero; a run asked to run here while workers are free.

Acceptance: Two test runs started together both finish on the workers in about their fair time, and the summary says so: "Test runs share the fleet and never swamp this Mac."
