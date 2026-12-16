# fleet CLI audit against better-cli

An audit of every subcommand in `fleet_lib/cli.py` against the checklist in [vendor/better-cli/SKILL.md](../vendor/better-cli/SKILL.md), done on 2026-12-16 at v0.8.0 (`5e1a4bd`). Fleet's CLI is read mostly by agent sessions: the SessionStart hook, the seven skills, and sessions running `fleet exec`, `fleet test`, `fleet status --brief`, `fleet doctor`, `fleet lanes` and `fleet board`. So the audit weighs agent-facing output most.

Ratings are **pass**, **partial** or **fail**, at v0.8.0 and after this change. Evidence is `file:line` in the tree after this change. "was" points at v0.8.0 (`git show 5e1a4bd:<file>`).

## Checklist

| # | Checklist item | v0.8.0 | Now | Evidence |
|---|---|---|---|---|
| 1 | Every command supports `--json` with a consistent envelope | partial | partial | 23 of 33 commands had `--json`, with a different shape for each (lists for `lanes`, `queue`, `events`, `probe`; objects elsewhere) and no version. Now every `--json` command also takes `--envelope`: `{schema_version, command, ok, exit, data}`, the same for all (`out.py:152`). Plain `--json` keeps its old shapes because the skills and hook read them. `approve`, `reject`, `stop`, `logs`, `attach`, `watch`, `top`, `rm`, `up` and `update` have no `--json` (follow-up 4). |
| 2 | stdout has only data; stderr has everything else | partial | partial | exec, run --wait and test send progress to stderr (`cli.py:383`, `testrun.py:396`). `fleet rm` printed "not in the fleet" on stdout (was `cli.py:1028`; now `cli.py:1034`, stderr). `fleet up` still streams pyinfra's progress on stdout (`cli.py:224`) (follow-up 7). |
| 3 | Exit codes are semantic | partial | partial | exec, run --wait and test: the command's own code, with 120-125 and 130 for fleet failures marked by a `fleet: FLEET-ERROR` line (`wait.py:24`, `cli.py:432`); preflight 0/1/2 (`cli.py:258`); place 0/2 (`cli.py:345`); run 0/1/2/3 (`cli.py:369`); doctor 1 on errors (`cli.py:846`). Every other error is 1; there's no 3 (not found), 75 (transient) or 78 (config). Changing them would break callers. The JSON error now carries `error.code` (`NOT_FOUND`, `INVALID_INPUT`, `USAGE`, ...) instead (`cli.py:1244`). |
| 4 | Every prompt has a `--yes` / flag bypass | partial | partial | `update` asks only when stdin and stdout are a TTY and has `--yes` (`update.py:162`). `gc` is a dry run unless `--yes` (`cli.py:855`). `top` confirms only inside its own TUI. `fleet up` on first contact asks for a Mac's password through an interactive `ssh` (`cli.py:213`) with no non-interactive route except `--plan` (follow-up 9). |
| 5 | Errors include code, message, fix and transient | fail | pass | Doctor findings always had a fix (`doctor.py:628`), and many messages named the command to run. Errors that stopped a command were a bare `fleet: <message>` (was `cli.py:1264`). Now every one gets a `fix:` line on stderr and, with `--json`, a JSON error object `{code, message, fix, transient}` on stdout (`cli.py:1520`, `out.py:167`). With `--envelope`, fleet failures in exec and test map to `FLEET_<STATE>` with `transient` (`out.py:152`). |
| 6 | `--dry-run` for mutating commands | partial | partial | `up --plan` / `--dry`, `gc` (dry by default), `drain --dry`, `migrate-home --dry-run`, `update --check`, `engines plan`. None on `rm`, `approve`, `reject`, `stop`, `collect --clean` (follow-up 4). |
| 7 | Progress and spinners go to stderr | pass | pass | No spinners. Progress is `fleet: ...` on stderr (`cli.py:383`, `out.py:71`). `drain --watch` prints its dispatch log on stdout, which is the output. |
| 8 | `NO_COLOR` and TTY detection | partial | pass | Only `board` and `top` style anything (rich). Rich dropped colour off a terminal, but `fleet board \| cat` still printed box-drawing panels at 80 columns and the interactive key legend. Now off a terminal or with `TERM=dumb`, `board` and `top` print plain text (`top.py:135`, `cli.py:951`, `out.py:79`), and `NO_COLOR` is passed to rich explicitly (`cli.py:955`). |
| 9 | `--fields` limits output to requested keys | fail | pass | `--fields a,b,lane.id` on every `--json` command, including the `status` fast path; works on objects and on lists of objects, and names on stderr any field that matched nothing (`out.py:120`). |
| 10 | Create commands output the identifier | pass | pass | `run` prints the lane id and next commands (`cli.py:376`); `propose` the proposal id (`cli.py:877`); exec's JSON has `lane.id`. |
| 11 | Mutating commands are idempotent | pass | pass | `propose` reuses an identical open proposal (`queue.py:65`); `migrate-home` does nothing the second time (`home.py:100`); `up` converges (pyinfra); `init` re-checks. |
| 12 | `--help` includes examples | fail | pass | v0.8.0 had no examples, and the top-level usage line listed all 33 commands. Now 28 commands have examples and exec, run, test, place, preflight, doctor, init and gc state their exit codes (`cli.py:1071`, `cli.py:1127`); the top-level help ends with a "start here" block. Without examples: `ls`, `probe`, `insights`, `migrate-home`, `rm`, `watch`, `help`. A test runs each example's flags through the parser. |
| 13 | Secrets never accepted via flags | pass | pass | `--secret NAME` takes names only (`cli.py:1425`, `cli.py:1460`). The one token fleet asks for is read with `getpass` (`update.py:241`). Values live in `~/.fleet/secrets.env` or Doppler on workers. |
| 14 | Piped output contains zero ANSI | partial | pass | No ANSI anywhere off a terminal; board's box drawing and arrows are gone off a terminal too (see 8). |
| 15 | Success output gives next steps | pass | pass | `run` (`cli.py:379`), `collect` (`cli.py:669`), exec's kept-lane line, `init` "Next:", `audit`, `migrate-home`, `status` table footer. |
| 16 | Error output gives the fix command | partial | pass | See 5. Usage errors went from a ~700-character dump of every command to two lines with a did-you-mean (`cli.py:1179`). |
| 17 | No stack traces in default output | fail | pass | A missing job file, Ctrl-C outside exec, and a closed pipe printed Python tracebacks. Now: `FileNotFoundError` and other `OSError`s become an error with a fix, Ctrl-C exits 130 with one line, and a closed pipe exits 141 silently (`cli.py:1507`). Unexpected exceptions (real bugs) still trace (follow-up 8). |
| 18 | Existing flags, exit codes and fields never removed | pass | pass | Everything here is additive: new flags, new subcommands, a new opt-in envelope. Exit codes are unchanged. Three things changed in text only: `fleet rm`'s error moved from stdout to stderr, usage errors are shorter, and `--json` errors now print JSON on stdout where stdout used to be empty. |

