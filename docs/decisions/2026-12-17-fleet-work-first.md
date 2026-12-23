# The gates that get work onto the fleet come first

Date: 2026-12-17. Fili marked three prove-land findings as his priority: "we've been doing a wild amount of work for us to not leverage our fleet". Source: `prove-land-fleet-findings-2026-12-17`.

## Decided

**Getting work onto idle workers comes before making that work faster.** The turbo stage builds, in this order: `driver-load-guard` (fleet never piles work onto a busy main Mac, and `fleet exec` waits for a worker lane), then `lane-sizing-by-use` (lanes that are booked but idle stop blocking new work), then `build-lanes-on-workers` (a project's build lanes, each a clone plus a headless Claude session, run on workers instead of the main Mac). Then the rest of the stage, unchanged. It buys a main Mac that stops falling over while the workers idle: it reached load 208 and 4.4 GB of swap while the workers had 118 of 128 GB of memory free. It costs the later turbo gates (Docker and port hygiene in lanes, fresh test databases, speed-aware sharding, affected tests, racing and night shifts) waiting their turn.

**Amended 2026-12-23: two gates go in right after `driver-load-guard`.** They are `fleet-stays-current` (`fleet doctor` lists what is out of date and updates it on request) and `consumer-ready` (sessions in other projects use the fleet right the first time). `lane-sizing-by-use` and the rest follow in the same order. Fili agreed to both ("agreed to all, coordinate please ... coordinate and build please"); the place in the order is the one his coordinating session gave, so that his order to build until `exec-anywhere` covers them. It buys fixes and hooks that reach every project's sessions as they ship; it costs `lane-sizing-by-use` its place as next, though nothing makes it wait for either gate. The failed placements the request cites came from one worker timing out and the other being full, not from the sandbox (see `sandboxed-fleet-refuses`), so whether `worker-stays-reachable` should move up is the open question `reachability-before-lane-sizing`. If the capacity view and queued starts that `driver-load-guard` left out are filed as a gate, it follows these two. Source: `fleet-currency-and-consumers-2026-12-23`.

**Amended 2026-12-23: `worker-stays-reachable` moves up to right after `consumer-ready`, before `lane-sizing-by-use`.** Fili, asked the open question `reachability-before-lane-sizing` with its recommendation (move it up: a worker that stays reachable adds more room than better counting of the other one's idle lanes; fleet's log tied 1,308 of 1,340 unplaced prove-land jobs to i9b being unreachable), answered "yea please".

## Rejected

- Keeping the earlier order, where lane hygiene and test speed came first: those speed up work that already reaches the fleet, while the trouble is that work does not reach it.

## Reopens if

- The workers are full of real work, not idle booked lanes, when the main Mac falls back: then the answer is more workers, not better placement.
