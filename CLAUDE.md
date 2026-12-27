<!-- serial-build -->
# mac-fleet

mac-fleet turns spare Macs into extra compute that any Claude session on the main Mac reaches for on its own: it runs a slow command, a sharded test suite or a headless agent on a worker and brings the result back. It never blocks work when the workers are gone; the session simply carries on with one machine.

How this project is built, gate by gate, and how to write to Fili, spend money, and keep
systems decoupled: `.claude/rules/serial-build.md`, which always loads.

## Floors

- Never read, copy or print a fleet machine key or a worker's secrets file; secrets reach a worker on SSH stdin only, never on a
  command line.
- A test must never touch the real machine it runs on: no real deploy, no real keys, no real tmux server, no real fleet state.
  Tests run on the workers too.
- Never run `fleet up` or `fleet rm` without the owner's standing approval or a go-ahead.
- The fleet stays optional: a session that cannot reach a worker runs the work locally, at once with `--here` when the main Mac is busy, and carries on.

## Where things live

| Path | Holds |
|---|---|
| `fleet_lib/` | The CLI and library: placement, lanes, exec, test sharding, doctor, update. Never worker-only code |
| `worker/` | The lane runner installed on each worker. Never driver logic |
| `plugin/` | The Claude Code plugin: skills, hooks, the CLI shim. Never a copy of the library's logic |
| `tests/` | pytest tests for everything above. Never fixtures that read the real machine |
| `docs/` | Design, decisions and the serial-build ledger. Never generated output |
| `examples/` | Job files and setups users copy. Never code the CLI imports |
| `adapters/` | Integrations with other tools, such as the terminal app. Never core logic |
| `vendor/` | Third-party code kept as received, with its licence. Never edited in place |
| `docs/` | The records below |
| `.claude/` | Rules scoped by path, and `serial-build.json`: the owner's name, the generated files, the checks the hooks run, and the test paths the red lane may write |
| `claude_outputs/` | An inbox other sessions drop files into; never committed, emptied by whoever reads it |

| Doc | Holds |
|---|---|
| `docs/design.md` | What the product is, who it is for, what they do today, and what it is not. Current state only |
| `docs/tech/architecture.md` | Why the code is as it is, by stack; generated files and local gates under toolchain |
| `docs/glossary.md` | The only place a term is defined |
| `docs/roadmap.md` (index), `docs/roadmap/<gate>.md`, `docs/plan/<gate>.md`, `docs/done/<gate>.md` | One gate ledger, one file per gate: pending, in flight, shipped with proof |
| `docs/open/<slug>.md`, `docs/decisions/` | Open questions by slug; dated append-only records: decided, rejected, reopens if. `decisions/sources/` holds the verbatim briefs, handoffs, interviews, and red-lane output the records cite |

Tests sit beside the code they test (pytest `tests/` at the repository root, one file per area).

## Commits

Commit finished, proven work, push it and merge once CI is green, without asking.

## Commands

```
uv run --group dev pytest -q                 # the whole suite here
./fleet test -q --wait-max 5m -- tests        # the whole suite, split across the fleet; waits for lanes, exit 120 if none frees
./fleet test --here -- tests                  # on this Mac only (asked to); split across local processes
sh tests/proof_stays_current.sh               # live proof: pin, fix a busy worker after its lane, undo (needs fleet up)
sh tests/proof_fair_placement.sh              # live proof: two runs share the fleet, run-here notice, --wait-max 0
shellcheck bootstrap.sh fleet worker/lane tests/proof_detach.sh tests/proof_collect_cache.sh tests/proof_fair_placement.sh tests/proof_lane_env.sh tests/proof_stays_current.sh  # shell lint (in CI)
sh tests/proof_lane_env.sh                  # live proof: Docker in a lane on each worker, port blocks, shared test times (needs fleet up)
```
