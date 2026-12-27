# Source: the red-breaker agent's output for fleet-stays-current, 2026-12-25

The red lane's raw output, unedited, from 1 agent(s) in one run. The "## Red" section of the plan for fleet-stays-current cites it.

---

## Findings
- red-folder-marketplace-edits-lost: When a plugin's marketplace is a folder on this Mac, `--fix` now runs the clone script in that folder, which is the user's own checkout. If a merge there has a conflict, the script leaves its put-back mark behind. The next `--fix` then runs `git checkout -f` and permanently discards the user's uncommitted work, although both runs report the plugin as "left alone".
  Kind: the put-back's repair runs in the user's own folder and discards work.
  Test: tests/test_red_fsc2_folder_marketplace_edits_lost.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc2_folder_marketplace_edits_lost.py -q -p no:cacheprovider`.
  Seen: `AssertionError: assert 'both\n' == 'both, and an...of new work\n'`, after `skipped  fleet plugin on this Mac: left alone`.
- red-undo-account-wide-moves-projects: The undo printed for an account-wide serial-build is `--pin serial-build=<old> --only <mac>`, with nothing to say it means the account's install. Running it also downgrades and pins a project's own serial-build on that Mac, which the fix never touched.
  Kind: the printed undo does not put back just that item.
  Test: tests/test_red_fsc2_undo_account_wide_moves_projects.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc2_undo_account_wide_moves_projects.py -q -p no:cacheprovider`.
  Seen: ``AssertionError: `fleet doctor --pin serial-build=1.0.0 --only w1` was printed for the account's install only; assert ['1.0.0', '1.0.0'] == ['1.0.0', '2.0.0']``.
- red-two-scopes-in-one-project: When one project holds serial-build twice (the committed `project` install and a person's own `local` one), both now share one key. `--fix` drops the second from the plan without a word, leaves it behind, and reports the first, which it did update, as failed.
  Kind: a planned item is dropped without a word.
  Test: tests/test_red_fsc2_two_scopes_in_one_project.py. Reproduce: `uv run --group dev pytest tests/test_red_fsc2_two_scopes_in_one_project.py -q -p no:cacheprovider`.
  Seen: `assert ['2.0.0', '1.0.0'] == ['2.0.0', '2.0.0']`, with `failed   serial-build in .../a on w1: it ran, but the check still reads behind (1.0.0)`.

## For intake, not findings
- After `--fix` updates fleet's own checkout and restarts, an item that only then reads behind is changed without being in the plan the user confirmed. In a scratch test the plan listed only fleet, and w1's lane runner was then updated too, which in real use means a `fleet up` there. The roadmap says the fix first prints what it will change on which Mac. This was already so before these fixes, so it is outside a regressions-only run, but it touches the floor on `fleet up` needing a go-ahead.
- `--pin claude-code=stable`, `=1.0` or `=v1.0.0`: if `claude install` accepts the word, the worker is moved to 1.0.0, the pin is reported failed, nothing is held and automatic updates go back on. The message names the version that is there. It needs a version typed in another form than Claude Code prints, and the stand-in `claude` was made to accept those words.
- The test suite could not run inside this session's command sandbox (`tests/conftest.py` binds a Unix socket), so I ran the tests outside it. They used stand-in Macs only.

## Attempts that found nothing
- The 18 earlier findings: ran every `tests/test_red_fsc_*.py` with the gate's `test_fix`, `test_versions`, `test_hook_news`, `test_put_back_git`, `test_pin_cut_off`, `test_pin_holds`, `test_undo_just_that` and `test_deploy_cut_off`; 246 passed.
- A worker that goes offline between the check and the fix: ran `tests/test_fix.py` and read the new per-worker error handling; the worker is reported and the next one still gets its turn.
- A lane that starts as its worker is being updated: ran `tests/test_fix.py`; every placer refused.
- Two fixes at once: 20 threads asked for the fix lock while it was held; none got it.
- An update killed halfway: ran `tests/test_put_back_git.py` and `tests/test_pin_cut_off.py`, which cut at every call; all repaired for a marketplace Claude Code cloned itself. The folder marketplace case is a finding above.
- A worker with a full disk: ran `tests/test_deploy_cut_off.py`; every file stayed whole, old or new.
- A version newer than the latest, or one that cannot be read: ran `tests/test_versions.py` and read the new comparison; ahead and unknown are both left alone.
- A marketplace that is private or gone: ran `tests/test_versions.py` and `tests/test_undo_just_that.py`; it reads unknown or is left alone.
- A project folder that was deleted but is still listed: ran `tests/test_versions.py`; it reads unknown.
- Claude Code updating itself during the fix or a pin: ran `tests/test_fix.py`, with the self-update landing before each of nine calls; never downgraded, and the pin held.
- A changelog with no entry, or a very long one: ran `tests/test_hook_news.py`; nothing said, or one short line.
- Two sessions starting in the same second after an update: six processes raced for one lapsed claim, 15 rounds; exactly one won each time.
- A secret in a worker's environment appearing in the report: ran the planted-secret tests in `tests/test_fix.py` and `tests/test_versions.py`; it never appeared.
- Pins sharing one marketplace's automatic updates: 12 random sequences of eight pins, failing pins and unpins over an account-wide install and two project installs. Updates were off exactly while something was held, and the record always said so.
- A marketplace clone whose branch has a slash in its name: put a version back; the clone returned to `feature/x`.

## Files written
- tests/test_red_fsc2_folder_marketplace_edits_lost.py
- tests/test_red_fsc2_undo_account_wide_moves_projects.py
- tests/test_red_fsc2_two_scopes_in_one_project.py
