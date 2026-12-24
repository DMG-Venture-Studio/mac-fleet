"""Red: `fleet exec --wait-max` starts again when a run goes from waiting for a lane to waiting for this Mac.

--wait-max: "when this Mac is busy or every worker is full, wait up to this long, then exit 120". An attached
`fleet exec` waits for a lane, and when the workers then go away it waits the whole limit again for this Mac's
load, so `--wait-max 30m` can hold a session for an hour. `fleet test` and the detached job both carry over what
was already waited.
"""

import time

from fleet_lib import cli, wait
from test_exec_queue import FULL, GONE
from test_exec_robust import provisioned  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)

LIMIT = 10.0


def test_the_limit_bounds_both_waits_together(provisioned, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(provisioned)
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")  # over the limit of 12 all along
    t0 = time.monotonic()
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: FULL if time.monotonic() - t0 < LIMIT * 0.9 else GONE)
    rc = cli.main(["exec", "--interval", "0.1", "--wait-max", f"{LIMIT:g}s", "--", "true"])
    took = time.monotonic() - t0
    assert rc == wait.NOTHING_FITS, capsys.readouterr().err
    assert took < LIMIT * 1.5, f"--wait-max {LIMIT:g}s waited {took:.1f}s"
