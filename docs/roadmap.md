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
- fleet-stays-current: `fleet doctor` lists what is out of date on every Mac (fleet, the lane runner, the two plugins, Claude Code), `fleet doctor --fix` updates it without touching anything mid-run, and a session is told what changed.
- consumer-ready: a session in any project uses the fleet right the first time: a run blocked by the sandbox says so instead of landing on the main Mac, slow local commands get a nudge, and a repository is set up for the fleet by one skill.
- worker-stays-reachable: `fleet doctor` names the power, network or sign-in setting that makes a worker drop or fail its Claude lanes, and a worker plugged in at its charge limit is no longer skipped as on battery.
- lane-sizing-by-use: lanes that are booked but use no CPU stop blocking new work: a worker's free lanes come from its measured free CPU threads and memory.
- build-lanes-on-workers: a project's build lanes (a clone plus a headless Claude session) run on workers, and a project's lane script sizes itself by the fleet's free room, not the main Mac's memory.
- lane-env-hygiene: test lanes see the worker's working Docker, get their own port range per shard, and reuse past test times across checkouts of one repository.
- pg-template: every test lane gets a fresh, migrated PostGIS database in under a second.
- speed-aware-sharding: the test planner knows each Mac's speed and gives the main Mac the shards it is fast at.
- affected-tests: a test run reports which tests it could have skipped, then skips them once that is proven safe.
- race-and-night-shift: several attempts at one brief race on the fleet, and approved work runs overnight with a morning digest.
- exec-anywhere: `fleet exec` outside a git repository runs locally instead of failing.
- fleet-mcp-server: an MCP server (typed tools a Claude session calls directly) offers the fleet's status, exec, detach, wait and test on the workers, once the contract that `consumer-ready` writes down has settled.

## Tooling fixes

- probe-tests-read-real-power: three tests let the worker probe (the shell script in `fleet_lib/probe.py` that asks a worker whether it is on its charger, with `pmset -g ps`) run against the real Mac the tests run on, so they break the floor that a test never touches the real machine. On a Mac running on battery the probe reports the fake worker w1 as on battery, placement (`fleet_lib/place.py`) refuses it with "no worker fits (w1: on battery)", and the tests fail; on a charger they pass. The case: on the M1 at 17% battery, two whole-suite runs failed identically on `tests/test_board.py::test_drain_spreads_repos_then_continues`, `tests/test_board.py::test_board_counts_lanes_started_since_probe` and `tests/test_exec_robust.py::test_failed_hand_off_runs_here_and_marks_the_worker_unreachable`, and one run on a charger passed (931 passed on the workers); the run logs are `~/.local/share/fleet/state/test-runs/1217-144323-6ba4` and `1217-145324-6b19`. Reproduce: on a Mac running on battery, `uv run --group dev pytest -q tests/test_board.py tests/test_exec_robust.py`. Fix: the tests fake the power state (a stand-in `pmset` the fixtures put first on the path, reporting charger power unless a test asks for battery) instead of reading the real one, and a test on battery power proves the fake is what the probe reads.
