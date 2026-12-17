# Roadmap

Role: pending gates only, grouped under stage headings, in order. Each gate carries the same
sections: Builds (what it produces), Demo (the scripted scenario Fili runs and what they
should see, ending with a Break it: step where they try to break it), Depends on (the gates that
must ship first), Decided (constraints it honours, each naming its decision record by slug),
Decide by proof (options, what is measured, the criterion; each outcome becomes a dated decision
record naming the rejected option; numeric thresholds are proposals until the gate is planned),
Open (unresolved questions by slug, with a recommendation where one exists), QA (mechanical
checks, which become the proof commands when the gate ships), Tried to break (the attacks the red
lane must at least attempt: inputs, orders, neighbours, and limits meant to make it fail), and
Acceptance (what Fili does on the running product and the sentence they can then say).
No estimates, no status. A stage may end with a list opening "Later:", naming gates in one line
each, in order, not yet written out; intake writes the next one out in full, with every section,
before it is planned. A last section, "Tooling fixes", may list repairs to the project's own
check tooling, one bullet each; they are not gates, and `/serial-build:tooling-fix` fixes them in a
pass of their own. A gate is done only when Fili has run its demo, or, when its approved plan says
`Demo by: agent`, when every command in its Proof block passes after the red lane; a report, a
test, or a green check never accepts a gate Fili demos. When a stage's last gate
ships, Fili runs one demo of the whole stage. Rationale lives in the decision records a gate names, never here.

## Stage: turbo

Goal: Sessions launch work on the fleet without waiting on it, and the main test and data workloads run several times faster than on one machine.

Later:
- detach-and-fast-tests: `fleet exec --detach`, which returns a handle at once, and `fleet wait --any`, which returns as soon as the first of several handles finishes; and a `fleet test` whose fixed start-up cost is cut by caching the collected test list.
- fair-test-placement: two test runs at once share the workers fairly, and a busy fleet makes a run wait rather than run a whole suite on the main Mac.
- driver-load-guard: callers can read how many lanes they may take and whether the main Mac can take more work, and fleet never runs work on a busy main Mac.
- lane-env-hygiene: test lanes see the worker's working Docker, get their own port range per shard, and reuse past test times across checkouts of one repository.
- pg-template: every test lane gets a fresh, migrated PostGIS database in under a second.
- speed-aware-sharding: the test planner knows each Mac's speed and gives the main Mac the shards it is fast at.
- affected-tests: a test run reports which tests it could have skipped, then skips them once that is proven safe.
- race-and-night-shift: several attempts at one brief race on the fleet, and approved work runs overnight with a morning digest.
- exec-anywhere: `fleet exec` outside a git repository runs locally instead of failing.

## Tooling fixes

- red-detach-any-order-setup-flaky: the test `tests/test_red_detach_any_order.py` fails about one run in three on a loaded Mac (7 of 21 runs at load average 48) at its own setup assertion, `could not make both jobs end inside one second` (line 44; the check of the order is line 46), before it reaches the check of the order `fleet wait --any` returns jobs in. A failure there says nothing about the product, yet it fails the suite and reads as an open red finding. Make the setup hold under load (build the two same-second end times directly instead of racing real jobs against the clock). The test is pinned as a red test until the gate detach-and-fast-tests ships, so fix it after that. Until then the handoff of that gate re-runs this test and is refused about one time in three under load: run the handoff on a quiet machine, and run it again when the refusal is the setup assertion. Reproduce: `uv run --group dev pytest tests/test_red_detach_any_order.py -q -p no:cacheprovider`, repeated under load. Source: `red-fixer-leftovers-detach-and-fast-tests`
- fleet-test-timeout-collection-budget-flaky: the test `test_fleet_test_timeout_stops_the_shards`, which checks that `fleet test --timeout` stops its shards, fails on a loaded Mac because collecting the tests takes longer than the test's 3 second budget, not because of the product: it failed twice at load average 48 and passed 3 of 3 runs after. Give collection a budget that holds under load, or take collection out of the timed part. Reproduce: `uv run --group dev pytest tests/test_fleet_test.py -q -k test_fleet_test_timeout_stops_the_shards`, repeated under load. Source: `red-fixer-leftovers-detach-and-fast-tests`
