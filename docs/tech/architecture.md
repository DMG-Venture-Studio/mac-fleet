# Architecture

Role: why the code is the way it is, current state, indexed by stack. Code comments cite entries
here by anchor, for example `docs/tech/architecture.md#toolchain`. Rewritten when a decision
changes; the history is in `docs/decisions/`. Never holds status or plans.

## Python CLI and library

**One library, thin commands.** Each command is a module in `fleet_lib`; the plugin's shim calls the same CLI, so sessions and people use one code path.

**Placement is reserved under a lock.** Parallel jobs spread across workers instead of piling onto one.

**A detached job is a handle with a record.** `fleet exec --detach` writes a record under `<state>/detached/<handle>/` and `fleet wait` accepts only handles that have one, so it never touches a lane started by `fleet run` or a test shard. A job that ran on a worker is that lane; one no worker could take runs here, in the background, on a checkout of the snapshot (`tree.noindex`; not the live tree, which the session keeps editing). A detached job that must wait for a lane or for the main Mac's load has a `waiting` record and a background placer that holds the record's lock, then turns it into a lane or local record, or writes why it never ran as the result `fleet wait` reads (120 after `--wait-max`, 121 when stopped). A local job runs in its own process group, so `fleet stop` ends the job and its children. Its state is files: the job is running while a lock file is held, ended when its exit-code file exists, lost when the lock is free and the file is missing, so nothing depends on a process id staying unique. The saved copy of a lane's log is the longest one fetched, because a log only grows and the processes that fetch it (`fleet wait`, the watcher, `fleet stop`) can ask before the job's last line or after the lane is cleaned; only the process that moves the lane to its end state replaces it regardless. A lane is not cleaned until its output is saved here or the worker says it no longer has the lane, since cleaning removes the only other copy.

**Test times belong to the repository, not the folder.** `fleet test` stores them under `<state>/durations/<hash>.json`, keyed by the repository's first root commit, so clones, worktrees and forks share them however their remotes are written; with no commits, or in a shallow clone (whose oldest commit is only where it was cut), the `origin` URL, and failing that the folder name. Each file names what it is keyed by and is ignored if that differs. A file left from when times were kept per folder name is taken over only when at least half its tests are in the run's collection, since another repository of that name may have written it, and is renamed either way.

**`fleet test` keeps each repository's collected test ids.** They are stored under `<state>/collect-cache.noindex/<repository>/`, so a second run skips the collection lane. The key is the snapshot's test configuration (every file pytest reads it from, `pytest.toml` and `.pytest.ini` included), its lock files and any file the pytest arguments name by content, the names of every file of whatever type (pytest also collects `test*.txt` doctests and whatever a `doctest_glob` or plugin picks up, so adding any file collects afresh), the runner, the arguments and the plugin; each entry also records the content of every test module and `conftest.py`. A source edit still hits, because the key holds names and only tests and conftests are checked by content. A test list built from data outside those files can change without a miss; a shard that cannot find an id then drops the entry and the run collects afresh once. `--recollect` ignores the cache. The cache is used only when the pytest arguments name no file of configuration or arguments and no plugin (no `-c` or `--config-file`, no `@file`, no `-p`): what such a file or module does to the test list cannot be read from the snapshot, so a run that names one always collects afresh and stores nothing (`args_cacheable` in `fleet_lib/testrun.py`).

**The main Mac's load limit gates every run fleet starts here on its own.** The fallback of `fleet exec` and `fleet run --wait`, a detached job run here and `fleet test` falling back (`fleet_lib/loadguard.py`) read the load, add the CPU threads of fleet's own local runs of the last 60 seconds (`<state>/local-jobs/`, which load1 does not show yet), decide and write their own record in one `lanes.lock()` section, and wait outside it until `[local] load_max_per_core` allows or `--wait-max` passes (exit 120, `main_mac_busy`). `--here` skips the check. An unreadable load lets the run go with one line, so the fleet never blocks work on a broken reading. `fleet status` shows the same verdict (`main_mac`), and `--can-start` answers it as an exit code.

