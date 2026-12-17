# mac-fleet

Role: what the product is, who it is for, and what it deliberately is not. Current state only;
rationale for each choice lives in the decision records, and pending work lives in the roadmap.

## What it is

mac-fleet turns spare Macs into extra compute that any Claude session on the main Mac reaches for on its own: it runs a slow command, a sharded test suite or a headless agent on a worker and brings the result back. It never blocks work when the workers are gone; the session simply carries on with one machine.

## Who uses it

Fili and every Claude session Fili runs on the main Mac (the driver), in any repository, plus the agent lanes those sessions start on the workers. Nobody sits at a worker.

## What they do today instead

Without it everything runs on one machine: full test suites, Docker builds and long data jobs queue behind each other on the main Mac's cores, sessions wait on them, and two 64 GB workers sit idle.

## What failure looks like

The fleet's ceremony costs more time than it saves, and sessions stop reaching for it.

## Goals

- A session's slow work finishes sooner because it ran on idle workers, without the session being told how.
- A test suite that took minutes on one machine comes back in a fraction of that, split across every free lane.
- Work keeps going when no worker is reachable: it runs on the main Mac and says so in one line.
- Fili is asked only what is Fili's to decide; everything else runs unattended.

## Not this

- Not a cluster scheduler or a cloud service: a handful of the owner's own Macs on a private network.
- Not something a session depends on: every command falls back to running locally.
- Not a place to keep state: workers hold nothing a fresh setup cannot recreate.

## How it is built

- Python 3.11 or later, run through uv: the CLI and its library, chosen for one readable codebase with no build step.
- pyinfra: provisioning the Macs, because it is plain Python over SSH.
- Tailscale and SSH (with connection reuse): reaching the workers from anywhere.
- tmux on each worker: one session per lane, so work survives a dropped connection.
- A Claude Code plugin: the skills, the session-start hook and the CLI shim that sessions use.

Deployables:

- The fleet CLI and library, run from this checkout on the driver.
- The lane runner, installed on each worker by provisioning.
- The Claude Code plugin, installed on every Mac from this repository's marketplace.
