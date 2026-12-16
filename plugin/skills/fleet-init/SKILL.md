---
name: fleet-init
description: Set up mac-fleet and add or retire worker Macs. Use when the user wants to start using fleet, connect spare Macs, add a new Mac, check that setup worked, retire a machine, or says "fleet init", "set up the fleet" or "add this Mac".
---

# fleet-init: set up the fleet and add machines

`fleet` is on your PATH while this plugin is enabled. The **driver** is the Mac you're running on. **Workers** are the Macs that run offloaded work. Workers are found through Tailscale.

If `fleet` says it can't find the checkout, the user needs to clone `DMG-Venture-Studio/mac-fleet` and run `./fleet init` once from that folder.

## 1. Check the driver

Run `fleet init --json`.

- `checks[]`: each item has `ok`, `required` and `fix`. Report any failed required check with its fix, and stop until those are fixed.
- `on_tailnet`: fleet Macs already visible on Tailscale.
- `next`: the remaining steps.

If the user wants `fleet` available in every terminal, run `fleet init --link`. It symlinks into `~/.local/bin`.

## 2. Add a worker

The user runs this **on the worker Mac**. It needs their password and a Tailscale login in a browser, so you can't run it for them:

```
curl -fsSL https://raw.githubusercontent.com/DMG-Venture-Studio/mac-fleet/main/bootstrap.sh | bash -s -- <name>
```

`<name>` is lowercase letters, digits and dashes, for example `i9a` or `studio`. Suggest one per machine, then wait until the user says bootstrap finished.

On an Intel Mac, bootstrap installs MacPorts and the base ports rather than Homebrew, because Homebrew has been Tier 3 on Intel since September 2026. It asks for the password and may show a Command Line Tools dialog. If `fleet up` later reports missing ports, give the user the `ssh -t <mac> sudo port -N install ...` line from its output to run. Don't add a sudo rule for `port`.

## 3. Provision

1. Run `fleet up --plan` and show which machines it will touch.
2. Get an explicit yes. `fleet up` installs software and changes settings on every online fleet Mac.
3. Run `fleet up`. On first contact it asks for the worker's password in the terminal. If you have no interactive terminal, ask the user to run `fleet up` themselves.
4. Read the report. Items under a machine are either warnings or steps only a person can do, like approving AlDente's helper or opening OrbStack once. List them for the user as a checklist. Signing in the agent CLI is done from the driver (`ssh -t <worker> claude`, then /login); `fleet doctor` checks it.

Run `fleet up --only <name>` to provision one machine, or `fleet up --dry` to preview changes.

## 4. Verify

Run `fleet doctor --json` and walk through the findings with the `fleet-doctor` skill. Setup is done when there are no `error` findings and every worker shows reachable.

## 5. Tell each repo's sessions who does what

Run `fleet roles` and show the user the paragraph. It says the driver is the only seat, workers run fleet lanes only (no interactive sessions, no unique state), and heavy work goes through the fleet. Offer to add it to the CLAUDE.md of the repo you're in. Edit a repo's CLAUDE.md only with the user's yes, and only the repo they name; `fleet roles` itself never writes files. `fleet roles --plain` drops the Markdown.

Workers never host interactive sessions. If a step seems to need someone at a worker, look for a way to do it from the driver first: `ssh -t <worker> ...` for a password or a one-time sign-in, or a lane.

## Retire a machine

Confirm first, then run `fleet rm <name>` followed by `fleet up`. The second run revokes its key on every other machine. If the Mac is still on Tailscale with a `fleet-` name, the next `up` adds it back, so tell the user to rename it or remove it from the tailnet.

## Don't

- Don't run `bootstrap.sh` over SSH. It needs the local user at the keyboard.
- Don't run `fleet up` or `fleet rm` without the user's go-ahead.
- Don't read, copy or print anything in `state/keys/`.
