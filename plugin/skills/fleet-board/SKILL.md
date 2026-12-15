---
name: fleet-board
description: Orchestrate work across every repo and agent session on the user's Macs. See what's running and queued everywhere, approve and start queued work fairly, and find where parallelism is lost. Use when the user asks what's running across repos, wants several sessions or repos coordinated, wants the queue approved or drained, wants a live view, or asks how to get more parallelism.
---

# fleet-board: one orchestrator across repos

There's one board per main Mac. Each repo proposes work into a shared queue, and `fleet drain` starts approved work fairly across repos as lanes free up. Sessions coordinate through the board, not through conversation. Another session's plans are only visible to you if they're on the board.

## Read the board first

Run `fleet board --json`. The fields:

| Field | Meaning |
|---|---|
| `driver.sessions_by_repo` | agent sessions running on this Mac right now, per repo |
| `driver.load_ratio`, `driver.mem_free_pct` | how busy this Mac is; ≥0.8 load or ≤15% memory means offload more |
| `workers[]` | per Mac: `lanes_running`, `lanes_capacity`, `free`, reachability, power, link |
| `lanes[]` | running lanes from every repo (`repo_name`, `host`, `title`, `touches`) |
| `queue[]` | open proposals from every repo (`state` proposed/approved, `priority`, `note` = why it's waiting) |
| `repos[]` | per repo: sessions here, lanes, approved, proposed, `max_lanes`, `priority` |
| `insights[]` | the top parallelism findings for the last 24h |

Summarize it per repo: what's running where, what's waiting and why, and how much room is left.

## Propose

- **Mechanical work in a repo:** `fleet audit --propose` (see the `fleet-audit` skill).
- **Agent tasks or anything hand-written:** `fleet propose job.toml`. Add `touches = ["src/billing/**"]` so drain never runs two lanes on the same files at once.
- **Identify the session** with `--by "<agent>:<repo>"` or `FLEET_PROPOSER`, so the board shows who proposed what.
- The queue ignores a second copy of a job with the same title and command, so re-proposing is safe.
- Before proposing a lot, check `repos[]`. If other repos are queued or the fleet is full, propose the highest-value items and say so.

## Approve, then start

1. Show the user the `proposed` items in a short table (repo, title, source, estimated time) and ask which to approve. Then run `fleet approve <ids>`, `fleet approve --repo <name>` or `fleet approve --all`. Never approve on your own unless the user has said routine work can be auto-approved.
2. Run `fleet drain --dry --json` and show what would start, on which Mac, and why each other item waits: a repo cap, overlapping `touches`, no host fits, or "stays local".
3. Run `fleet drain`. Order is fair: the repo with the fewest running lanes per unit of priority goes first, then higher priority, then oldest.
4. To keep draining without anyone watching, the user can set `auto_drain = true` in `fleet.toml` (the background watcher then starts work as lanes free up), run `fleet drain --watch`, or press `A` in `fleet top`.

## Live view

`fleet top` is an interactive board. You can't drive it, so suggest the user open it in its own terminal or cmux workspace:

```
cmux new-workspace --name "fleet board" --command "fleet top"
```

Its keys: ↑↓ select, enter attach to a lane or approve a proposal, `a` approve all, `d` drain, `A` auto-drain, `c` collect, `x` stop, `X` reject, `i` insights, `q` quit.

## Parallelism

Run `fleet insights --json` (default window: 7 days) and present warnings first, each with its evidence and suggestion. Then make the suggestions concrete:

| Insight | Concrete action |
|---|---|
| `main-mac-saturated`, `local-only-repos` | run `fleet audit --propose` in the repos it names |
| `queue-not-draining` | turn on `auto_drain`, or keep `fleet top` open with `A` |
| `capacity-bound` | lower `per_lane_gb` if it says memory sat unused; otherwise add a worker or set `[repos.<name>] max_lanes` |
| `hot-repo` | set `max_lanes` on that repo, or raise `priority` on the ones that waited |
| `tiny-lanes` | batch quick checks into one job, or keep them local |
| `rejected-<host>-…` | fix that Mac (the `fleet-doctor` skill) or relax the job's needs |
| `overlap-holds` | split jobs by directory, or narrow `touches` |
| `approval-wait` | `--approve` at propose time for routine work |

Edits to `fleet.toml` change how the whole fleet behaves, so show the diff and apply it only after the user agrees.

## Collect

When lanes finish, collect them with `fleet collect <id>` per the `fleet-offload` skill, and report results grouped by repo.

## Don't

- Don't approve, reject or stop work without the user's go-ahead.
- Don't bypass the queue with `fleet run` when several repos are competing for lanes. Fairness only applies to queued work.
- Don't edit `fleet.toml` without consent.
