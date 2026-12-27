# Source: the red-breaker agent's output for fleet-stays-current, 2026-12-25

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for fleet-stays-current cites it.

---

Tests ran outside the command sandbox, because it blocks the local sockets `tests/conftest.py` opens. Everything used stand-in Macs. No real worker, `claude` or `fleet up` was touched. All 18 findings failed when run in my workspace, `/tmp/claude-501/serial-build-501/1984470028/red-clones/run`.

## Findings
- red-pin-switches-project-branch: Putting a project's serial-build back runs `git checkout main` in the user's project instead of the marketplace clone, so the project is moved off its branch, the clone is left detached, and it still reports "pinned".
  Kind: the put-back leaves git on the wrong commit or branch.
  Test: tests/test_red_fsc_pin_switches_project_branch.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_pin_switches_project_branch.py -q -p no:cacheprovider`.
  Seen: `{'project': 'main'} != {'project': 'topic'}` and `{'marketplace': 'HEAD'} != {'marketplace': 'main'}`.
- red-interrupted-plugin-pin: [T5] A plugin put-back cut off halfway leaves the marketplace clone detached, and every later put-back of that plugin fails.
  Kind: the put-back leaves git on the wrong commit or branch.
  Test: tests/test_red_fsc_interrupted_plugin_pin.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_interrupted_plugin_pin.py -q -p no:cacheprovider`.
  Seen: `failed   fleet plugin on w1: putting fleet@mac-fleet 1.0.0 back: fatal: ref HEAD is not a symbolic ref`.
- red-undo-fleet-drops-branch-work: The printed undo for fleet's checkout runs `git reset --keep` on whatever branch is checked out, so commits on a topic branch disappear from it.
  Kind: the put-back leaves git on the wrong commit or branch.
  Test: tests/test_red_fsc_undo_fleet_drops_branch_work.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_undo_fleet_drops_branch_work.py -q -p no:cacheprovider`.
  Seen: `AssertionError: the commit is gone from its branch`, with `pinned   fleet on this Mac`.
- red-full-disk-breaks-lane-runner: [T2, T5] `fleet up`, which `--fix` uses, writes the lane runner straight over the old one, so a full disk or lost network mid-copy leaves the worker with a truncated runner and no working fleet.
  Kind: an update cut off midway destroys the working version.
  Test: tests/test_red_fsc_full_disk_breaks_lane_runner.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_full_disk_breaks_lane_runner.py -q -p no:cacheprovider`.
  Seen: `the worker has no working lane runner: 1000 bytes of it are there`.
- red-plugin-left-behind-after-restart: When both fleet's checkout and the fleet plugin are behind on the main Mac, `--fix` restarts after the checkout and silently skips the plugin it had listed in its plan.
  Kind: a planned item is dropped without a word.
  Test: tests/test_red_fsc_plugin_left_behind_after_restart.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_plugin_left_behind_after_restart.py -q -p no:cacheprovider`.
  Seen: `the fleet plugin here is still behind and the result does not say so`.
- red-pull-timeout-stops-every-mac: [T5] If the network drops while fleet's checkout is pulled, the timeout ends the whole fix: no worker is updated and no result is reported.
  Kind: one failed network read or call stops everything.
  Test: tests/test_red_fsc_pull_timeout_stops_every_mac.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_pull_timeout_stops_every_mac.py -q -p no:cacheprovider`.
  Seen: `w1 was never updated: the whole fix ended`.
- red-latest-answer-cut-off: [T2] If the connection drops partway through npm's answer, version gathering crashes and no Mac gets a row, instead of that one version reading "unknown".
  Kind: one failed network read or call stops everything.
  Test: tests/test_red_fsc_latest_answer_cut_off.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_latest_answer_cut_off.py -q -p no:cacheprovider`.
  Seen: `the doctor stopped: IncompleteRead(14 bytes read, 486 more expected)`.
- red-fix-downgrades-after-wait: [T2] If Claude Code updates itself while `--fix --wait-max` waits for a lane, the fix then installs the older version from its stale plan.
  Kind: Claude Code updating itself is not allowed for.
  Test: tests/test_red_fsc_fix_downgrades_after_wait.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_fix_downgrades_after_wait.py -q -p no:cacheprovider`.
  Seen: `--fix installed an older Claude Code`, then `assert '2.0.0' == '3.0.0'`.
