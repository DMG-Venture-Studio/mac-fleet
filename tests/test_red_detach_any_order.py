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
from test_red_delta2_any_order_exit_tail import _ended


def _rc(h):
    return config.STATE / "detached" / h / "rc"


def test_wait_any_returns_the_earliest_finisher_after_both_ended(nowhere, capsys):  # noqa: F811
    tag = time.time_ns()
    fast, slow = f"fast{tag}", f"slow{tag}"
    gos = {}
    for h in (fast, slow):
        gos[h] = nowhere.parent / f"go-{h}"
        rc, out, err = _detach("--id", h, "--", f"while [ ! -e {gos[h]} ]; do sleep 0.01; done; echo {h[:4]}",
                               capsys=capsys)
        assert (rc, out) == (0, f"{h}\n"), err
    gos[fast].touch()
    first = _ended(fast)
    gos[slow].touch()
    second = _ended(slow)
    assert first < second

    # The whole-second `ended` is all a job ended in the same second can be told apart by otherwise.
    for h in (fast, slow):
        rec = json.loads(_rc(h).read_text())
        rec["ended"] = "2026-01-01T00:00:00Z"
        _rc(h).write_text(json.dumps(rec))
    rc, out, err = _wait("--any", slow, fast, capsys=capsys)
    assert out == "fast\n", err
    _wait(slow, capsys=capsys)
