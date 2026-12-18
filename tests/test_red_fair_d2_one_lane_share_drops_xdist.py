"""Red lane (delta 2): a one-lane share runs an xdist suite's parallel tests in one process.

The fix runs a run whose share is one lane (two runs on a two-lane fleet, or one run with one lane
free) as one shard of every test, as the serial shard: one CPU, `-n 0`. Under pytest-xdist with
--cpus 4 the lane it reserved holds four threads, but the parallel tests now run one at a time: the run
takes about four times as long as its one-lane share allows, while the acceptance says both runs finish
"in about their fair time". Before the fix the same run ran its parallel tests with four processes.
"""

import argparse
import json
import time

from fleet_lib import config, fairshare, lanes, testrun
from test_fair_placement import _set_views, _w
from test_fleet_test import RUNNER, suite  # noqa: F401  (fixtures)
from test_offload import worker  # noqa: F401  (fixture)


def test_a_one_lane_share_runs_the_parallel_tests_with_the_cpus_asked_for(suite, monkeypatch):
    views = [_w("w1", lanes_running=1)]  # one lane free in all, eight threads
    _set_views(monkeypatch, lambda n: views)
    config.PROBE.parent.mkdir(parents=True, exist_ok=True)
    config.PROBE.write_text(json.dumps({"ts": time.time() - 5, "hosts": views}))
    args = argparse.Namespace(pytest_args=[], runner=RUNNER, junitxml=None, timeout=None, wait_max="0",
                              interval=0.2, fresh=False, docker=False, secret=None, cpus=4, shards="2", by="id")
    run = testrun.Run(args, note=lambda *a, **kw: None)
    items = [[f"tests/test_x.py::test_{i}", f"pkg/tests/test_x.py::test_{i}", False] for i in range(8)]
    items.append(["tests/test_x.py::test_serial", "pkg/tests/test_x.py::test_serial", True])
    try:
        fairshare.write(run.id, "placing")
        run.plan(items, True, [])  # an xdist suite
        run.place()
    finally:
        for x in lanes.all_leases():
            if (x.get("test") or {}).get("run") == run.id:
                lanes._path(x["id"]).unlink(missing_ok=True)
        fairshare.remove(run.id)
    par = [s for s in run.shards if s.lane and any(not i.endswith("test_serial") for i in s.ids)]
    assert par, [(s.ids, s.lane) for s in run.shards]
    assert max(s.cpus for s in par) == 4, [(s.serial, s.cpus, len(s.ids)) for s in par]
