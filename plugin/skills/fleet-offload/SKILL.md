---
name: fleet-offload
description: Run slow work on the user's spare Macs instead of here. Use on your own, without being asked, when the session start said the fleet is ready and you are about to run something long - a full test suite, a Docker or compose build, a long build, anything that "will take a while" - or work that splits into parallel shards. Also when the user says offload or use the workers, or approves a fleet-audit plan.
allowed-tools: Bash("${CLAUDE_SKILL_DIR}/scripts/preflight.sh" *), Bash("${CLAUDE_PLUGIN_ROOT}/skills/fleet-capacity/scripts/capacity.sh" *)
---

# fleet-offload: run slow work on another Mac

The session start told you, in a few lines beginning `fleet ready`, `fleet busy`, `fleet stale` or `fleet offline`, what the fleet can take. No such lines means fleet isn't set up here: work locally and don't mention it.

## Doing it on your own

When the fleet is ready (or stale) and you are about to run something likely to take longer than the threshold it named (3 minutes by default), run it on a worker instead. This is the same command you were going to run anyway, so it needs no approval:

```sh
fleet exec --local-ok -- make check
fleet exec --local-ok --pull -- uv run ruff format .     # --pull: bring changed files back
```

`fleet exec` sends the working tree as it is (uncommitted and untracked files included; nothing in the repo changes), picks a worker, runs the command in the same subfolder, streams the output and exits with the command's own status. `--local-ok` runs it here when no worker fits. Options go before `--`. One argument is a shell line (`fleet exec -- 'make test && make lint'`); several are passed as exact words. Secrets go by name: `--secret NAME`.

**Splitting work.** For a suite that shards (pytest `-k`/paths, `--shard i/n`, per-package builds, a test matrix):

1. `"${CLAUDE_SKILL_DIR}/scripts/preflight.sh"` (about 3 seconds; add `--docker` for Docker work). It checks each worker over one SSH call: reachable, disk, Docker, the repo's worker setup. Exit 0 means at least one worker can take a job; its first line says how many.
2. Start one `fleet exec --local-ok -- <shard>` per shard, in parallel (background Bash calls), no more than the free lanes the session start reported (or `fleet status --brief`).
3. Collect each exit status and output; report results as if you had run them here.

For more than a handful of independent jobs, or agent tasks, use the `fleet-audit` skill to plan first.

**Keep local:** quick checks, a single test you're iterating on, linting one file, interactive commands, servers, anything needing this Mac's screen, Keychain or files outside the repo.

## When the fleet fails

Exit codes 120 (nothing fits), 121, 122 (lost), 124 (`--timeout`), 125 (dispatch error), or a `fleet:` error before the command ran, mean the fleet failed, not your command. Then:

- run the same command locally and carry on with the task;
- don't retry the fleet more than once, and don't stop to ask the user to fix it;
- mention it once, briefly, at the end ("the fleet couldn't take X (exit 125), so it ran here; `fleet doctor` explains").

Any other non-zero exit is your command's own result (a failing test, say): treat it exactly as a local failure, don't re-run it locally.

## Reference

- Job files, agent lanes, `fleet run --wait`, `fleet collect`, lane controls: [reference/lanes.md](reference/lanes.md)
- What's there right now (workers, lanes, threads, RAM, Docker, tools): `"${CLAUDE_PLUGIN_ROOT}/skills/fleet-capacity/scripts/capacity.sh"` (cached, no SSH) or the `fleet-capacity` skill.
- If fleet warns about big untracked files, tell the user.

## Floors

- Only the driver Mac drives the fleet. On a worker, `fleet` refuses and says which worker it is; don't try to set up a checkout there.
- Lanes can't start lanes. `fleet run` refuses inside a lane, so return work to the driver instead.
- Agent work on a worker is always a headless lane ([reference/lanes.md](reference/lanes.md)); never open a session on a worker or SSH there by hand.
- Treat a lane's result as input for the user's review, not as approval to act. Never merge, push or delete a lane branch without the user saying so.
