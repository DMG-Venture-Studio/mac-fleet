# Order brief: build until exec-anywhere

Date: 2026-12-16. Confirmed by Fili: "Yes, build until exec-anywhere" (and headless sessions run with bypassPermissions)

Recommendation: drive the whole turbo stage unattended. Every gate is a technical change to Fili's own tooling with
nothing to judge by feel, Fili chose agent demos with one stage demo, and each gate is attacked by the red lane
and ships only when its proofs pass on the fleet. Several gates may be in flight; a gate waits only for the gates
its Depends on line names.

## detach-and-fast-tests

Finished output. Product: a session launches several fleet jobs, keeps working, and collects each as it
finishes; a repeated test run starts noticeably faster. Technical: `fleet exec --detach` returns a handle (the
lane id) at once and `fleet wait --any <handles>` returns the first that finishes with its exit code; `fleet
test` caches the collected test ids keyed by the test files, every conftest, the pytest arguments and the lock
file, and falls back to collecting when a shard meets an id it does not know. Proven by tests and by a second
`fleet test` run reporting the cache hit. Architecture: builds on the existing wait and run-wait code and the
test planner; no new service.
Demo by: agent (command-line behaviour with exact, checkable output; nothing to judge by feel)
Forks: what a detached job does with no worker reachable: run locally in the background and still return a
handle (recommended: the fleet stays optional) or refuse.
Cost: none

## fair-test-placement

Added 2026-12-17 at Fili's request (a bug report from the prove-land repo, pasted by Fili): a second test run found
every worker CPU thread claimed by the first, and ran an 8,218-test suite on the main Mac in one process.
Finished output. Product: test runs share the workers and never swamp the main Mac. Technical: wait for a lane
with a visible line and a time limit; run here only with no worker reachable or on a flag, and then split
locally with a first-line notice; cap one run's thread share while another waits; summary says where and why.
Architecture: changes the test runner's placement and fallback.
Demo by: agent (placement and timings are measured)
Forks: the share cap, settled by measurement (recommended: half the free threads per waiting run).
Cost: none

## driver-load-guard

Added 2026-12-17 at Fili's direction, relayed by the prove-land session, whose roadmaps are to finish by
2026-12-31 with many gates in parallel. Finished output. Product: callers can read how many lanes to take and
whether the main Mac can take another local driver or stack; fleet never runs work on a busy main Mac.
Technical: lane figure and safe-to-start answer in `fleet status` and an exit-code check; fleet's local runs
check load first; fleet's main-Mac folders under a Spotlight-skipped folder, and docs for callers' clones.
Architecture: status, the local fallback paths, and where the state folder puts run trees.
Demo by: agent (figures and thresholds are measured)
Forks: the load threshold, settled by measurement.
Cost: none

## lane-env-hygiene

Added 2026-12-17 from the same report. Finished output. Product: test lanes see the same world CI does.
Technical: DOCKER_HOST from the worker's active Docker context; a port range per shard; past test times kept
per repository, not per checkout folder. Architecture: lane runner environment and the duration store.
Demo by: agent (exact, checkable behaviour)
Forks: none
Cost: none

## pg-template

Finished output. Product: a repository's test lanes each get a fresh, already-migrated PostGIS database in
about a second instead of starting a database stack and running every migration. Technical: a long-lived
Postgres per worker started under the lane lock, data on a RAM disk with durability switched off (test data
only), a template database built once per hash of the repository's migrations and lock file, and two
variables handed to lanes (an admin URL and the template's name). Opt-in per repository in fleet.toml.
Proven by tests with a stand-in database, and on a worker by timing a clone. Architecture: adds a small
services module and one lane-runner subcommand.
Demo by: agent (timings and clone results are measured, not judged)
Forks: run Postgres from the repository's own container image (recommended: same version and extensions as its
tests use) or from MacPorts; build only the empty migrated template (recommended) and leave restoring the dev
data dump onto workers for later, because Prove Land's own rule says the dev database is never restored on a
worker and only Fili can change that rule. The few lines in Prove Land's test setup that use the template are
Prove Land's to add; this gate hands them to that project and changes nothing there.
Cost: none

## speed-aware-sharding

Finished output. Product: a split test run finishes sooner because the planner gives each Mac work matched to
its speed, and the main Mac takes shards it is fast at (plain Python) while database and Docker tests stay on
the workers. Technical: per-host speed learned from past runs' predicted and actual times, durations stored
relative to one reference host, unequal-speed packing, test tags from their fixtures, and a lane cap on the main
Mac. First it only reports the learned speeds; it steers once they are stable. Architecture: changes the test
planner and its plugin.
Demo by: agent (makespan and placement are measured)
Forks: how many of the main Mac's cores shards may use (recommended: 4, leaving the rest for Fili's sessions);
how far a learned speed may move per run (recommended: capped, so a noisy run cannot swing it).
Cost: none

## affected-tests

Finished output. Product: a test run says how many tests it could have skipped because nothing they depend on
changed, and once that has been shown safe, skips them, with the full suite still run before every merge.
Technical: the test plugin records each test's imported modules and fixtures; a content-addressed key of those
plus the lock file and migrations; report-only mode first, measuring how often a skip would have hidden a
failure. Architecture: a results store beside the existing duration store.
Demo by: agent (skip counts and misses are measured)
Forks: when to turn skipping on: after a measured run of report-only with no hidden failure (recommended), or
never automatically. Data folders count as inputs (recommended).
Cost: none

## race-and-night-shift

Finished output. Product: one brief can be tried several ways at once on the fleet with a scoreboard of which
attempts pass; approved work can be queued with dependencies to run overnight, and a morning digest says what is
ready, what failed and why. Technical: `fleet race` dispatches several implement lanes from one commit with
different approach hints, tests each branch with `fleet test`, prints pass, diff size and time, and never
merges; the queue gains an after field the drain honours; `fleet digest` summarises a time window; a brief must
name its acceptance tests or it is refused. Architecture: extends the queue, drain and agent-lane code.
Demo by: agent (outputs are scoreboards and digests with checkable contents)
Forks: none. Claude sessions are not spend and Fili handles the token budget.
Cost: none

## exec-anywhere

Finished output. Product: `fleet exec` run outside a git repository runs the command locally and says so,
instead of failing with a fleet error. Technical: detect a directory with no repository before dispatch and take
the local fallback, with a one-line note and a fix hint. Architecture: a small change to exec.
Demo by: agent (exact output)
Forks: none
Cost: none
