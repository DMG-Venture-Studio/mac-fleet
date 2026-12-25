# Installed plugins are read with `claude plugin list --json`, in each project's folder

Date: 2026-12-25. Settled by measurement in the gate `fleet-stays-current`, on the main Mac and the worker i9a.

## Decided

**`claude plugin list --json`, run in the project's folder for a project or local install.** `enabled` depends on that folder: the same install reads `false` from the home folder and `true` inside the project. It matches what a new session loads. A project folder that no longer exists reads `unknown`.

## Rejected

- Reading `~/.claude/plugins/installed_plugins.json` and each project's settings: faster than 0.45 s per folder, but it is Claude Code's own record and fleet would have to repeat its rules for what is enabled.

## Reopens if

Reading the projects one by one makes `fleet doctor` slow enough to matter.