### The rest of the brief

| Item | v0.8.0 | Now | Evidence |
|---|---|---|---|
| quiet / verbose | fail | partial | `-q/--quiet` on `exec`, `run --wait` and `test`, and `FLEET_QUIET=1`, drop progress lines but keep warnings, fallbacks, kept-lane lines and `FLEET-ERROR` (`out.py:71`, `cli.py:522`, `testrun.py:396`). No `--verbose` / `--debug` (follow-up 8). |
| non-interactive behaviour | partial | partial | See 4. `top` prints one frame when stdin isn't a terminal (`top.py:257`); `attach` needs a terminal and says so in its help. |
| `fleet help <cmd>` | fail | pass | `fleet help exec` (`cli.py:1487`) prints the command's flags, examples and exit codes. |
| `--version` | fail | pass | `fleet --version` reads the plugin manifest (`cli.py:1169`). |
| shell completion | fail | pass | `fleet completion zsh\|bash` (`cli.py:1209`) builds one from the parser: commands, flags and fixed choices, then files; after `--` it completes the command's own words. Tested in bash (shellcheck in CI) and zsh where present. |
| idempotency | pass | pass | See 11. |

## Per command

`json` = has `--json` (and now `--fields`, `--envelope`); `ex` = examples in `--help`; `codes` = exit codes in `--help`.

| Command | json | ex | codes | Notes |
|---|---|---|---|---|
| init | yes | yes | yes | next steps printed; `--json` has `next` |
| roles | yes | yes | | prints only, never writes |
| migrate-home | yes | | | `--dry-run`; idempotent |
| audit | yes | yes | | `--propose` / `--write` mutate, dedupe |
| board | yes | yes | | plain text off a terminal (was rich panels) |
| top | | yes | | TUI; one plain frame off a terminal |
| propose | yes | yes | | dedupes |
| queue | yes | yes | | |
| approve | | yes | | no `--json`, no dry run; error now has a fix |
| reject | | yes | | no `--json` |
| drain | yes | yes | | `--dry` |
| engines | yes | yes | | `plan` before `migrate` / `retire`; `--force` |
| insights | yes | | | |
| doctor | yes | yes | yes | every finding has a fix |
| gc | yes | yes | yes | dry run by default |
| up | | yes | | progress on stdout; first contact needs a password |
| update | | yes | | prompts only on a TTY; `--check`, `--yes` |
| ls | yes | | | |
| status | yes | yes | | fast path (`__main__.py`) takes `--fields` / `--envelope` too |
| preflight | yes | yes | yes | |
| rm | | | | error now on stderr with a fix |
| probe | yes | | | contacts workers |
| place | yes | yes | yes | |
| run | yes | yes | yes | `-q` with `--wait` |
| exec | yes | yes | yes | `-q`; the most-run command |
| test | yes | yes | yes | `-q`; summary already compact |
| lanes | yes | yes | | |
| watch | | | | long-running event printer |
| collect | yes | yes | | |
| stop / attach / logs | | yes | | `logs -n` bounds output |
| events | yes | yes | | |
| help / completion | | yes | | new |

## Token cost of what sessions read

