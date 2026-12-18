# The gates that get work onto the fleet come first

Date: 2026-12-17. Fili marked three prove-land findings as his priority: "we've been doing a wild amount of work for us to not leverage our fleet". Source: `prove-land-fleet-findings-2026-12-17`.

## Decided

**Getting work onto idle workers comes before making that work faster.** The turbo stage builds, in this order: `driver-load-guard` (fleet never piles work onto a busy main Mac, and `fleet exec` waits for a worker lane), then `lane-sizing-by-use` (lanes that are booked but idle stop blocking new work), then `worker-stays-reachable` (workers stay on the network and sign in to Claude with no one at their screens, since both dropped repeatedly the same night), then `build-lanes-on-workers` (a project's build lanes, each a clone plus a headless Claude session, run on workers instead of the main Mac). Then the rest of the stage, unchanged. It buys a main Mac that stops falling over while the workers idle: it reached load 208 and 4.4 GB of swap while the workers had 118 of 128 GB of memory free. It costs the later turbo gates (Docker and port hygiene in lanes, fresh test databases, speed-aware sharding, affected tests, racing and night shifts) waiting their turn.

## Rejected

- Keeping the earlier order, where lane hygiene and test speed came first: those speed up work that already reaches the fleet, while the trouble is that work does not reach it.

## Reopens if

- The workers are full of real work, not idle booked lanes, when the main Mac falls back: then the answer is more workers, not better placement.
