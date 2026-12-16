---
name: fleet-audit
description: Figure out what work in a repo, backlog or session could run on another Mac, weigh it against what every other repo is already doing, and propose the best candidates to the shared queue. Use when the user asks what can be offloaded, how to use their spare Macs, what is slowing them down, or wants a parallel plan before running anything.
---

# fleet-audit: decide what to offload

This skill produces a **plan**, not running work. Execution belongs to `fleet-offload`, after the user approves.

The split:

- `fleet audit` finds candidates mechanically: scripts, Makefile and justfile targets (in subfolders too, as `make -C <dir> <target>`), pytest, ruff and mypy, GitHub Actions jobs (one per matrix combination), Dockerfiles, and open issues if asked. It guesses each candidate's needs and blockers and adds durations where there's history.
- **You decide what's worth offloading,** given what the user is trying to get done.

## Steps

1. **Inventory.** From the repo, run `fleet audit --json`. Add `--issues` (or `--issues <label>`) when the user wants agent work from the backlog.
2. **See the whole machine.** Run `fleet board --json`:
   - free lanes (`totals.free`)
   - what other repos already have running or approved (`repos[]`, `queue[]`)
   - whether this Mac is overloaded (`driver.load_ratio`, `driver.mem_free_pct`)
   - which repos have live agent sessions here (`driver.sessions_by_repo`)

   Plan for this repo's fair share, not the whole fleet.
3. **Judge** each candidate with `verdict` `good` or `maybe`:
   - **Worth it:** it takes minutes, not seconds (`est_min`, or your read of what it does); it runs headless and finishes; it doesn't need this machine's screen, browser session, local services or credentials; and it's independent of the other candidates.
   - **Not worth it:** fast lint and format checks (unless batched with something heavier), anything the user is actively iterating on, deploys and publishes, and jobs blocked by secrets the worker doesn't have.
   - **For `maybe`:** read its `blockers` and say what would unblock it, such as "set API_TOKEN in the worker's environment" or "replace the deploy action step". Don't silently promote it.
   - **Agent tasks** (`kind: agent-task`, or work the user describes): good when the task is well scoped, has a clear done state, and touches different files than the other lanes. Read the issue with `gh issue view <n>` before judging.
   - **Your own session:** if you're about to run a long test suite or build in this conversation, or the user has queued several independent tasks, those are candidates too. Write them as job files the same way.
4. **Plan.** Present a short table: what to offload, where it would likely go (`fleet place <job> --json`), estimated time, and why. Also list what to keep local and why. Fit the plan to free lanes. If there are more candidates than lanes, order them by value.
5. **Propose to the shared queue,** so every session and repo sees the plan:
   - **Mechanical candidates:** `fleet audit --propose --by "<agent>:<repo>"`. Add `--include-maybe` only for maybes you've unblocked.
   - **Agent tasks:** write a brief (goal, scope, done state, "commit when finished") and a job file with `brief = "<file>"`, `tools = ["claude"]` (or the user's harness) and `touches = [...]` for the paths it will edit. Then run `fleet propose job.toml --by ...`.
   - The job format is in the `fleet-offload` skill. Use `fleet audit --write .fleet/jobs` only if the user wants files to edit first.
6. **Hand off to `fleet-board`** for approval and draining. Nothing starts until the user approves.

## Notes

- If `dirty` is true, lanes only get the last commit. Say so before planning.
- Estimates come from this repo's earlier fleet lanes first, then GitHub Actions per-job timings, then whole-workflow medians. `est_source` says which. When `est_guess` is true the number came from a CI runner: say it's a guess, and prefer a project's own `make check` (or similar) over CI jobs when both cover the same suite.
- `summary.skipped_unexpanded` counts CI jobs left out because their commands need values only GitHub has (`skipped` lists them). Mention them if they look like real work; they need a job file written by hand.
- `.fleet/jobs` is the conventional place for job files. Suggest adding `.fleet/` to `.gitignore` if the user doesn't want job files committed.
- Don't dispatch anything from this skill.