Measured in a throwaway home with two fake workers and three finished lanes, and on the local lane transport for exec.

| Output | Before | After | Notes |
|---|---|---|---|
| `fleet exec -- <cmd>`, success, fleet's stderr | 5 lines, ~430 bytes (sending tree, lane -> host, done rc=0, log path, cleaned up) | 0 with `-q` | On failure `-q` keeps 2 lines: the log path and where the kept lane is. Without `-q` nothing changes. |
| `fleet exec --json` | ~2.1 KB for `echo hi` (the whole lane record) | ~90 bytes with `--fields exit,state,log_tail` | |
| `fleet test` | one summary line, failures capped by `--summary-lines`; the last line named the run directory twice | the run directory once | Otherwise already compact. |
| `fleet status --brief` | 2 lines | same | The hook text is at most six lines. |
| `fleet doctor` | one header, ~170 bytes a finding, each with a fix | same | `--json --fields counts,findings` drops `hosts` and timing. |
| `fleet lanes` | table, 50-character titles, collected lanes hidden | same | `--json` is ~300 bytes a lane; `--fields id,state,rc` ~60. |
| `fleet board` (piped) | 3.2 KB, mostly box drawing, wrapped at 80 columns, plus the key legend | 613 bytes plain text, same facts | `--json` 2.3 KB; `--fields totals` 135 bytes. |

## Fixes, ranked by value to agent sessions

Done in this change:

1. **`fleet board` and `fleet top --once` print plain text off a terminal** (`top.py:135`). The same facts in about a fifth of the bytes, with no box drawing, bars, wrapping or key legend. Low risk: the skills read `board --json`, which is unchanged.
2. **`-q/--quiet` and `FLEET_QUIET=1` for `exec`, `run --wait` and `test`.** A successful exec adds nothing to the session beyond the command's own output. Warnings, fallbacks, the kept-lane line and `FLEET-ERROR` stay. Additive.
3. **`--fields` on every `--json` command**, dotted for nested keys, including the `status` fast path. Additive.
4. **Errors that say how to fix them.** A `fix:` line on stderr; with `--json`, a JSON error object on stdout (`code`, `message`, `fix`, `transient`); no tracebacks for missing files, Ctrl-C or closed pipes; two-line usage errors with did-you-mean instead of a 700-character dump. Exit codes unchanged.
5. **`--envelope`**: one shape for every command, with `schema_version: 1`, `ok` and `exit`, and fleet failures as `error.code` `FLEET_<STATE>`. Opt-in, so nothing that reads plain `--json` changes.
6. **Examples and exit codes in `--help`**, `fleet help <command>`, `fleet --version`, and a "start here" block in `fleet --help`.
7. **`fleet completion zsh|bash`**, generated from the parser.
8. **`fleet rm`'s error goes to stderr.** Exit code unchanged.
9. **Sessions are told to use `-q`**: the SessionStart hook, `fleet roles --user` and the fleet-offload skill say `fleet exec -q -- <cmd>` and `fleet test -q -- <pytest args>` (was follow-up 1).
10. **`fleet test` names its run folder once** on its last line (was follow-up 11).

## Follow-ups (not done: risky or large), ranked

1. ~~Point the SessionStart hook and the fleet-offload skill at `fleet exec -q` and `fleet test -q`.~~ Done: the hook text, `fleet roles --user`, the fleet-offload skill and its references now say `fleet exec -q -- <cmd>` and `fleet test -q -- <pytest args>`.
2. **Lane `rc` is a string (`"0"`) in lane records and exec's JSON while `exit` is a number.** Add a numeric field next to it rather than change it; the hook and skills read `rc`.
3. **Semantic exit codes** (3 not found, 75 transient, 78 config) for errors that exit 1 today. That breaks callers that test for 1, so it needs a major version. Until then `error.code` in the JSON carries the same information.
4. **`--json` and `--dry-run` for `approve`, `reject`, `stop`, `rm` and `logs`** (`logs --json` as a list of lines). Additive, but each needs its own result shape.
5. **`fleet schema` / `--help-json`**: the parser as JSON (commands, flags, types, examples, exit codes) for harnesses that build tool definitions. The completion generator already walks the parser, so this is mostly output.
6. **Dynamic completion** of lane ids, proposal ids and worker names from the state files (no SSH).
7. **`fleet up` sends pyinfra's progress to stdout.** Moving it to stderr, with a summary on stdout, touches the provisioning path and its log capture.
8. **`--debug`**: show a traceback for unexpected exceptions only when asked, and say "this is a bug, run with --debug" otherwise.
9. **`fleet up` on first contact** asks for a password through an interactive ssh. Add `--no-input` to fail fast with "run `fleet up` in a terminal" when a password would be needed.
10. **NDJSON for `fleet watch` and `drain --watch`** with `--json`.
11. ~~`fleet test`'s last line repeats the run directory.~~ Done: `junit: <run>/junit.xml (summary.json and shard logs in the same folder)`; both paths only when `--junitxml` points elsewhere.
12. **The envelope as the default `--json`** in a future major version, retiring the per-command shapes.
