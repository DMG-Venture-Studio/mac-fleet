# exec-anywhere

Builds: `fleet exec -- <command>` (run this command on a worker Mac) works in a folder that is not in a git repository, by running the command on the main Mac. Today it runs nothing and exits 125, fleet's code for "could not start", with git's "not a git repository" message, even with `--here` (run on the main Mac now). The cause is that git is how fleet packs up a folder to send it, and how it finds the folder to run in.

- **It runs where you are, and says so.** The command runs in the current folder, with the same shell, output and exit status as any run fleet makes on the main Mac when no worker can take it. One line on standard error, shown even with `-q` (quiet), names the folder, says it is not a git repository so nothing can be sent to a worker, and gives the fix: run `git init` in the project's own folder. No worker is contacted, and fleet creates no repository itself.
- **The same care for the main Mac.** Without `--here`, the run first waits for the main Mac's load to be under its limit, up to `--wait-max` (how long fleet may wait), and exits 120 (fleet gave up waiting) if it never is. With `--here` it starts at once.
- **The options that need a worker.** `--remote-only` (never run on the main Mac) runs nothing, says why and exits 125, since waiting would not help. `--host <worker>` runs here with the same line, as it does when that worker cannot be reached. `--pull` (bring the worker's file changes back) has nothing to bring back: the command changes the folder directly.
- **A job in the background.** With `--detach` (start the job, print a handle, collect it later with `fleet wait`) the handle comes back at once and the job runs in the folder itself, not in a copy of it. Inside a repository a background job on the main Mac runs on a copy, so later edits do not reach it; here the line says that edits made while the job runs are seen by it. Fleet never copies, moves or removes the folder or anything in it.
- **Only a folder with no working tree.** A folder inside git's own `.git` folder, or inside a bare repository (one with no files checked out), counts too. A repository that git finds but refuses to read (owned by another user, or with a damaged settings file) keeps today's error with git's own message, so a broken project is not quietly run somewhere else.
- **What sessions read says it.** The fleet-offload skill (the plugin's instructions for when and how a session sends work to a worker), the text `fleet roles` prints and the README say that outside a git repository `fleet exec` runs on the main Mac.

Demo: Demo by: agent (the lines and exit codes are text that can be checked exactly). In a scratch folder with no repository, holding one script, the agent runs the script with `fleet exec` and sees its output, its own exit status, the one line naming the folder and the fix, and no `FLEET-ERROR` line (the line fleet prints when fleet itself failed). It starts the same script with `--detach` and collects it with `fleet wait`. It runs `git init` there and runs the command again: this time it goes to a worker. Break it: ask for `--remote-only` and see that nothing ran; spoil a repository's settings file (`.git/config`) so git refuses it, and see the old error, not a run here; after the background job ends, `fleet stop` and `fleet gc` (fleet's clean-up) it, and compare the folder's files with a list taken before.

Depends on: driver-load-guard (a run on the main Mac goes through the load check that gate builds, and both change the same part of `fleet exec`).

Decided: The fleet stays optional, so a folder fleet cannot send is run on the main Mac and not refused (see `project-scope`, the scope of the product). Fleet starts no run of its own on a busy main Mac, and `--here` is how a caller overrides that (see `no-worker-busy-mac` and `load-threshold`). The line with a fix hint and the agent demo come from the order brief to build this stage, which the owner confirmed; it is kept among the decision sources.

Decide by proof: none.

Open: `test-and-run-outside-git`, whether `fleet test` (a pytest suite split across the workers) and `fleet run --wait` (run a job file and wait) should also work with no repository (recommendation: not in this gate).

QA:
- A pytest file for this gate, run with `uv run --group dev pytest -q`, on throwaway folders with a stand-in fleet: a plain folder runs the command there with its own exit status, one explaining line, no `FLEET-ERROR` and no contact with a worker; the same for one quoted shell line and several words, for `-q`, `--json` (which gives the reason in its `fallback` field), `--here`, `--host` and `--pull`; `--remote-only` runs nothing and exits 125; a busy main Mac makes it wait, then exit 120, and `--here` does not wait.
- The same file for `--detach`: the handle returns before the job ends, with a free and with a busy main Mac; `fleet wait` gives its output and status; `fleet stop` ends it and its child processes; the folder's files are unchanged after wait, stop and `fleet gc`.
- A folder inside `.git` and a bare repository run here; a repository git refuses to read keeps exit 125 and git's message; a repository with no commit yet and an ordinary repository behave as before.
- A proof script (`tests/proof_no_repo.sh`), run with `sh`, on the real main Mac: runs the demo, break step included, and fails on any wrong line, status or changed file. It uses `--here` where the result must not depend on how busy the Mac is, and is added to the shellcheck line in the project instructions and in CI.
- `./fleet test -q --timeout 10m --wait-max 5m -- tests` passes.

Tried to break:
- A folder whose path holds spaces, quotes or a newline; a folder reached through a symbolic link; the user's home folder; a folder with no read or write permission; a folder deleted while the shell is still in it.
- A plain folder inside a repository (it is in that repository, and goes to a worker as before); a `.git` that is an empty folder or a file pointing nowhere; `GIT_DIR` set to a wrong place; git in another language; git not installed.
- A command that runs `git init`, or deletes the folder it runs in; a command that itself exits 120 or 125, or prints "not a git repository".
- A command that skips Claude Code's permission checks, which must be refused outside a repository exactly as inside one.
- `--detach` with `--wait-max 0` on a busy Mac; two background jobs in one folder; `fleet stop` while the job is still waiting for the load to drop.
- No workers set up, and every worker unreachable: the same one line, not a second one.

Acceptance: The agent runs the demo above, including the break step, and every command in the plan's Proof block passes after the red lane's record is clear; no demo is run by the owner (`Demo by: agent`). The owner can then say: "`fleet exec` works from any folder."
