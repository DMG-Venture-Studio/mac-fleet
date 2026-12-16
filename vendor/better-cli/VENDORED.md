# Vendored: better-cli

- **Source:** https://github.com/yogin16/better-cli
- **Commit:** `11bde57` (merge of PR #2, `island-wire`)
- **Vendored on:** 2026-12-16
- **License:** Apache-2.0 (`LICENSE` in this folder, unmodified). Attribution is in the repo's `NOTICE`.

## What it is and why it's here

An agent skill with guidance on designing command-line tools for humans and AI agents: stdout vs stderr, exit codes, `--json` envelopes, actionable errors, TTY and `NO_COLOR` handling, `--help` examples and completion. mac-fleet's CLI is read mostly by agent sessions, so contributors follow it when they change fleet's CLI surface. `docs/cli-audit.md` (when present) rates fleet against its checklist.

It's contributor tooling only. It is not part of the fleet plugin: `plugin/` doesn't link `vendor/`, so plugin users don't get it, and Claude Code doesn't load it as a skill from here. Point a session at `vendor/better-cli/SKILL.md` when you want it to follow the guide.

## What was copied

`SKILL.md`, `README.md`, `LICENSE` and `references/*.md`, byte for byte. Left out: the upstream marketplace and editor manifests (`.claude-plugin/`, `claw.json`, `package.json`, `AGENTS.md`, `.github/`, `.cursor/`, `.windsurf/`, `.clinerules/`) and `PUBLISHING.md`. They only repackage the same guidance for other tools.

Don't edit the copied files. Put fleet-specific notes in this file or in `docs/`.

## Refreshing it

```sh
git clone https://github.com/yogin16/better-cli "$TMPDIR/better-cli"
git -C "$TMPDIR/better-cli" log -1 --format='%h %s'        # the new commit
git -C "$TMPDIR/better-cli" diff 11bde57 HEAD -- SKILL.md README.md LICENSE references/
```

Read the whole diff before copying. It's third-party text that agents read, so check it's still plain CLI-design guidance: no instructions aimed at the agent, no links or scripts to fetch or run. Then:

```sh
cp "$TMPDIR/better-cli"/{SKILL.md,README.md,LICENSE} vendor/better-cli/
rm -r vendor/better-cli/references && cp -R "$TMPDIR/better-cli/references" vendor/better-cli/
```

Update the commit and date above (and `NOTICE` if the license changed), then commit with `git add vendor/better-cli NOTICE`.
