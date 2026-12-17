"""Red lane: a run's serial shard takes a lane outside its fair share, so the other run gets none.

Two `fleet test` runs start together from two checkouts of a suite that has a test marked `serial`
(the default serial marker). The fleet has 4 lanes; each run wants 2 parallel shards. Run A places
first, while run B's record already exists (B is still collecting), so A's share is 2 lanes. A then
places its serial shard on a third free lane, outside that share. B's share is still worked out as 2
of the 4 (A's three lanes count as shareable), only 1 lane is free, so B places nothing: with
--wait-max 0 it exits 120, and with the default limit it waits until A's shards end. The gate's
acceptance says both runs get worker shards before either's first shard ends.

Run A is a real `fleet test` in another process; only its timing is pinned: it places once B's record
exists, and it holds its lanes (its start step blocks) until B has finished placing.
"""

import json
import subprocess
import sys
import time

from fleet_lib import config, wait
from test_fair_placement import _set_views, _w
from test_fleet_test import RUNNER, _test, suite, worker  # noqa: F401  (fixtures)
from test_offload import ROOT

RUN_A = """
import os, sys, time
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
from fleet_lib import cli, config, testrun
active = config.TEST_RUNS / "active"
release = {release!r}
place, start = testrun.Run.place, testrun.Run.start

def place_when_both_are_recorded(self):
    while len(list(active.glob("*.json"))) < 2:  # B has started too: the two runs start together
        time.sleep(0.01)
    return place(self)

def hold_the_lanes(self):
    open({placed!r}, "w").close()
    while not os.path.exists(release):
        time.sleep(0.05)
    raise KeyboardInterrupt  # releases A's reservations and record

testrun.Run.place = place_when_both_are_recorded
testrun.Run.start = hold_the_lanes
sys.exit(cli.main(["test", "--interval", "0.2", "--runner", {runner!r}, "-q", "--json", "--collect-local",
                   "--shards", "2", "--cpus", "1", "--", "tests"]))
"""


def test_two_runs_with_serial_tests_started_together_both_get_shards(suite, monkeypatch, tmp_path, capsys):
    views = [_w("w1"), _w("w2")]  # 2 lanes each, 4 in all; 8 threads each
    _set_views(monkeypatch, lambda n: views)
    config.PROBE.parent.mkdir(parents=True, exist_ok=True)
    config.PROBE.write_text(json.dumps({"ts": time.time() - 5, "hosts": views}))
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(suite), str(clone)], check=True)
    placed, release = tmp_path / "a-placed", tmp_path / "a-release"
    code = RUN_A.format(root=str(ROOT), tests=str(ROOT / "tests"), runner=RUNNER, placed=str(placed),
                        release=str(release))
    a = subprocess.Popen([sys.executable, "-c", code], cwd=clone / "pkg", stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    try:
        # B starts while A is still collecting; A places as soon as B's record is there.
        real_plan = __import__("fleet_lib.testrun", fromlist=["Run"]).Run.plan

        def plan_after_a_placed(self, *args, **kw):
            end = time.time() + 60
            while not placed.exists() and time.time() < end and a.poll() is None:
                time.sleep(0.05)
            return real_plan(self, *args, **kw)

        monkeypatch.setattr("fleet_lib.testrun.Run.plan", plan_after_a_placed)
        rc, out, err = _test(capsys, "-q", "--json", "--collect-local", "--wait-max", "0", "--shards", "2",
                             "--cpus", "1", "--", "tests")
        assert placed.exists(), "run A never placed"
    finally:
        release.touch()
        a.communicate(timeout=120)
    assert rc != wait.NOTHING_FITS, err