- red-pin-undone-by-self-update: [T2] `--pin claude-code` installs the old version before turning automatic updates off, so an update in between undoes the pin while fleet reports it pinned.
  Kind: Claude Code updating itself is not allowed for.
  Test: tests/test_red_fsc_pin_undone_by_self_update.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_pin_undone_by_self_update.py -q -p no:cacheprovider`.
  Seen: `reported pinned to 1.0.0, but 2.0.0 is installed`.
- red-killed-pin-leaves-updates-off: A pin killed after it turned automatic updates off never records that, so pinning again and unpinning leaves the worker's updates off for good.
  Kind: a setting is changed before the change is recorded.
  Test: tests/test_red_fsc_killed_pin_leaves_updates_off.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_killed_pin_leaves_updates_off.py -q -p no:cacheprovider`.
  Seen: `nothing is pinned, but Claude Code's automatic updates stay off on w1 for good`.
- red-undo-moves-other-project: The undo printed for one project's serial-build carries no project, so it also downgrades and pins every other project on that Mac.
  Kind: the printed undo does not put back just that item.
  Test: tests/test_red_fsc_undo_moves_other_project.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_undo_moves_other_project.py -q -p no:cacheprovider`.
  Seen: `assert ['1.0.0', '1.0.0'] == ['1.0.0', '2.0.0']`.
- red-undo-directory-marketplace: `--fix` updates a plugin from a folder marketplace and prints an undo that always fails; the plan says an item that can't be put back is never changed.
  Kind: the printed undo does not put back just that item.
  Test: tests/test_red_fsc_undo_directory_marketplace.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_undo_directory_marketplace.py -q -p no:cacheprovider`.
  Seen: `failed   fleet plugin on w1: marketplace mac-fleet there has no git history to take 1.0.0 from`.
- red-pin-ignores-project-auto-update: [T4] On the main Mac, `--pin serial-build` is accepted although the project's committed settings have `autoUpdate: true` (as this repository's do), so the pin will not hold; the decision record says to refuse it and name the setting.
  Kind: a pin that does not hold is treated as holding.
  Test: tests/test_red_fsc_pin_ignores_project_auto_update.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_pin_ignores_project_auto_update.py -q -p no:cacheprovider`.
  Seen: `accepted, though proj's settings update it again`.
- red-new-project-moves-pinned-plugin: [T4] When serial-build is installed for the whole account and pinned, adding a project to `fleet.toml` makes `--fix` update that same install and break the pin.
  Kind: a pin that does not hold is treated as holding.
  Test: tests/test_red_fsc_new_project_moves_pinned_plugin.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_new_project_moves_pinned_plugin.py -q -p no:cacheprovider`.
  Seen: `--fix moved a pinned plugin`, then `assert '2.0.0' == '1.0.0'`.
- red-broken-pin-reads-as-held: If a pinned item has since moved to another version, the doctor shows the new version as "pinned" and never names the version that was pinned.
  Kind: a pin that does not hold is treated as holding.
  Test: tests/test_red_fsc_broken_pin_reads_as_held.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_broken_pin_reads_as_held.py -q -p no:cacheprovider`.
  Seen: `3.0.0 is shown as the pinned version; 1.0.0 was pinned`.
- red-accented-project-folder: A project whose folder name has an accent (`café`) has its path garbled, so its serial-build reads "behind" and can never be updated.
  Kind: a value read from a Mac is misread.
  Test: tests/test_red_fsc_accented_project_folder.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_accented_project_folder.py -q -p no:cacheprovider`.
  Seen: `claude plugin update: sh: line 5: cd: .../caf�: No such file or directory`.
- red-prerelease-reads-current: [T2] A release candidate reads as current beside the finished release, so it is never updated.
  Kind: a value read from a Mac is misread.
  Test: tests/test_red_fsc_prerelease_reads_current.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_prerelease_reads_current.py -q -p no:cacheprovider`.
  Seen: `1.1.0-rc.1 reads current beside the released 1.1.0`.
