# Installed plugins are read with `claude plugin list --json`, in each project's folder

Date: 2026-12-25. Settled by measurement in the gate `fleet-stays-current`, on the main Mac and the worker i9a.

## Decided

**`claude plugin list --json`, run in the project's folder for a project or local install.** `enabled` depends on that folder: the same install reads `false` from the home folder and `true` inside the project. It matches what a new session loads. A project folder that no longer exists reads `unknown`. An install recorded for a folder inside a repository whose root has its own install of that plugin is left out: a new session in that folder loads the root's, and `claude plugin update` there updates the root's (measured on i9a: the folder's record read 0.13.4, a session started there loaded 0.41.1).

## Rejected

- Reading `~/.claude/plugins/installed_plugins.json` and each project's settings: faster than 0.45 s per folder, but it is Claude Code's own record and fleet would have to repeat its rules for what is enabled.

## Reopens if

Reading the projects one by one makes `fleet doctor` slow enough to matter.
