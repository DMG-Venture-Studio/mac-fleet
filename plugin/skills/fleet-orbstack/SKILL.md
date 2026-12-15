---
name: fleet-orbstack
description: Move a machine's containers from Docker Desktop to OrbStack without breaking running sessions, then retire Docker Desktop. Use when the user wants to switch to OrbStack or wind down Docker Desktop, when the board or doctor shows an OrbStack migration waiting on this repo, or when docker commands are still going to Docker Desktop.
---

# fleet-orbstack: from Docker Desktop to OrbStack, one repo at a time

OrbStack is the Docker engine mac-fleet uses: the same `docker` CLI and Docker API, lighter on memory. The copy itself is a single command. The care goes into not stopping another session's containers mid-work, so the move is a checklist that every session can read:

**plan → each repo hands off → migrate → each repo resumes → retire Docker Desktop**

The state lives in `state/engines/<host>.json`. `fleet board --json` (under `engines[]`) and `fleet doctor` both show it.

## Licensing

OrbStack requires a paid license for business, commercial or freelance use: $8 per user per month, one license per person across their Macs. Personal use is free. Make sure the user knows this before migrating work machines. Docker Desktop is free for companies with fewer than 250 employees and less than $10M in revenue.

## Steps

1. **See where things stand:** run `fleet engines status --all --json`.
   - For each machine: which engines are installed and running, the current docker context, and every Docker Desktop stack mapped to its repo.
   - `verdict` is one of `docker desktop only`, `both engines running`, `orbstack only` or `docker desktop installed, not running`.
2. **Plan, once per machine, with the user's go-ahead:** `fleet engines plan` for this Mac, or `--host <worker>`. Docker Desktop must be running so its stacks can be listed. Plan creates one checklist entry per stack.
3. **Hand off, from each repo's own session, at a safe point:**
   - Only hand off the stacks that belong to the repo you're working in, and only once nothing in flight depends on them: tests finished, no migrations half-applied.
   - Run `fleet engines handoff <repo> --by "<agent>:<repo>"`. It stops that repo's compose project on Docker Desktop and keeps its containers and volumes for the copy.
   - If the stack belongs to another repo, don't stop it. Tell the user which session still needs to hand off; the board lists them under `waiting_handoff`.
4. **Migrate, once every stack is handed off:** confirm with the user, then run `fleet engines migrate`. It runs OrbStack's migration, which copies containers, images and volumes and leaves Docker Desktop's data in place, then switches the docker context to `orbstack`. `--force` skips stacks that never handed off; use it only if the user says those stacks don't matter.
5. **Resume, from each repo's own session:** run `fleet engines resume <repo>`, which starts the same stack on OrbStack. Check it with your usual health check or tests. If `compose start` fails, the error suggests `cd <dir> && docker --context orbstack compose up -d`.
6. **Retire Docker Desktop,** once every stack that was running has resumed and the user agrees: `fleet engines retire`. It quits Docker Desktop and leaves OrbStack as the context. Two steps are left for the user:
   - turn off "Start Docker Desktop when you sign in", or uninstall it
   - once sure, reset or delete Docker Desktop's data to free the disk

## Workers

Workers set up by `fleet up` already have OrbStack. If `fleet engines status --all` shows Docker Desktop on a worker, run the same steps with `--host <worker>`. Lanes there have no session to hand off for them, so check `fleet lanes` first and don't migrate under running lanes.

## Don't

- Don't stop, hand off or resume stacks that belong to another repo's session.
- Don't migrate, use `--force` or retire without the user's go-ahead.
- Don't delete Docker Desktop's data yourself.
