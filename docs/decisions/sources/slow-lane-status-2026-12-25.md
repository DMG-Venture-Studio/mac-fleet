# Source: a worker's lane listing outgrew its time limit

What: a finding from the session that built the gate `fleet-stays-current`, 2026-12-25, written by Claude. Acted on by the repair folded into the gate `consumer-ready` (the bullet on test runs on a worker that has run many lanes).

A worker's `lane status` gets slower with every finished lane folder it keeps (i9a: 338 folders, 15 s wall, 12 s system time). The main Mac's 15 s limit cut every answer off, so `fleet test` shards that had passed never registered and the whole-suite run exited 124 after 10 minutes. The gate raised the limit to 60 s (`fleet_lib/lanes.py` `STATUS_TIMEOUT_S`), which only buys time: the listing still grows without bound, and `lane status <id>` paths still use 15 s.
