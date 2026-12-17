"""Red lane (delta 2): `fleet wait --any` must hand back the job that finished first when a job that
ran here has recorded its end but its background process has not exited yet.

A job that runs here (no worker) ends in two steps: its wrapper writes the exit code and end time
(`rc`), then the wrapper process exits, which frees the lock `fleet wait` reads as "still
running". Between the two, measured at 8-15 ms on an idle Mac and longer under load, a poll sees
the job as running although its end is already recorded. The fix polls the still-running handles
again until a round finds no new end, but a job in that state still answers "running" to every
poll, so a job that ended after it and is seen as ended is handed back first.

Here `ea` ends first and `eb` after it, both for real; then `ea` is put in the state its wrapper is
in between writing `rc` and exiting (the lock still held, for half a second) and `fleet wait --any`
is asked for the first of them.
"""

import fcntl
import json
import threading
import time

import pytest

from fleet_lib import detach
from test_detach import _detach, _wait, nowhere  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)


def _ended(h, limit=30.0):
    d = detach._dir(h)
    end = time.time() + limit
    while time.time() < end:
        if (d / "rc").exists() and detach._local_state(h) is not None:
            return json.loads((d / "rc").read_text())["ended_at"]
        time.sleep(0.02)
    raise AssertionError(f"{h} never ended")


@pytest.mark.xfail(strict=False, reason="accepted risk: fleet wait --any returns a finished job, not strictly the earliest within milliseconds (Fili, 2026-12-17, red-delta2-any-order-exit-tail demoted)")
def test_wait_any_returns_the_earlier_job_while_its_wrapper_is_still_exiting(nowhere, capsys):  # noqa: F811
    gos = {}
    for h in ("ea", "eb"):
        gos[h] = nowhere.parent / f"go-{h}"
        rc, out, err = _detach("--id", h, "--", f"while [ ! -e {gos[h]} ]; do sleep 0.01; done; echo {h}",
                               capsys=capsys)
        assert (rc, out) == (0, f"{h}\n"), err
        assert detach.record(h)["kind"] == "local", err
    gos["ea"].touch()
    a = _ended("ea")
    gos["eb"].touch()
    b = _ended("eb")
    assert a < b

    # ea as its wrapper leaves it for a moment: end recorded, lock not yet let go.
    lock = open(detach._dir("ea") / "lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX)
    timer = threading.Timer(0.5, lock.close)
    timer.start()
    try:
        rc, out, err = _wait("--any", "--timeout", "30", "ea", "eb", capsys=capsys)
    finally:
        timer.join()
    assert out == "ea\n", (out, err)
    _wait("--timeout", "30", "ea", "eb", capsys=capsys)
