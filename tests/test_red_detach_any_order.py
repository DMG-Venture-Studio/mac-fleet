"""Red lane: `fleet wait --any` must hand back the job that finished first.

The agent's pattern is to start jobs, keep working, then call `fleet wait --any`. When it comes back
after several jobs have ended, the earliest finisher must still come back first. The order is decided
on finish times written to the whole second, so two jobs that end within the same second come back in
the order the handles were typed, the later finisher first.
"""

import json
import time

from fleet_lib import config
from test_detach import _detach, _wait, nowhere  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)


def _ended_mtime(h):
    return (config.STATE / "detached" / h / "rc").stat().st_mtime


def _wait_done(h, limit=20):
    end = time.time() + limit
    while time.time() < end:
        if (config.STATE / "detached" / h / "rc").exists():
            return
        time.sleep(0.05)
    raise AssertionError(f"{h} never ended")


def test_wait_any_returns_the_earliest_finisher_after_both_ended(nowhere, capsys):  # noqa: F811
    for attempt in range(8):
        slow, fast = f"slow{attempt}", f"fast{attempt}"
        # Start just after a second turns, so both end inside the same second.
        time.sleep(1.02 - time.time() % 1)
        assert _detach("--id", fast, "--", "echo fast", capsys=capsys)[0] == 0
        assert _detach("--id", slow, "--", "sleep 0.3; echo slow", capsys=capsys)[0] == 0
        _wait_done(fast)
        _wait_done(slow)
        same_second = (json.loads((config.STATE / "detached" / fast / "rc").read_text())["ended"]
                       == json.loads((config.STATE / "detached" / slow / "rc").read_text())["ended"])
        if same_second and _ended_mtime(fast) < _ended_mtime(slow):
            break
    else:
        raise AssertionError("could not make both jobs end inside one second")
    rc, out, err = _wait("--any", slow, fast, capsys=capsys)
    assert out == "fast\n", err
    _wait(slow, capsys=capsys)
