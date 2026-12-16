# Changelog

## Unreleased

- **`fleet update [--check] [--only HOSTS] [--yes]`**: one command to run after any change. It compares the running fleet with the latest release on main (plugin.json on GitHub via `gh api`, else raw.githubusercontent.com; offline is tolerated), says to run `/plugin update fleet@mac-fleet` when the plugin is behind (and doesn't roll out the older version unless you say so), and from a clean contributor checkout offers `git pull --ff-only` and restarts on the new code. It then runs `fleet up` (the same function) on every online worker, runs `fleet doctor`, and walks through the one-time hands-on steps doctor found, per worker, each asking y/N first with No as the default: lock screen off (`ssh -t <worker> 'sysadminctl -screenLock off -password -'`), Claude sign-in for agent lanes (`ssh -t <worker> claude setup-token`, then the token is pasted into a hidden prompt and written to the worker's `~/.fleet/secrets.env` over SSH stdin with umask 077; never echoed, logged or put on a command line), and FileVault off (the tradeoff explained, then `ssh -t <worker> sudo fdesetup disable`). Then doctor runs again and prints what's left. Without a terminal, or with `--check`, it lists the steps with the commands to run by hand and exits 0. `--yes` accepts the git pull only, never the password, token or FileVault steps.
- `fleet doctor` reads each worker's lock screen state (`sysadminctl -screenLock status`, no password) and notes it when it's on.
- Doctor findings carry an optional `step` (`screen_lock_off`, `claude_token`, `filevault_off`) naming the hands-on step `fleet update` can do for them; the sign-in, lock screen and FileVault fixes point at `fleet update`.

## 0.7.0 (2026-12-16)

