# An older version is put back with the tools that installed the newer one

Date: 2026-12-25. Settled by measurement in the gate `fleet-stays-current`, on the main Mac and the worker i9a.

## Decided

- **A plugin** is put back by checking its marketplace's clone out at the commit whose `plugin.json` has the old version, running `claude plugin update <id>`, then returning the clone to its branch. Measured in a throwaway `CLAUDE_CONFIG_DIR`: `claude plugin update` moved 2.0.0 down to 1.0.0 and `claude plugin list --json` then named 1.0.0. The clone is shallow on both Macs, so it is deepened first.
- **Claude Code** is put back by `claude install <version>`. Automatic updates would replace it, so on a worker the pin also sets `env.DISABLE_AUTOUPDATER` to `1` in `~/.claude/settings.json`, and the undo removes it.
- **A plugin whose marketplace updates itself** (`autoUpdate` true) does not stay back. On a worker the pin turns that flag off; on the main Mac the pin is refused and names the flag. A third-party marketplace has it off unless someone turned it on.
- **The lane runner** is put back from the copy kept under `<state>/versions/lane/<sha>`.
- **A checkout** is put back with `git reset --keep <commit>`, which refuses to lose uncommitted changes.

## Rejected

- Writing Claude Code's install record to point at the kept cache copy of a plugin: that file is Claude Code's own, and its shape can change under fleet.
- Adding the marketplace again at a tag (`owner/repo#ref`): it rewrites the user's settings, and no releases of serial-build are promised as tags.

## Reopens if

`claude plugin update` stops moving a plugin down, or `claude install <version>` stops installing an older one.
