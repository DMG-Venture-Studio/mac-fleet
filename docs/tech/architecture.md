# Architecture

Role: why the code is the way it is, current state, indexed by stack. Code comments cite entries
here by anchor, for example `docs/tech/architecture.md#toolchain`. Rewritten when a decision
changes; the history is in `docs/decisions/`. Never holds status or plans.

## Python CLI and library

**One library, thin commands.** Each command is a module in `fleet_lib`; the plugin's shim calls the same CLI, so sessions and people use one code path.

**Placement is reserved under a lock.** Parallel jobs spread across workers instead of piling onto one.

**A detached job is a handle with a record.** `fleet exec --detach` writes a record under `<state>/detached/<handle>/` and `fleet wait` accepts only handles that have one, so it never touches a lane started by `fleet run` or a test shard. A job that ran on a worker is that lane; one no worker could take runs here, in the background, on a checkout of the snapshot (not the live tree, which the session keeps editing). Its state is files: the job is running while a lock file is held, ended when its exit-code file exists, lost when the lock is free and the file is missing, so nothing depends on a process id staying unique.

**`fleet test` keeps each repository's collected test ids.** They are stored under `<state>/collect-cache/<repository>/`, so a second run skips the collection lane. The key is the snapshot's test configuration (every file pytest reads it from, `pytest.toml` and `.pytest.ini` included), its lock files and any file the pytest arguments name by content, the names of every file of whatever type (pytest also collects `test*.txt` doctests and whatever a `doctest_glob` or plugin picks up, so adding any file collects afresh), the runner, the arguments and the plugin; each entry also records the content of every test module and `conftest.py`. A source edit still hits, because the key holds names and only tests and conftests are checked by content. A test list built from data outside those files can change without a miss; a shard that cannot find an id then drops the entry and the run collects afresh once. `--recollect` ignores the cache. The cache is used only when the pytest arguments name no file of configuration or arguments and no plugin (no `-c` or `--config-file`, no `@file`, no `-p`): what such a file or module does to the test list cannot be read from the snapshot, so a run that names one always collects afresh and stores nothing (`args_cacheable` in `fleet_lib/testrun.py`).

## Worker lane runner

**A shell script, so a worker needs nothing installed.** It runs each lane in its own tmux session and records the outcome where the driver can read it.

## toolchain

**Python through uv, pinned by `uv.lock`.** Every command runs as `uv run`; nothing is installed globally.

**The suite runs on the fleet.** `./fleet test -q -- tests` splits it across the free worker lanes, waits (up to `--wait-max`, then exit 120) when every reachable worker is busy, and runs here, split across local processes, only when no worker is reachable, every one is a misfit, or `--here` is given. Runs started together share the workers max-min, each keeping a record under `<state>/test-runs/active/`; a run here is never counted. Placement says why a worker was rejected as one of `unreachable`, `capacity`, `misfit` or `stale_probe`, and the waiting logic reads that kind, never the text. Continuous integration runs the same suite on Linux with shellcheck.

**Generated files are never hand-edited.** `uv.lock`, from `pyproject.toml` by `uv lock`; committed so every machine resolves the same versions. Each generated path and the command
that regenerates it are listed in `.claude/serial-build.json`; a hook refuses a hand edit to one
and names the command, because a hand edit is silently lost on the next regeneration.

**Local gates name the line in the session that wrote it.** The checks in
`.claude/serial-build.json` run from hooks: the edit checks after every edit to their paths, the
stop checks when a session ends its turn with uncommitted changes under their paths that have not
yet passed. Both run the same commands listed in `CLAUDE.md`, so a session and a person run the
same thing.
