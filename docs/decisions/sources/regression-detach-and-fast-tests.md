# Source: detach-and-fast-tests stopped passing its proof

Recorded 2026-12-17 by the handoff. The done entry as it stood, then the failing output, verbatim.

---

## The done entry


Date: 2026-12-17

Stage: turbo

Summary: `fleet exec --detach`, which returns a handle at once, and `fleet wait --any`, which returns as soon as the first of several handles finishes; and a `fleet test` whose fixed start-up cost is cut by caching the collected test list.

Proof:

    uv run --group dev pytest -q tests/test_detach.py tests/test_fleet_test.py
    shellcheck bootstrap.sh fleet worker/lane tests/proof_detach.sh tests/proof_collect_cache.sh
    sh tests/proof_detach.sh
    sh tests/proof_collect_cache.sh
    ./fleet test -q --timeout 10m -- tests

Tried to break: 30 attempts by the red lane over 3 run(s), raw output filed as red-detach-and-fast-tests-2026-12-16, red-detach-and-fast-tests-2026-12-17, red-detach-and-fast-tests-2026-12-17-2; red lane cost: run 1: 8m29s, 149k tokens; run 2: 1h11m, 95k tokens; run 3: 7m00s, 146k tokens; findings guarded by their own tests, which the suite runs, so their reproduce commands are not listed: red-cache-doctest-file (a `test*.txt` doctest file added after one `fleet test` run is never run by the next. pytest collects these files by default, but the next run reuses the cached test list, so a failing doctest is missed and the suite reports green); red-cache-pytest-config-names (editing `pytest.toml`, `.pytest.toml` or `.pytest.ini` (here, adding to `python_files`) does not refresh the cache. pytest 9.2 reads all three, but they are not in `CONFIG_NAMES` in `fleet_lib/testrun.py`, so the newly selected tests silently don't run); red-detach-any-order (when two detached jobs end within the same second before the agent calls `fleet wait --any`, the later finisher comes back first. Finish times are kept to the whole second, so ties fall back to the order the handles were typed. That makes the acceptance sentence ("in the order it finishes") false); red-detach-long-output (`fleet wait` on a job that ran on a worker returns only the last 100000 lines of its output, with nothing to say so. It reads the local log copy, which is pulled with `lane log <id> 100000`, so a long build or test log loses its start); red-delta-any-order-poll-race (when a job ends while `fleet wait --any` is still polling another handle over SSH, and that second job ends just after it, `--any` returns the later job. The earlier finisher was polled while still running and is never polled again in that pass, so "hands each back in the order it finishes" is false whenever SSH round trips are slow); red-delta-cache-attached-config-option (a config file named with the value attached to the short option (`-cci.ini`, which pytest accepts) is not in the cache key. After `python_files` is edited in that file, the next `fleet test` reuses the old test list, and the newly selected failing test never runs. `_named_files` skips every token that starts with `-`. The same test with `-c ci.ini` passes, so the separate form works); red-delta2-cache-args-file (pytest 8.2 and later reads extra arguments from a file named with `@` (`@sel.txt`), but the cache key does not include that file. After the file is edited (here, a `--deselect` is removed), the next `fleet test` reuses the old test list. The failing test that is now selected never runs, and the run reports green with exit 0. The same test with `--recollect` passes, which confirms the stale cache is the cause); red-delta2-cache-p-plugin (a plugin module that the arguments name with `-p selplugin` and that decides which tests exist (through `pytest_collection_modifyitems`) is not in the cache key. After it is edited to stop deselecting a failing test, the next `fleet test` reuses the old list and that test never runs, again with exit 0. The `--recollect` control passes); demoted by the owner: red-delta2-any-order-exit-tail: "Yes to both".

Plan: the plan as shipped is filed as the decision source `plan-detach-and-fast-tests-2026-12-17`.

Accepted: "Standing order of 2026-12-17 (Yes, build until exec-anywhere): the order brief the owner confirmed and the plan both say Demo by: agent, so the gate is accepted on its proofs: the red lane's record is clear and every command in the plan's Proof block passed at 1cb325acdb81c404460cd6a2d5a0d99b96b49f64. No demo was run, and the owner did not run it."
Accepted by: Fili, through a standing order

Taken: collect-cache-outside-key: "accept it for this gate, because keying on every file's content throws the cache away on every edit; --recollect forces a fresh collection and CI's full run never uses the cache. Revisit in affected-tests, which records each test's inputs." Taken on its recommendation under the standing order of 2026-12-16; not answered by the owner, who may overrule it through /serial-build:intake.
Taken: detached-unwaited-cleanup: "leave it to fleet gc and fleet collect --clean as for any lane, rather than adding a reaper the stage does not need." Taken on its recommendation under the standing order of 2026-12-16; not answered by the owner, who may overrule it through /serial-build:intake.

<!-- ship-gate 1362508736-5011 -->

## The failing output

    ./fleet test -q --timeout 10m -- tests: 1 failed, 921 passed. FAILED tests/test_red_detach_any_order.py::test_wait_any_returns_the_earliest_finisher_after_both_ended (tests/test_red_detach_any_order.py:30): AssertionError: could not make both jobs end inside one second (a timing-dependent test, on the workers, at 38b0599)
