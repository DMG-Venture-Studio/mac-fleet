---
name: fleet-doctor
description: Diagnose mac-fleet problems from checks and locally collected logs, explain them, and fix the safe ones with permission. Use when a lane failed or got lost, a Mac is unreachable or not picked, cmux isn't updating, setup seems wrong, or the user asks "what's wrong with the fleet", "fleet status" or "fleet doctor".
---

# fleet-doctor: find out what's wrong and what to do about it

`fleet doctor` runs deterministic checks on the driver, each worker, recent lanes and notifiers. Each finding has a `severity` (`error`, `warn`, `info`), the evidence and a `fix`. Doctor only reads; it never changes anything, except with `--fix` (and `--pin`, `--unpin`).

## Steps

1. **Run** `fleet doctor --json`. Add `--collect` when a specific machine or lane is misbehaving. It pulls a snapshot from each worker (lanes, tmux, disk, power, tools, the tail of failed lane logs) into `state/logs/workers/<name>.txt`.
2. **Report** errors first, then warnings, grouped by machine. One line each: what's wrong, then the fix. Leave notes out unless they explain the user's problem.
3. **Dig into the evidence** before guessing. Everything is local on the driver under `state/logs/`. `state/` is `~/.local/share/fleet/state` (or wherever `fleet init --json` shows `home.state`; an old checkout that hasn't run `fleet migrate-home` keeps its own `state/`):

   | File | What's in it |
   |---|---|
   | `lanes/<id>.log` | a lane's full output, saved when it ended (also `fleet logs <id>`) |
   | `fleet.jsonl` | every fleet command: arguments, exit code, duration, error |
   | `probe.jsonl` | every probe; use it for trends like flapping, throttling or memory |
   | `up-*.log` | full provisioning output |
   | `setup/<machine>/<repo>.log` | output of a repo's `.fleet/worker-setup.sh` on that machine, from the last `fleet up` |
   | `workers/<name>.txt` | latest worker snapshot (`--collect`) |
   | `notify.log`, `cmux.log`, `watch.log` | notifier and watcher output |

   `fleet events --json -n 50` shows the lane state history, and `state/lanes/<id>.json` holds each lane's lease.
4. **Fix.** Propose the exact command. Run it only after the user agrees, and only fixes from this list:
   - `fleet up --only <name>`: reinstall the lane runner, repair PATH, power settings or SSH config. Changes that machine, so confirm.
   - `fleet doctor --fix`: update what the Versions block shows as `behind` on every Mac. Run it first without `--yes` (off a terminal it prints the plan and changes nothing), show the plan and name the Macs it changes, then run it with `--fix --yes` only after the user's go-ahead or a standing approval. `--only <mac,...>` narrows it, `--wait-max <time>` waits for lanes to end. It never disturbs a running lane or driver.
   - `fleet lanes`: reconcile lanes and restart event flow. Safe.
   - `fleet collect <id>`: recover a finished lane's branch. Safe.
   - `fleet stop <id>`: stop a stuck lane. Interrupts work, so confirm.
   - `<root>/adapters/cmux/fleet-cmux doctor`, where `<root>` is the `root` from `fleet init --json` (the plugin's copy of the CLI, or a checkout): shows which cmux calls work on the user's version. Safe.

   Version pin and worker setup findings are fixed in the repo's committed `.fleet/worker-setup.sh` (or `fleet.toml` for packages that need root), followed by `fleet up --only <name>`, not by editing the worker's shell files over SSH. Suggest the change to the repo's own session; don't edit another repo.

   Findings with a `step` (`claude_token`, `screen_lock_off`, `filevault_off`) are one-time hands-on steps that `fleet update` walks the user through: Claude sign-in for agent lanes, lock screen off, FileVault off. They need the user's password or a pasted token, so tell the user to run `fleet update` themselves in a terminal window of their own (Claude's shell has no terminal to type into); don't run them from your shell and never ask for the password or token in chat. `fleet update --check` lists what's pending without changing anything, and you can run that.

   Anything else that needs hands on a worker (opening OrbStack, plugging in power, Tailscale login, Remote Login) goes to the user as a clear instruction.
5. **Verify** by running `fleet doctor --json` again and showing what changed.

## Common causes

| Symptom | Likely cause | Check |
|---|---|---|
| Lane fails in under 20s | Tool missing, bad command, or the agent CLI isn't logged in on that Mac | the `harness auth` / `fast failure` findings, `fleet logs <id>` |
| Lane `lost` | The Mac slept, rebooted (FileVault waits at the unlock screen) or left the tailnet | the `lost lanes` finding, `probe.jsonl`, that Mac's snapshot |
| Mac never chosen | On battery, Docker down, no free lanes, missing tool or secret, or a relayed link for heavy jobs | `fleet place <job> --json` → `rejected` |
| Lane exits 78 at once | The job's `needs.secrets` names a variable the worker can't provide over SSH | the `secret not readable over SSH` finding; the user adds it to `~/.fleet/secrets.env` on that Mac or to Doppler. Never ask for, print or copy the value |
| Worker gone after a reboot | FileVault waiting at the unlock screen, or Tailscale only as the app | the `unattended reboot` finding; someone must unlock it once, then follow its fix (`fleet update` offers FileVault off, with the tradeoff) |
| Mac unreachable | Asleep, Tailscale off, or Remote Login off | `tailscale status` on the driver |
| cmux not updating | No watcher running, or cmux calls failing | the `watcher` and `cmux calls failing` findings |
| Lane fails with the wrong tool version, or "uv/node not found" | The worker's SSH or lane shell finds a different binary than the repo pins (for example MacPorts' uv ahead of `~/.local/bin`, or a PATH fix only in `~/.zshrc`) | the `version pins` findings name the binary that wins in each shell and any matching copy further down PATH |
| A repo's tools are missing on one worker | Its `.fleet/worker-setup.sh` failed or wasn't committed | the `worker setup` finding, `state/logs/setup/<machine>/<repo>.log` |
| Containers "missing" or the wrong engine answers | Docker Desktop and OrbStack both running, or the context still on `desktop-linux` | the `two docker engines` and `docker context` findings; use the `fleet-orbstack` skill |

## Slow rather than broken

If nothing is failing but work is slow or waiting, run `fleet insights --json`. It reports where parallelism is lost: this Mac saturated while workers sat idle, approved work not draining, capacity-bound time, tiny lanes, hot repos, and Macs that keep being skipped. Use the `fleet-board` skill to act on it.

## Sharing

`fleet doctor --bundle` writes a tarball of logs and state without keys. Lane logs may contain secrets a command printed, so tell the user to read it before sharing.

## Don't

- Don't open or print anything in `state/keys/`.
- Don't delete logs or lanes to make findings go away.
- Don't run fixes outside the list above without the user asking.
