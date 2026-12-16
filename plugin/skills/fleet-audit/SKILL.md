---
name: fleet-audit
description: Plan what work in a repo, backlog or session could run on the user's other Macs, and in what shape (which jobs, how many shards). Use on your own when the session start said the fleet is ready and you face several long or parallelizable jobs - a slow suite to shard, many builds, independent tasks - and when the user asks what can be offloaded, how to use their spare Macs, or for a parallel plan.
---

# fleet-audit: decide what to offload

## On your own, for your own work

When the session start said `fleet ready` (or `fleet stale`) and you are about to run long work yourself, plan and run it without asking the user. It is the work you were going to run anyway, only on another Mac:

1. **Audit, quickly.** `fleet audit --json --no-gh` (seconds) names the repo's real suites and targets with estimates. Skip it if you already know the command.
2. **Plan, silently.** Pick what goes out: over the threshold from the session start (3 min by default), headless, finishes by itself. Split splittable suites into at most the free lanes (`fleet status --brief`). Keep the rest local. Don't present a table or wait for approval.
3. **Run** with the `fleet-offload` skill: preflight, then `fleet exec` per job, in parallel.
4. **On any fleet failure,** run that work locally and carry on. Never stop to ask the user to fix the fleet; mention it once at the end.

Everything below (proposing to the shared queue, agent tasks, work that comes back as branches) changes what other sessions see or spends agent time, so it still waits for the user.

## Planning for the user

This part produces a **plan**, not running work. Execution belongs to `fleet-offload`, after the user approves.

The split:

- `fleet audit` finds candidates mechanically: scripts, Makefile and justfile targets (in subfolders too, as `make -C <dir> <target>`), pytest, ruff and mypy, GitHub Actions jobs (one per matrix combination), Dockerfiles, and open issues if asked. It guesses each candidate's needs and blockers and adds durations where there's history.
- **You decide what's worth offloading,** given what the user is trying to get done.

### Steps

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
   - **Agent tasks:** write a brief (goal, scope, done state, "commit when finished") and a job file with `brief = "<file>"`, `[agent] role = "implement"` (the repo's policy fills in the model, budget and permissions; `fleet roles --policy` shows them) and `touches = [...]` for the paths it will edit. Then run `fleet propose job.toml --by ...`. Plan on the chair first and send small, bounded steps: one brief, one branch, one done state. A task that is only "run the tests" is not an agent task: it is `fleet test`.
   - The job format is in the `fleet-offload` skill. Use `fleet audit --write .fleet/jobs` only if the user wants files to edit first.
6. **Hand off to `fleet-board`** for approval and draining. Nothing starts until the user approves.
7. **Offer an agent policy** when `agent_policy.present` is false (the audit printed a proposed `.fleet/agents.toml`, or `agent_policy.draft` in `--json`). It decides which model, permission mode, budget and secrets headless Claude lanes get in this repo, per kind of work: tests through `fleet test` (no tokens), implement lanes on `claude-sonnet-5-5` with a budget, plan and review here on the chair. Plan big, execute small, token efficient.
   - Show the draft and adjust it with what you know: the real test runner and what the suite needs (Docker, which CI env names are secrets), whether reviews should stay here, a budget that fits the work.
   - Write it to `.fleet/agents.toml` and commit it **only when the user says yes**, in this repo, on a branch or as a PR if that's how the repo works. Never write or commit it in another repo, and never on your own.
   - Once committed, `fleet roles --policy` shows what each role gets; agent jobs then say `[agent] role = "implement"` and only what differs.

### Notes

- If `dirty` is true, lanes only get the last commit. Say so before planning.
- Estimates come from this repo's earlier fleet lanes first, then GitHub Actions per-job timings, then whole-workflow medians. `est_source` says which. When `est_guess` is true the number came from a CI runner: say it's a guess, and prefer a project's own `make check` (or similar) over CI jobs when both cover the same suite.
- `summary.skipped_unexpanded` counts CI jobs left out because their commands need values only GitHub has (`skipped` lists them). Mention them if they look like real work; they need a job file written by hand.
- `.fleet/jobs` is the conventional place for job files. Suggest adding `.fleet/` to `.gitignore` if the user doesn't want job files committed.
- Don't dispatch anything from this skill.
