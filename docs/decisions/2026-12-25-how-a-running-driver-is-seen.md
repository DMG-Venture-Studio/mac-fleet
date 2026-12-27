# A running serial-build driver is seen as a live headless `claude -p` in the project

Date: 2026-12-25. Settled by measurement in the gate `fleet-stays-current`.

## Decided

**A process whose program is `claude` (or a binary under `claude/versions/`), started with `-p` or `--print`, is a driver at work in the project that holds its working folder** (read with `lsof`). An ended process is gone from the list, so it holds nothing back. A driver is always running one such session while it builds; the seconds between two sessions are missed, and an update then is harmless to it, because Claude Code keeps the old version's binary and the old plugin folder on disk.

A running session and driver keep the Claude Code they started on: the native install keeps each version in its own folder under `~/.local/share/claude/versions/`.

## Rejected

- Matching serial-build's script names or reading its driver logs: fleet would break when serial-build renames a file.
- A marker serial-build publishes: it has none today.

## Reopens if

serial-build publishes a running-driver marker, or a driver is found to do work with no `claude -p` alive.
