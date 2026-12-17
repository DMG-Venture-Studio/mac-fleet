# pg-template

Stage: turbo

Builds: An opt-in, per-repository database service on each worker, so a test lane gets a fresh, already-migrated PostGIS database in about a second instead of starting a database stack and running every migration itself. A repository turns it on in `fleet.toml` (a `[repos.<name>]` entry with a database setting; off by default, so a repository that says nothing sees no change). On a worker that runs such a repository's lane, fleet starts one long-lived Postgres server the first time it is needed, under the same lock that hands out lanes, so two lanes starting at once start one server. Its data lives on a RAM disk with durability switched off, because it holds test data only and is rebuilt on demand. Fleet builds one template database, empty but fully migrated, and keys it by a hash of the repository's migration files and lock file: a change to either builds a new template, and an unchanged pair reuses the old one. Each lane is handed two variables, the server's admin URL and the template's name, and clones its own database from the template. The Postgres comes from the repository's own container image (the one its tests already use), so version and extensions match. Fleet adds a small services module in `fleet_lib/` and one lane-runner subcommand in `worker/lane`. The few lines in the target repository's own test setup that use the clone are that repository's to add; this gate hands them over as a short note and changes nothing in it. Restoring a dev data dump onto a worker is not built.

Demo: Demo by: agent (the timings and clone results are measured, not judged). The agent turns the service on for a small throwaway repository whose migrations create one table with a PostGIS column, then runs `fleet exec -q` jobs that each clone a database and print its table list. Each job's output must show the migrated table and the PostGIS extension, and the second and later clones must be reported in under 2 seconds against a template already built. The agent then edits one migration file and runs again: a new template must be built and the next clone must show the changed table. Break it: start six lanes at once on a worker with no server running, then kill the server and start two more; exactly one server may start in the first burst, and the later two lanes must either get a restarted server or fail with a named `FLEET-ERROR` line, never hang and never hand back a half-built database.

Depends on: none (it builds on the lane lock and `fleet.toml` as they stand; `detach-and-fast-tests` has shipped).

Decided: `project-scope` (fleet stays optional: with the service off, or no worker reachable, lanes run exactly as today; tests never touch the real machine, so every test uses a stand-in database program; agent demos throughout). Secrets reach a worker on SSH stdin only, so a database password, if the image needs one, is made per server start and passed that way, never on a command line.

Decide by proof: Where the server data lives. Options: a RAM disk with durability off (recommended), or the worker's SSD with durability off. Measured: the time to clone the template, and the time to build it, on a worker, over 20 clones each. Criterion (a proposal): the RAM disk is used unless the SSD's median clone is within 25 percent of it; the outcome becomes a dated decision record naming the rejected option.

Open: `pg-template-server-source`, which Postgres to run (recommendation: the repository's own container image, because its tests then see the same version and extensions as they do today; MacPorts is the other option). `pg-template-dev-data`, whether to restore a dev data dump onto workers (recommendation: no, build only the empty migrated template, because the target repository's own rule says its dev database is never restored on a worker and only the owner may change that rule).

QA:
- The pytest file for this gate, run with `uv run --group dev pytest -q`: with a stand-in database program (a script that records its calls, no real Postgres, no Docker, no real RAM disk): the service starts once under concurrent lane starts; the template name changes when a migration file or the lock file changes and not when other files do; a lane gets the two variables only when the repository opted in; an unreadable or half-built template is rebuilt, never handed out; a server that died is restarted; with the service off, lane output is byte-for-byte what it is today.
- `shellcheck` over the lane runner and this gate's proof script, the script added to the shellcheck line in the project instructions and in CI.
- This gate's proof script, run with `sh`, on a real worker: builds the template for the throwaway repository, times 10 clones, prints the median, fails unless it is under 2 seconds and every clone shows the migrated table and PostGIS; it removes its databases and stops its server on exit.
- `./fleet test -q --timeout 10m -- tests`, so the whole suite still passes.
- `fleet doctor` names the service's state (off, running, template built or stale) for a repository that opted in.

Tried to break:
- Six lanes starting at once on a worker with no server; two lanes asking for a template that is half built.
- The server killed mid-clone; the RAM disk missing or full; the worker rebooted (RAM disk gone, template stale).
- A migration file touched but not changed (same content), renamed, deleted, or added in a subfolder; the lock file changed alone.
- A repository with no migrations, or with migrations that fail: the lane must get a plain error naming the migration, not a broken template left behind and reused.
- Two repositories on one worker using the service: their servers, ports, templates and clones must not collide.
- A clone made while the template is being rebuilt; a lane that exits without dropping its database (leftover clones must be reaped by `fleet gc` or the next start, not pile up).
- A database name or URL containing shell characters; a secret appearing in a process listing or a log.
- The service turned on for a worker that has no Docker, or an image that does not have PostGIS: refused by name at turn-on, never at the first lane.

Acceptance: The agent runs the demo above, including the break step, and every command in the plan's Proof block passes after the red lane's record is clear; no demo is run by the owner (`Demo by: agent`). The owner can then say: "Test lanes get a migrated database in a second."
