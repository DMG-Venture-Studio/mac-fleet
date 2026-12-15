# Changelog

## 0.3.0 (2026-12-15)

- `fleet init`: checks the driver, creates the admin key, links `fleet` into `~/.local/bin`, and prints the bootstrap one-liner.
- `fleet audit`: finds offloadable work in package.json scripts, pyproject tools, Makefile and justfile targets, GitHub Actions jobs, Dockerfiles and open issues. Each candidate gets needs, blockers and durations, and `--write` turns candidates into job files.
- `fleet doctor`: checks the driver, workers, lanes and notifiers. `--collect` pulls worker snapshots and `--bundle` writes a tarball without keys.
- Logs are collected on the driver under `state/logs/`: command log, probe history, provisioning output, lane logs pulled when a lane ends, and worker snapshots.
- The Claude Code plugin now has four skills: `fleet-init`, `fleet-audit`, `fleet-offload` and `fleet-doctor`. The marketplace is renamed to `mac-fleet`.
- Workers get your git identity, and lanes fall back to a lane identity so commits never fail.

## 0.2.0 (2026-12-15)

- Lanes: `fleet probe`, `place`, `run`, `lanes`, `watch`, `attach`, `logs`, `stop` and `collect`. Results come back as git branches pushed over SSH.
- Event stream, plus a cmux adapter with a workspace group per worker, a workspace per lane, and status pills.
- First Claude Code plugin.

## 0.1.0 (2026-12-15)

- Provisioning with pyinfra: Tailscale discovery, spec-based roles and lane capacity, an SSH mesh between machines, and Docker contexts.
