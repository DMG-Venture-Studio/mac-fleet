"""Every lane is counted once, by the probe or beside it, whenever it began and whoever counts."""

import json
import os
import time

import pytest

from fleet_lib import board, config, lanes, probe, status, testrun
from test_offload import view, worker  # noqa: F401  (fixture)

# The worker was asked 10 s ago and answered after 2 s; the slowest worker answered 3 s ago.
ASKED, RTT, ENDED = -10, 2.0, -3  # seconds from now, as every time below
CASES = {
    "reserved before, its hand-off still going on": (-60, "reserved", False, 1),
    "running before": (-60, "running", True, 0),
    "began while the worker was asked, missed": (-9, "running", False, 1),
    "began while the worker was asked, listed": (-9, "running", True, 0),
    "began after the worker answered": (-6, "running", False, 1),
    "began after the worker answered, under an earlier lane's id": (-6, "running", True, 1),
    "began after the whole probe": (-1, "running", False, 1),
}


@pytest.fixture
def probed(worker, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # on a worker, `fleet status` would only say it is one
    monkeypatch.setenv("FLEET_HOSTNAME_OVERRIDE", "driver-mac")
    now = time.time()

    def build(began, state, listed, ok=True):
        lanes.save({"id": "pm1", "host": "w1", "state": state, "created_ts": now + began, "pid": os.getpid(), "title": "t",
                    "command": "true", "repo_name": "r", "repo_path": None, "needs": {}, "lease_until": now + 900})
        v = view("w1", lanes_capacity=4, lanes_running=int(listed), cpus=8, driver_ts=now + ASKED, rtt_s=RTT,
                 lane_ids=["pm1"] if listed else [], lane_ids_ok=ok)
        config.PROBE.parent.mkdir(parents=True, exist_ok=True)
        config.PROBE.write_text(json.dumps({"ts": int(now + ENDED), "hosts": [v], "driver": None}))
        return v, now + ENDED

    yield build
    config.PROBE.unlink(missing_ok=True)


@pytest.mark.parametrize("case", CASES)
def test_a_lane_is_counted_once_by_every_reader(probed, monkeypatch, case):
    began, state, listed, missed = CASES[case]
    v, ts = probed(began, state, listed)
    want = missed + int(listed)  # what the probe counted (an earlier lane under this id included) and what it missed
    assert lanes.pending_by_host(ts, [v]) == ({"w1": 1} if missed else {})
    assert status.summary()["workers"][0]["lanes_running"] == want
    monkeypatch.setattr(probe, "cached", lambda *a: [v])
    monkeypatch.setattr(board.local, "probe_driver", lambda cfg: {"sessions_by_repo": {}})
    assert board.snapshot(config.load(), with_insights=False, reconcile=False)["workers"][0]["lanes_running"] == want


@pytest.mark.parametrize("began,missed", [(-60, 0), (-9, 1), (-1, 1)])
def test_with_no_listing_a_lane_counts_from_when_its_worker_was_asked(probed, began, missed):
    v, ts = probed(began, "running", False, ok=False)
    assert lanes.pending_by_host(ts, [v]) == ({"w1": 1} if missed else {})


@pytest.mark.parametrize("placed,listed,freed", [(-60, True, -1), (-6, False, 0), (-9, False, 0), (-9, True, -1)])
def test_a_test_run_takes_back_only_an_ended_lane_the_probe_had_counted(probed, placed, listed, freed):
    v, ts = probed(placed, "done", listed)
    now = time.time()
    shard = testrun.Shard.__new__(testrun.Shard)
    shard.lane, shard.host, shard.placed_ts, shard.ended_ts = "pm1", "w1", now + placed, now
    run = testrun.Run.__new__(testrun.Run)
    run.shards = [shard]
    assert run._pending([v], ts).get("w1", 0) == freed
