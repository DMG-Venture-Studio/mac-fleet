# The latest versions are read where Claude Code itself installs from

Date: 2026-12-25. Settled by measurement in the gate `fleet-stays-current`, on the main Mac and the worker i9a.

## Decided

- **Claude Code**: npm's dist-tags (`https://registry.npmjs.org/-/package/@anthropic-ai/claude-code/dist-tags`), the tag named by that Mac's `autoUpdatesChannel` (`latest` when unset). Measured: `latest` 2.1.358 was the version installed on the main Mac.
- **A plugin**: the `plugin.json` on the default branch of its marketplace's repository (read with `gh`, then anonymously), which is what `claude plugin marketplace update` then `claude plugin update` installs. A directory marketplace is read from its folder. Any other source reads `unknown`.
- Both are read by the main Mac only, so no worker needs a login for it.

## Rejected

- `claude plugin list --available`: it leaves installed plugins out.
- `claude update` as the reader of the latest: it changes the install.

## Reopens if

Claude Code gains a command that says the latest version without installing it.
