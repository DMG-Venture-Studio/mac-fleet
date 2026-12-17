# red-fixer-leftovers-detach-and-fast-tests

What this is: the two items, verbatim, that the red-fixer agent reported on 2026-12-17 beside its fix of the collection-cache findings of the gate detach-and-fast-tests (fix commit 41bd97d). Neither is a red finding. Written by the red-fixer agent; filed by the session that ran the red lane. Acted on by the open question `collect-cache-plugin-outside-arguments` and by the roadmap's tooling fix `red-detach-any-order-setup-flaky`.

## From "Not fixed"

- red-detach-any-order: left alone as briefed. It failed 7 of 21 runs here, about one in three. Every failure I captured was the test's own setup assertion, `could not make both jobs end inside one second`, at `tests/test_red_detach_any_order.py:30`. The test could not build its scenario under load; it never reached the ordering check, so I did not see the product return the wrong job.

Also from the report, on the load at the time: "The timeout test then failed once more locally (collection overran its 3 s budget) and passed 3 of 3 after; the Mac was at load average 48."

## Closing note of the report

One neighbour outside the owner's wording, for intake rather than this fix: a plugin named through `addopts = -p x` in a config file, or through the `PYTEST_ADDOPTS` or `PYTEST_PLUGINS` environment variables, is not in the pytest arguments, so the cache is still used. The config file itself is keyed by content, but an edit to the plugin module it names is not seen.

## Observed by the filing session

`red-status.sh` read red-detach-any-order OPEN at the start of the session (an AssertionError at line 44 of the test, which is the setup assertion `could not make both jobs end inside one second`; the check of the order is line 46, and the red-fixer's `:30` is the line the test starts on) and RESOLVED after the cache fix, which did not touch the code behind `fleet wait`.

Six more runs by the filing session after the fix, at load average 25 to 40: 5 passed, 1 failed, again at the setup assertion on line 44.
