"""`--wait-max` is one limit for the whole call: what the wait for a lane took is gone from the wait for this Mac."""

import time

import pytest

from fleet_lib import cli, loadguard, wait, waitroom
from test_exec_queue import FULL, GONE
from test_exec_robust import provisioned  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)

LIMIT = 5.0


@pytest.mark.parametrize("lane_wait", [0.0, 1.5])
@pytest.mark.parametrize("entry", ["exec", "run"])
def test_the_wait_for_this_mac_gets_only_what_is_left(provisioned, tmp_path, monkeypatch, entry, lane_wait):  # noqa: F811
    monkeypatch.chdir(provisioned)
    monkeypatch.setattr(waitroom, "GONE_S", 0)  # the worker is gone for good once it stops being full
    full_until, given = time.monotonic() + lane_wait, []
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: FULL if time.monotonic() < full_until else GONE)

    def admit(cpus, wait_max_s, *a):
        given.append(wait_max_s)
        raise loadguard.MainMacBusy("load")

    monkeypatch.setattr(loadguard, "admit", admit)
    toml = tmp_path / "job.toml"
    toml.write_text(f'repo = "{provisioned}"\ncommand = "true"\n')
    limits = ["--interval", "0.1", "--wait-max", f"{LIMIT:g}s"]
    rc = cli.main(["exec", *limits, "--", "true"] if entry == "exec" else ["run", "--wait", *limits, str(toml)])
    assert rc == wait.NOTHING_FITS and len(given) == 1
    assert 0 < given[0] <= LIMIT - lane_wait + 0.3 and (lane_wait or given[0] == LIMIT)