- **Plugin-only install (#20).** The Claude Code plugin now carries the `fleet` CLI, so `/plugin install fleet@mac-fleet` is all a driver needs (plus uv); no clone of mac-fleet and no `FLEET_HOME`. `plugin/cli/` holds relative links to the CLI's files, which Claude Code replaces with the files when it copies the plugin into its cache. The plugin's copy keeps its virtualenv in `~/.cache/fleet` and uses the shipped `uv.lock` as is (`uv run --frozen`), so nothing is written into the plugin cache. Its `bin/fleet` runs, in order: a checkout named by `FLEET_HOME`, a checkout recorded by `./fleet` (contributors), nothing on a worker Mac (workers never drive), else the bundled CLI.
- **Per-user home.** Config and state moved out of the checkout: `${XDG_CONFIG_HOME:-~/.config}/fleet/fleet.toml` (copied from the shipped defaults on first run) and `${XDG_DATA_HOME:-~/.local/share}/fleet/state`, or `$FLEET_HOME/fleet.toml` and `$FLEET_HOME/state`. `FLEET_STATE` and `FLEET_CONFIG` still override one at a time. A checkout that still has its own `state/` keeps using it until the per-user state exists, says once how to migrate, and `fleet doctor` notes it. `fleet init --json` reports the paths under `home`.
- **`fleet migrate-home [--dry-run] [--json]`** moves a checkout's `state/` into the per-user home (a rename on one filesystem, otherwise copy to a temporary folder, rename, then remove; modes and symlinks kept, key contents never read or printed), copies `fleet.toml` (tracked in git, so the checkout keeps it) unless a per-user one exists, and repoints `~/.ssh/config.d/fleet` at the moved admin key. It is idempotent, won't merge two states, and refuses while a `fleet watch` runs against the checkout.
- **`fleet roles --user`** prints a paragraph for `~/.claude/CLAUDE.md`: the workers (with their lanes, from the last `fleet up`) are extra compute any session can reach for with `fleet exec` (full suites, Docker builds, anything over `local_below_min` minutes, long suites split into parallel execs), and what stays local. It never writes a file. `fleet init` lists it as a next step.
- `fleet exec` no longer ends with "result on branch lane/<id> (fleet collect ...)" for a lane it has cleaned up. It now says `cleaned up lane <id> on <host>`, or that it kept the lane and why.
- The cmux adapter, run by hand, finds the same state folder as fleet.
- **Lid-closed laptops** (`[laptop] lid_closed`, per machine `lid_closed`). A laptop standing with its lid shut sleeps on lid close whatever `sleep 0` says. `true` makes `fleet up` run `pmset -a disablesleep 1` through the existing passwordless pmset rule, `false` turns it back off, and unset leaves it alone. The shipped fleet.toml sets it to true. `fleet up` warns about heat on battery.
- **`fleet exec [--host H] [--pull] [--secret NAME] [--keep] [--timeout T] [--local-ok] [--json] -- <command...>`** (part of #20): runs one command on a worker from any git repo, with no job file. It snapshots the working tree (uncommitted and untracked-but-not-ignored files included) into a commit built from a copy of the index, so refs, the index, the stash and your files are untouched; the snapshot's objects sit unreferenced in your object store until `git gc` prunes them. The job is placed automatically (always offloaded; `needs.docker` when the command mentions docker/compose/buildx; `--local-ok` runs it here when no worker fits), runs in the subfolder you're in, streams its output and exits with the command's status, with the same codes as `fleet run --wait`. `--pull` applies a successful lane's changes to the working tree, unstaged, or keeps them as branch `lane/<id>` if they don't apply cleanly. One argument is a shell line run as-is by the worker's shell; several are passed as exact words. `--secret NAME` (repeatable) sets `needs.secrets`. The lane's worktree is removed from the worker when it ends, unless the command failed or `--pull` fell back to a branch (`--keep` keeps it). Untracked files over 50 MB in total get a warning naming the biggest.
- `fleet run`'s dirty check uses `git --no-optional-locks status`, so dispatching never rewrites your index.
- The `fleet-offload` skill now tells sessions to reach for `fleet exec` for long test suites, Docker builds and multi-minute commands, and to keep quick work local.
- **Hand-off is a git bundle, not a push** (#10). `fleet run` used to `git push` the commit to the worker, which ran the repo's pre-push hook on every hand-off. That blocked any ref but the checked-out HEAD in repos whose hook checks it, and ran minutes of pre-push checks before each lane. The driver now builds a bundle in a throwaway repo that borrows the source repo's objects (nothing is written into your repo), leaves out commits the worker already has, and the worker's new `lane receive` fetches it. Run `fleet up` once so workers get the new lane runner. An older runner gets a clear error saying so.
- **`fleet run --wait job.toml`:** starts the lane, streams its output, and exits with the job's own exit code, so a repo can add `check-remote: ; fleet run --wait .fleet/check.toml`. Distinct codes for nothing fits (120), stopped elsewhere (121), lost (122), `--timeout` (124), dispatch error (125) and Ctrl-C (130, which stops the lane on the worker). `--host` and `--json` work with it. Jobs that placement keeps local run here and exit with their status. (#2)
- The plugin's `fleet` command on a worker Mac now says it is a fleet worker and to run fleet from the driver, instead of asking for a checkout. (#8)
- **Headless agent lanes (#3):** an `[agent]` table in a job file (`cli`, `permission_mode`, `allowed_tools`, `disallowed_tools`, `max_turns`, `max_budget_usd`, `model`). With no `command`, fleet builds `claude -p "$(cat "$FLEET_BRIEF")"` plus those flags, shell-quoted, and adds the CLI to `needs.tools`. A brief is required. Permission modes are checked against Claude Code's list. `max_turns` uses `--max-turns`, which works but is hidden from `claude --help`.
- fleet refuses `bypassPermissions` and `--dangerously-skip-permissions` (in `[agent]` or in a hand-written `command`) unless the job sets `allow_bypass = true` under `[agent]`. The check runs when a job file is loaded and again at dispatch, so queued jobs are covered.
- `fleet doctor` checks that Claude Code is signed in on each reachable worker, over SSH in the lane's login shell, with `claude auth status`. Only a yes/no comes back; no token or credential is read or printed. The fix says how to sign in from the driver.
- **`fleet roles` (#6):** prints a short paragraph for a repo's CLAUDE.md: the driver is the only seat, workers run fleet lanes only, heavy work goes through the fleet with `fleet run --wait`. Built from `fleet.toml` and the known machines; `--plain` and `--json`. It never writes files. `[fleet] driver` names the driver (default: its hostname). `fleet init` and the `fleet-init` skill offer it.
- README, `examples/job.toml` and the `fleet-offload` skill use `[agent]`, and say plainly that workers don't host interactive sessions.
- **Per-repo worker setup.** A repo commits `.fleet/worker-setup.sh`, and `[repos.<name>] path = "..."` with `setup = true` in `fleet.toml` makes `fleet up` run it on every worker: as the normal user, with a clean environment, in the lanes' login shell, with stdin closed. Only the version committed at `HEAD` ships. It gets `FLEET_REPO`, `FLEET_MACHINE`, `FLEET_REPO_SHA`, `FLEET_SETUP_DIR` and `FLEET_REPO_GIT`. A script that calls sudo is refused; root packages stay in `fleet.toml`. Each run gets `[repos.<name>] setup_timeout` seconds (default 600), enforced on the driver through the SSH call; a timeout is reported as a failed setup and the rest of `fleet up` continues.
- The `fleet up` report shows each repo's setup result under each machine, with the script's last lines. Full output goes to `state/logs/setup/<machine>/<repo>.log`, and `fleet doctor` flags failed or skipped setups.
- **`fleet doctor` checks version pins.** For each `[repos.<name>]` with a `path`, it reads `[tool.uv] required-version`, `.tool-versions`, `.nvmrc`, `.node-version` and `engines.node`. It compares them with the binary each worker finds first, both over plain SSH and in the lanes' login shell, and names the binary that wins and any matching copy further down `PATH`.
- **Container lanes.** `[needs] image = "..."` runs the lane command inside that Docker image, with the worktree mounted at `/work`. It implies `docker = true`, so the worker needs only OrbStack. It wraps whatever command the job ends up with, including the one built from `[agent]`, and `needs.tools` are then not required on the worker.
- **`fleet audit` finds a repo's real work** (#7):
  - GitHub Actions matrix jobs become one candidate per combination, with `${{ matrix.* }}` filled in and `include`/`exclude` applied as GitHub does.
  - Run steps honour `working-directory` (workflow and job `defaults.run`, and per step). Multi-line steps run under `bash -e -o pipefail` instead of being flattened with `&&`, which broke `if` blocks.
  - A CI job whose command still holds `${{ ... }}` is left out and counted in `summary.skipped_unexpanded`.
  - CI jobs that write to `$GITHUB_OUTPUT`, `$GITHUB_STEP_SUMMARY` and the like are marked maybe. Env var names CI sets are listed in the notes.
  - Makefiles and justfiles in subfolders (up to 4 levels, skipping hidden, vendored and git-ignored folders) add their check, test, lint and build targets as `make -C <dir> <target>`. `check`, `test`, `ci` and `verify` targets count as test suites.
  - Durations: this repo's finished fleet lanes for the same command first, then per-job GitHub Actions timings, then the whole-workflow median. Every estimate names its source; CI-derived ones are marked `est_guess` and shown as `~12m`.
- **Secrets for lanes without the login Keychain (#4).** Jobs list the environment variable names they need in `[needs] secrets`. Each probe reports which of those names a worker can provide over plain SSH (names and source only, never values), from `~/.fleet/secrets.env` (mode 600, written by you, loaded by `~/.fleet/env`) or from Doppler.
  - `[secrets]` in `fleet.toml`: `provider = "doppler"`, optional `project` and `config`, and `names` to check on every probe. The Doppler service token lives only in each worker's `~/.fleet/secrets.env`.
  - `fleet place` and `fleet drain` skip a worker missing a needed secret and say which. A cached probe that never checked a needed name is refreshed.
  - The lane runner fetches names that aren't already set with `doppler run --no-fallback --only-secrets ...`; without a provider it fails at once with exit code 78, naming the missing variables.
  - `fleet doctor` warns per job and worker when a named secret can't be read over SSH (from `[secrets] names`, queued jobs, and `--job <file>`), and flags a readable `secrets.env` or a Doppler CLI that is missing or can't list names.
  - Secret values never go into `state/`, logs, events or lane payloads. The README explains why the login Keychain doesn't work over SSH.
  - Container lanes (`[needs] image`) get the named secrets as `docker run -e NAME` (names only; docker reads the values from the lane's environment). `[agent]` lanes can name `CLAUDE_CODE_OAUTH_TOKEN`, and doctor's sign-in fix now points to `~/.fleet/secrets.env` for it, so there's one documented route.
- **Unattended reboot check (#5).** `fleet doctor` gives each worker a verdict, "comes back unattended after reboot: yes/no", with reasons and fixes, from FileVault, `fdesetup supportsauthrestart`, automatic login, and whether Tailscale runs as a boot-time daemon or only as the app. `pmset` autorestart off on a desktop is a note (it matters after a power cut, not a reboot). `--no-reboot` skips it.

## 0.6.0 (2026-12-15)

- **MacPorts on Intel Macs.** Homebrew moved Intel to Tier 3 in September 2026 (no CI, no new bottles) and stops running there in September 2027. `package_manager = "auto"` now uses MacPorts on Intel and Homebrew on Apple Silicon; it can be set for the whole fleet or per machine.
- `bootstrap.sh` on Intel installs the Command Line Tools, then the MacPorts package for that macOS version (only after it passes Gatekeeper), then the base ports and the `tailscale` port, which runs at boot.
- On MacPorts Macs, apps named by Homebrew cask (OrbStack, AlDente) come from the cask's signed DMG, checked against its SHA-256. `[apps.<name>]` pins a download.
- `fleet up` installs missing ports only if passwordless sudo for `port` is already set up. Otherwise it prints the `ssh -t <mac> sudo port install ...` line to run. No new sudo rule is added.
- `[base] brew` is now `[base] packages`, and `[macports] names` maps names that differ. The old `brew` key still works.
- `fleet doctor` shows provisioning errors and warnings saved by `fleet up`.

## 0.5.0 (2026-12-15)

- **`fleet engines`:** moves from Docker Desktop to OrbStack without stopping other sessions' work.
  - `status` shows each machine's engines, docker context, and Docker Desktop stacks mapped to repos.
  - `plan` creates a checklist on the board, `handoff` lets each repo's session stop its own stack, and `migrate` runs OrbStack's migration and switches the context.
  - `resume` brings each stack back up on OrbStack, and `retire` quits Docker Desktop.
- `fleet doctor` flags both engines running at once, and a docker context still pointing at Docker Desktop.
- `fleet board` and `fleet top` show migration progress.
- New `fleet-orbstack` skill.
- Messages and docs now say OrbStack where they meant the Docker engine. The README notes OrbStack's license for commercial use.

## 0.4.0 (2026-12-15)

- **One shared queue across repos:** `fleet propose`, `fleet queue`, `fleet approve`, `fleet reject`, and `fleet audit --propose [--approve]`. Proposals record their repo and session, and re-proposing the same job is ignored.
- **`fleet drain`, the orchestrator:** fair share across repos by running lanes per unit of priority, `[repos.<name>] max_lanes` caps, a `touches` overlap guard, and `--dry` to see why work waits. `auto_drain = true` lets the background watcher keep draining.
- **`fleet board`:** one view of this Mac (load, memory, live agent sessions per repo), the workers, every lane, the queue, and a per-repo rollup.
- **`fleet top`:** live interactive board with keys to attach, approve, drain, toggle auto-drain, collect, stop and reject.
- **`fleet insights`:** finds lost parallelism in the logs (main Mac saturated while workers idle, queue not draining, capacity-bound time with a `per_lane_gb` check, hot repos, tiny lanes, repeated rejections, overlap and cap holds, approval and start waits).
- **More logs:** placement decisions go to `logs/placements.jsonl`, and probe history now records the main Mac and queue depth.
- **New `fleet-board` skill.** `fleet-audit` and `fleet-offload` now take the board into account.
- **Fix:** the lane runner now finds its own folders from where it's installed rather than from `$HOME`.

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
