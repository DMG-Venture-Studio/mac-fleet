"""Red lane (detach-and-fast-tests): the warm-up test of the session-start script fails on a loaded worker.

`test_slow_status_warms_up_in_the_background_once` sets the script's cut-off to 1.0 s and then waits for
the fake `fleet` to have been called twice: once by the script itself, once by the background warm-up.
The script's own call is only recorded if the fake `fleet` gets as far as its first line before the
cut-off kills it. On a worker running sixteen shards, starting a bash script can take longer than that:
the script's call is never recorded, the count stays at one, and the test fails after its 30 s wait.
Seen in a whole-suite `./fleet test -q --timeout 10m --wait-max 5m -- tests` with a second whole-suite
run beside it (fair placement sharing the workers), on i9a:

    FAILED tests/test_status.py::test_slow_status_warms_up_in_the_background_once (tests/test_status.py:382)
      assert False
       +  where False = _wait_for(<function ...<lambda>>)

That is the regression this gate removes: a wall-clock assumption in a test that holds on an idle Mac and
fails the whole-suite proof under load. Here the load is stood in for by a fake `fleet` that takes 1.5 s
to start (a measured-under-load start, not a slow `fleet status`): the script, the warm-up and what the
test means to check are unchanged, so the test must still pass.
"""

import test_status
from test_status import home  # noqa: F401  (fixture)


def test_the_warm_up_test_holds_when_the_fake_fleet_is_slow_to_start(home, tmp_path, monkeypatch):  # noqa: F811
    real = test_status._fake_fleet
    monkeypatch.setattr(test_status, "_fake_fleet", lambda path, body: real(path, "sleep 1.5; " + body))
    test_status.test_slow_status_warms_up_in_the_background_once(home, tmp_path)
