# Architecture

Role: why the code is the way it is, current state, indexed by stack. Code comments cite entries
here by anchor, for example `docs/tech/architecture.md#toolchain`. Rewritten when a decision
changes; the history is in `docs/decisions/`. Never holds status or plans.

## Python CLI and library

**One library, thin commands.** Each command is a module in `fleet_lib`; the plugin's shim calls the same CLI, so sessions and people use one code path.

**Placement is reserved under a lock.** Parallel jobs spread across workers instead of piling onto one.

## Worker lane runner

**A shell script, so a worker needs nothing installed.** It runs each lane in its own tmux session and records the outcome where the driver can read it.

## toolchain

**Python through uv, pinned by `uv.lock`.** Every command runs as `uv run`; nothing is installed globally.

**The suite runs on the fleet.** `./fleet test -q -- tests` splits it across every free worker lane; with no worker it runs here. Continuous integration runs the same suite on Linux with shellcheck.

**Generated files are never hand-edited.** `uv.lock`, from `pyproject.toml` by `uv lock`; committed so every machine resolves the same versions. Each generated path and the command
that regenerates it are listed in `.claude/serial-build.json`; a hook refuses a hand edit to one
and names the command, because a hand edit is silently lost on the next regeneration.

**Local gates name the line in the session that wrote it.** The checks in
`.claude/serial-build.json` run from hooks: the edit checks after every edit to their paths, the
stop checks when a session ends its turn with uncommitted changes under their paths that have not
yet passed. Both run the same commands listed in `CLAUDE.md`, so a session and a person run the
same thing.
