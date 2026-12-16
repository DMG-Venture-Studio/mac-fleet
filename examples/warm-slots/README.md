# Warm slots with a Docker Compose stack

What a repo commits so `fleet exec` reuses its dependencies and its stack from one lane to the next.
Copy the files into your repo:

| File | What it does |
|---|---|
| `tools/stacks.py` | Compose project name and host ports hashed from the checkout path (the Prove Land pattern) |
| `.fleet/lane-pre.sh` | Before the command: `uv sync` (a no-op in a warm slot), then `stacks.py up` |
| `.fleet/lane-post.sh` | After the command, even on failure or Ctrl-C: keeps the stack up in a slot, `down -v` in a fresh worktree |
| `.fleet/keep` | Extra ignored paths kept when a slot is reset |
| `compose.yaml` | A Postgres service on the port stacks.py picks |

On a worker, a lane runs in `~/.fleet/slots/<repo>/<n>`. Before the command, fleet resets the slot to
the commit it was sent (`git checkout -f --detach`, then `git clean -ffdx` except `.venv`,
`node_modules`, the tool caches, `target` and what `.fleet/keep` or `[repos.<name>] keep` add). The
path is the same every time, so `stacks.py` gives the same project name and ports, and
`docker compose up -d --wait` finds the stack the last lane in that slot left running.

When every slot is busy, or `slots = false`, the lane gets a fresh worktree in `~/.fleet/work/<id>`,
which is removed afterwards; `lane-post.sh` tears its stack down. A stack that is left behind
anyway (a crash, a killed session) shows up in `fleet doctor` and `fleet gc`, which only ever
removes compose projects whose every container was started from a gone directory under `~/.fleet`.

Try it from your repo: `fleet exec -- uv run pytest`, twice. The second run skips the setup.
