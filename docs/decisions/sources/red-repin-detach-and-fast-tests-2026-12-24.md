# Re-pin judgement: detach-and-fast-tests, 2026-12-24

The red-breaker agent's answer, verbatim, on whether the changed test of red-proof-interrupt-leaks-job still asserts the same behaviour. The test's hand-written wait loop was replaced by `reap.hold()`, because `test_every_job_a_test_holds_on_a_file_uses_the_self_ending_hold` refuses such loops in test files. Cost: 1 min, 43k tokens.

---

**red-proof-interrupt-leaks-job: yes, the new test still asserts the same behaviour.**

I found no realistic case where the new test passes and the old one fails on the same product code.

## What I ran
I ran the old and new tests against `tests/proof_detach.sh` from before the fix (`ece326d^`) and from the fix (`ece326d`), three times each. The script version was swapped in memory, so no project files changed.

| Proof script | Old test | New test |
|---|---|---|
| Before the fix | failed 3 of 3 | failed 3 of 3 |
| With the fix | passed 3 of 3 | passed 3 of 3 |

- **Same failure:** before the fix, both tests fail on `assert "stop job-1" in calls`. The recorded calls are `probe`, `status --json` and `exec --detach ...`, with no stop.
- **Right original:** the old file's hash matches the one pinned in the red record (`423ef9b4...`).
- **Reason for the change:** the guard test passes with the new file. The old file contains the literal loop text the guard refuses; I read that rather than ran it.
- **How I ran it:** I used `.venv/bin/python` directly, not the recorded `uv run` command. My first attempt was inside the sandbox and failed because of it, so I discarded it and re-ran outside.

## What I only read
I read the red record, the diff, `reap.hold`, the guard and `tests/conftest.py`. The points below on the hold's end conditions come from reading; I did not force those cases.

The diff changes only the `reap` import and the stand-in `fleet`'s wait loop. The signal, the 0.3 s pause, creating `go`, the 60 s wait and the final assertion are identical.

## Differences
1. **Time limit:** the old hold gave up after 300 sleeps of 0.1 s, so at least 30 s. The new one gives up after 300 s by the clock.
   - Normally neither limit is reached, because the test creates `go` about 0.3 s after the signal.
   - They could differ only if the test process stalled for 30 s or more between the job starting and `go` appearing. The old hold could then end before the signal landed, so it tested a different moment. The new hold keeps the start open for longer, which is closer to the stated scenario.
2. **New end condition:** the hold also ends if the folder containing `go` disappears. That folder is the test's own `tmp_path`, which also holds the stand-in and its `calls` file. The proof script deletes only its own `mktemp` subfolder. If `tmp_path` did vanish, reading `calls` would fail in both versions.
3. **Clock dependence:** a forward clock jump of about 300 s during the hold could end it early; the old loop counted sleeps instead. The hold normally lasts under a second, so this is negligible.
4. **Path to `go`:** it is now a quoted absolute path written in by Python, not `$here/go`. Both name the same file.
5. **Polling:** the step is still 0.1 s, plus a `date` call and a folder check each time round. That does not affect the result.
6. **New dependency:** the test now relies on `tests/reap.py`, so a later change to `hold` could affect it. If `hold` returned at once, the job start could finish before the signal, and the test could pass without exercising the bug. The current `hold` does not do that, as the 3 of 3 failures before the fix show.

I wrote no project files. `git status` shows only the change to `tests/test_red_dlog_proof_interrupted.py` that was already there.