- red-news-said-twice-after-timeout: [T3] When two sessions start together after an update whose first session timed out, both can claim the changelog line and both say it.
  Kind: two processes both take over one stale claim.
  Test: tests/test_red_fsc_news_said_twice_after_timeout.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc_news_said_twice_after_timeout.py -q -p no:cacheprovider`.
  Seen: `AssertionError: both sessions say the line`.

## For intake, not findings
- `--fix --only ""` (for example an unset shell variable) means every Mac, not none. Read in the code, not run.
- If the Tailscale command is missing, `fleet up` exits the updating process, so that worker's later items read "the updating process ended early" though never tried. Read in the code, not run.
- `claude install`'s error text is passed into the report unfiltered. A secret would appear only if that tool printed it itself; I found no case where it does.
- A pinned fleet plugin also stops `fleet update` from pulling a checkout that is not pinned. Read in the code, not run.

## Attempts that found nothing
- [T1] A worker going offline between check and fix: scratch test with the connection cut as the worker lock is taken; skipped as offline, nothing changed, lock free.
- [T1] A lane starting as its worker is updated, from each placer, `fleet drain` included: ran `tests/test_fix.py`; exec, run, `--host`, test shards, detach and drain all refused.
- [T1, T5] Two fixes at once: two real processes started together; one exited 0, the other 1, and one install ran.
- [T1] `kill -9` of the fix while `fleet up` runs, with a stand-in `fleet up`: the worker stayed locked, a new lane was refused, a second fix skipped it, and it ended current.
- [T5] A lane started in the second the fix begins: 40 rounds of a reservation racing the worker lock; never both.
- [T5] The network cut during the lane runner copy that `--pin` makes: ran `tests/test_fix.py`; the old runner stayed. The copy `fleet up` makes is a finding above.
- [T2] A full disk during `claude install`: failed with "No space left on device", old version kept, later doctor reads "behind".
- [T2] One failing item beside good ones on a worker: a failed `fleet up` did not stop Claude Code, and failed Claude steps did not undo the lane runner.
- [T2] A version newer than the latest, or unreadable: 9.0.0 and "weird" were both left alone.
- [T2] A marketplace private or gone, and a deleted project still listed: ran `tests/test_versions.py`; both read "unknown" with a reason.
- [T3] A changelog with no entry, or a 100,000-character one: nothing said, and one line under 340 characters.
- [T3] Two sessions in one second after an update: ran `tests/test_hook_news.py`; said once when there is no lapsed claim.
- [T3] The first session timing out: a claim 60 seconds old and never shown, then the real hook twice; said by the next session only.
- [T4] A secret in a worker's settings or `~/.fleet/secrets.env`: planted in both, then ran `fleet doctor --json`, plus the fix's own test; it never appeared.
- [T4] A lane runner pin surviving `fleet up`: pinned twice; the file `fleet up` installs stayed the pinned one.
- [T4] A pin surviving `fleet update`: ran `tests/test_fix.py`; a pinned fleet plugin was left alone and reported.
- [T4] An ended driver holding an update back: a `claude/versions/... --print` process was seen while listed and gone once it ended.
- A driver missed because `ps` shortens long command lines without a terminal: measured on this Mac; it does not (longest line 4,873 characters with and without `-ww`).

## Files written
- tests/test_red_fsc_accented_project_folder.py
- tests/test_red_fsc_broken_pin_reads_as_held.py
- tests/test_red_fsc_fix_downgrades_after_wait.py
- tests/test_red_fsc_full_disk_breaks_lane_runner.py
- tests/test_red_fsc_interrupted_plugin_pin.py
- tests/test_red_fsc_killed_pin_leaves_updates_off.py
- tests/test_red_fsc_latest_answer_cut_off.py
- tests/test_red_fsc_new_project_moves_pinned_plugin.py
- tests/test_red_fsc_news_said_twice_after_timeout.py
- tests/test_red_fsc_pin_ignores_project_auto_update.py
- tests/test_red_fsc_pin_switches_project_branch.py
- tests/test_red_fsc_pin_undone_by_self_update.py
- tests/test_red_fsc_plugin_left_behind_after_restart.py
- tests/test_red_fsc_prerelease_reads_current.py
- tests/test_red_fsc_pull_timeout_stops_every_mac.py
- tests/test_red_fsc_undo_directory_marketplace.py
- tests/test_red_fsc_undo_fleet_drops_branch_work.py
- tests/test_red_fsc_undo_moves_other_project.py
