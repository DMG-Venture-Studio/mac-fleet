# `fleet test`: a pytest suite across the fleet

Prefer this over starting several `fleet exec` calls with hand-picked `-k` or path shards. It needs no job file and no commit: like `fleet exec`, it sends the working tree as it is and changes nothing in the repo.

```sh
fleet test [-q] [--shards N|auto] [--cpus N] [--timeout T] [--rerun-failed] [--json] [--summary-lines K]
           [--junitxml PATH] [--collect-local] [--wait-max DURATION] [--here] [--runner CMD] [--docker] [--secret NAME]... [--keep]
           -- <pytest args...>
```

Run it from inside the repo; a subfolder is respected. `-q` drops fleet's progress lines on stderr (sending the tree, collecting, shard placement); the summary on stdout, warnings and `FLEET-ERROR` stay. Everything after `--` goes to pytest as written. Put fleet's options before `--`.

## What happens

1. **Collect** once: `pytest --collect-only -q <args>` in a lane (or here with `--collect-local`, which is quicker when the repo's environment is already set up here). pytest does the selecting, so markers, `-k`, `--deselect` and paths behave as usual.
2. **Balance** by test id using the durations fleet learned on earlier runs of this repo (unknown tests count as the median, or 1 s). `--shards auto` (default) plans enough shards that the slowest shard takes about as long as the slowest test, never shorter than 10 s each and at most 16, then takes what the workers have free. `--shards N` asks for N.
3. **Run** each shard as a lane on a worker, in a warm slot, with the repo's `.fleet/lane-pre.sh` / `lane-post.sh`. With pytest-xdist installed each shard runs `-n $FLEET_CPUS` (`--cpus N`, default 4; 1 without xdist). Tests marked `serial` (or the markers in `[test] serial_markers`) run in a shard of their own with `-n 0`.
4. **Merge** the shards' junit into one file and print the summary.

## Reading the result

```text
fleet test: 2 failed, 310 passed, 4 skipped in 95.3s · 6 shards on i9a, i9b · makespan predicted 71.0s, actual 78.4s
FAILED tests/test_api.py::test_export[csv] (tests/test_api.py:88)
  AssertionError: expected 3 rows
...
junit: <state>/test-runs/<run>/junit.xml (summary.json and shard logs in the same folder)
rerun only the failures: fleet test --rerun-failed
```

- Failures list the node id, where it failed and the first lines of the error, at most `--summary-lines` lines in all (default 20). The rest are in `<run>/summary.json`; each shard's full pytest output is `<run>/shard-N/log`. Open those only when a failure needs more context.
- `--json` prints one object: `counts`, `failures` (`id`, `outcome`, `message`, `where`, `shard`), `shards` (`host`, `lane`, `tests`, `predicted_s`, `actual_s`, `state`, `rc`, `log`), `wall_s`, `predicted_makespan_s`, `actual_makespan_s`, `junit`, `dir`, `exit`.

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | every test passed (skips are fine) | carry on |
| 1 | test failures (or tests that didn't run) | treat like a local failure: fix, then `fleet test --rerun-failed` |
| 2, 3, 4 | pytest couldn't collect or run a shard (error in a conftest, bad option, missing dependency on the worker) | read the lines printed; fix, or set the runner |
| 5 | no tests collected | check the args |
| 120 with `fleet: FLEET-ERROR 120 nothing_fits` | every worker stayed busy for `--wait-max` (default 30m); nothing ran here | run it again later; pass `--here` only when the user is waiting on the result |
| 121, 122, 124, 125 with `fleet: FLEET-ERROR` | the fleet failed: a shard stopped elsewhere or lost, `--timeout` passed, or a start may have reached a worker (125 is also a bad fleet option, such as `--shards many`) | run the suite locally once and mention it at the end |
| 130 | Ctrl-C; every shard was stopped | |

When every reachable worker is busy, `fleet test` waits for a lane: `fleet: waiting for a lane (<why>)` once, then it tries again every few seconds, holding nothing. `--wait-max DURATION` (default 30m; `0` = don't wait; a malformed or negative value is refused with 125) bounds it, and `--timeout` still bounds the whole run.

It runs here only when it must: no worker reachable, every reachable worker a misfit for the suite (no Docker, a missing tool, a job bigger than the worker), or `--here`. The first stderr line, even under `-q`, is `fleet: running here: <why>`. The run is split across local processes (no more than this Mac's threads, or `$FLEET_CPUS` inside a lane, divided by `--cpus`). That is not a failure. Runs started together share the workers: a run starts the shards its share allows and holds the rest back, split as planned, until one of its own lanes frees. A run here takes nothing from them.

`--json` also has `where` (`workers`, `here`, `workers and here`), `waited_s`, `share_shards` and, when anything ran here, `fallback`; the first summary line ends `· on the workers`, `· here: <why>` or `· on the workers and here: <why>`.

## The runner

fleet needs to know how pytest starts in a checkout on a worker:

- `--runner "uv run --group dev pytest"`, or write it after `--`: `fleet test -q -- uv run --group dev pytest -x`
- per repo in fleet.toml: `[repos.<repo>] test_runner = "..."`; for all repos: `[test] runner = "..."`
- otherwise: `uv run pytest` with a `uv.lock`, `poetry run pytest` with a `poetry.lock`, else `python3 -m pytest`.

## What the suite needs

If the suite needs a Docker engine (testcontainers, a compose stack the repo's `.fleet/lane-pre.sh` starts) or secrets from the worker, say so, or placement may pick a worker that can't run it:

- `--docker`, and `--secret NAME` for each environment variable it reads (repeatable; names only, never values);
- or once per repo in fleet.toml, so plain `fleet test -q -- ...` is enough: `[repos.<repo>] test_needs = {docker = true, secrets = ["DATABASE_URL"], ram_gb = 6}`. The flags add to it.

With no worker that has them free, the suite runs here.

## Other options

- `--rerun-failed`: only the tests that failed (or didn't run) in this repo's last `fleet test`, with the same options and runner; no collection. Extra args after `--` are added.
- `--timeout 20m`: stop every shard and exit 124 once that much time has passed.
- `--junitxml PATH`: where the merged junit goes (a `--junitxml` in the pytest args is used the same way).
- `--by file`: keep files whole instead of splitting by id; only for comparing.
- `--keep`: keep each shard's checkout on its worker (normally released when the shard ends).
