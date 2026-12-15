---
name: fleet-audit
description: Figure out what work in a repo, backlog or session could run on another Mac, and turn the best candidates into job files. Use when the user asks what can be offloaded, how to use their spare Macs, what is slowing them down, or wants a parallel plan before running anything.
---

# fleet-audit: decide what to offload

This skill produces a **plan**, not running work. Execution belongs to `fleet-offload`, after the user approves.

The split:

- `fleet audit` finds candidates mechanically: scripts, Makefile and justfile targets, pytest, ruff and mypy, GitHub Actions jobs, Dockerfiles, and open issues if asked. It guesses each candidate's needs and blockers and adds durations where there's history.
- **You decide what's worth offloading,** given what the user is trying to get done.

## Steps

1. **Inventory.** From the repo, run `fleet audit --json`. Add `--issues` (or `--issues <label>`) when the user wants agent work from the backlog.
2. **Capacity.** Run `fleet probe --json` and sum the free lanes (`lanes_capacity - lanes_running`) on reachable machines.
3. **Judge** each candidate with `verdict` `good` or `maybe`:
   - **Worth it:** it takes minutes, not seconds (`est_min`, or your read of what it does); it runs headless and finishes; it doesn't need this machine's screen, browser session, local services or credentials; and it's independent of the other candidates.
   - **Not worth it:** fast lint and format checks (unless batched with something heavier), anything the user is actively iterating on, deploys and publishes, and jobs blocked by secrets the worker doesn't have.
   - **For `maybe`:** read its `blockers` and say what would unblock it, such as "set API_TOKEN in the worker's environment" or "replace the deploy action step". Don't silently promote it.
   - **Agent tasks** (`kind: agent-task`, or work the user describes): good when the task is well scoped, has a clear done state, and touches different files than the other lanes. Read the issue with `gh issue view <n>` before judging.
   - **Your own session:** if you're about to run a long test suite or build in this conversation, or the user has queued several independent tasks, those are candidates too. Write them as job files the same way.
4. **Plan.** Present a short table: what to offload, where it would likely go (`fleet place <job> --json`), estimated time, and why. Also list what to keep local and why. Fit the plan to free lanes. If there are more candidates than lanes, order them by value.
5. **Write the job files.** Run `fleet audit --write .fleet/jobs` for mechanical candidates and edit them as needed. For agent tasks, write a brief (goal, scope, done state, "commit when finished") and a job file with `brief = "<file>"` and `tools = ["claude"]`, or whichever harness the user uses. The job format is in the `fleet-offload` skill.
6. **Hand off.** Ask whether to run the plan. When the user says yes, follow `fleet-offload` for each job, one `fleet place` / `fleet run` at a time.

## Notes

- If `dirty` is true, lanes only get the last commit. Say so before planning.
- Estimates come from earlier lanes first, then from GitHub Actions medians for whole workflows. Mark guesses as guesses.
- `.fleet/jobs` is the conventional place for job files. Suggest adding `.fleet/` to `.gitignore` if the user doesn't want job files committed.
- Don't dispatch anything from this skill.