**`fleet exec` and `fleet test` wait for a lane through one loop.** `fleet_lib/waitroom.py` re-places every interval and probes the workers again at most every 15 seconds; the caller passes the writers for its own state, so a test run keeps its fair-share record and `fleet exec` writes none. `fleet status` shows `lanes_for_new_caller`: the lanes placement would put on the online workers (lanes and CPU threads free) and the caller's max-min share beside the counted test runs.

**A probe reconciles the leases of the worker it reached.** The probe script reads the worker's boot time, lists its lane folders and counts a lane only when its tmux session is alive (or it started under 10 minutes ago). After a probe is saved, leases that began before the boot (by the worker's clock, corrected by the probe's own timing) or whose folder is gone are marked lost with the reason; a lease saved after the probe's list was taken is never judged by it, and an unreadable boot time spares those only it could have dropped.

**Bulky folders fleet writes on the main Mac end in `.noindex`.** Spotlight skips them: a detached job's checkout, a test run's folder, the collected-test cache, and the snapshot and hand-off temporary folders. The state root and its small records keep their names.

## Worker lane runner

**A shell script, so a worker needs nothing installed.** It runs each lane in its own tmux session and records the outcome where the driver can read it.

**A lane is handed the worker's Docker endpoint.** Libraries that drive Docker read `DOCKER_HOST` or dial the default socket, never the command line tool's active context, so the runner exports that context's endpoint (read with `DOCKER_HOST` unset, so one left in the tmux server's environment can't hide it), with its TLS settings (once `DOCKER_HOST` is set, clients stop reading the context, so a TLS tcp context's certificates would be lost), or writes `no Docker engine here` and the reason to the lane log before the command runs. The runner does not judge the engine itself: it follows the recorded write check (next paragraph), so a lane and placement never disagree about one record. When there is no record for the endpoint the context names now, or the record is outdated, the lane has the check made and waits for it, up to 60 s; with no result by then it gets no endpoint. An engine that dies after a passing check is still handed to lanes until that pass expires, up to 900 s. The shell files and the command can still set their own.

**Whether Docker works is checked by writing, outside the probe.** An engine can answer a ping and refuse every write, so the runner creates and removes a small volume. A probe has seconds and the engine may hang, so the probe only reads the last result (`~/.fleet/docker-state`) and starts a detached check when that is old: 900 s after a pass, 60 s after a failure. Until a worker's first check has finished, having an engine socket counts as up. A worker whose engine is down is not given jobs or shards that need Docker, and the reason is shown; other work still goes there.

**Each lane owns 100 ports.** Lanes on one worker share its network, so two suites picking fixed ports collide. A lane claims the lowest free block from 20000 to 29999, below macOS's ephemeral ports, and gets `FLEET_PORT_BASE` and `FLEET_PORT_COUNT`. A lane holds its block, as it holds its warm slot, while its tmux session is alive, whatever its state says: a stopped lane's teardown still runs there with its containers on those ports. A block whose lane's session has ended is taken by the next claim, so a killed lane or a reboot needs no cleanup.

## toolchain

**Python through uv, pinned by `uv.lock`.** Every command runs as `uv run`; nothing is installed globally.

**The suite runs on the fleet.** `./fleet test -q -- tests` splits it across the free worker lanes, waits (up to `--wait-max`, then exit 120) when every reachable worker is busy, and runs here, split across local processes, only when no worker is reachable, every one is a misfit, or `--here` is given; short of `--here` it first waits for the main Mac's load to allow it. Runs started together share the workers max-min, each keeping a record under `<state>/test-runs/active/`; a run here is never counted. Placement says why a worker was rejected as one of `unreachable`, `capacity`, `misfit` or `stale_probe`, and the waiting logic reads that kind, never the text. Continuous integration runs the same suite on Linux with shellcheck.

**Generated files are never hand-edited.** `uv.lock`, from `pyproject.toml` by `uv lock`; committed so every machine resolves the same versions. Each generated path and the command
that regenerates it are listed in `.claude/serial-build.json`; a hook refuses a hand edit to one
and names the command, because a hand edit is silently lost on the next regeneration.

**Local gates name the line in the session that wrote it.** The checks in
`.claude/serial-build.json` run from hooks: the edit checks after every edit to their paths, the
stop checks when a session ends its turn with uncommitted changes under their paths that have not
yet passed. Both run the same commands listed in `CLAUDE.md`, so a session and a person run the
same thing.
