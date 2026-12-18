"""Red lane (delta): a run with serial tests is given at least two lanes, even when its fair share is one.

The serial-shard fix gives a run with `serial`-marked tests a share of at least two lanes (one parallel
shard, one for the serial shard). Two runs start together on a fleet with two free lanes: the fair
share is one lane each. Run A (with a serial test) places first while run B's record is there, gets
"at least two", and takes both lanes: a parallel shard and its serial shard on a lane of its own.
Run B then finds nothing free: with --wait-max 0 it exits 120, with the default limit it waits until
A's shards end. The acceptance says both runs get worker shards before either's first shard ends,
neither over its share. The serial shard can share a lane with A's parallel shard (the squeeze path
the code already has), which would leave B its one lane.

Run A is a real `fleet test` in another process; only its timing is pinned, as in the earlier red test.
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
place = testrun.Run.place

def place_when_both_are_recorded(self):
    while len(list(active.glob("*.json"))) < 2:
        time.sleep(0.01)
    return place(self)

def hold_the_lanes(self):
    open({placed!r}, "w").close()
    while not os.path.exists(release):
        time.sleep(0.05)
    raise KeyboardInterrupt

testrun.Run.place = place_when_both_are_recorded
testrun.Run.start = hold_the_lanes
sys.exit(cli.main(["test", "--interval", "0.2", "--runner", {runner!r}, "-q", "--json", "--collect-local",
                   "--shards", "2", "--cpus", "1", "--", "tests"]))
"""


def test_two_runs_on_two_free_lanes_both_get_a_shard_when_one_has_serial_tests(suite, monkeypatch, tmp_path, capsys):
    views = [_w("w1")]  # one worker, 2 lanes free, 8 threads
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
        real_plan = __import__("fleet_lib.testrun", fromlist=["Run"]).Run.plan

        def plan_after_a_placed(self, *args, **kw):
            end = time.time() + 60
            while not placed.exists() and time.time() < end and a.poll() is None:
                time.sleep(0.05)
            return real_plan(self, *args, **kw)

        monkeypatch.setattr("fleet_lib.testrun.Run.plan", plan_after_a_placed)
        rc, out, err = _test(capsys, "-q", "--json", "--collect-local", "--wait-max", "0", "--shards", "2",
                             "--cpus", "1", "--", "-m", "not serial", "tests")
        assert placed.exists(), "run A never placed"
    finally:
        release.touch()
        a.communicate(timeout=120)
    assert rc != wait.NOTHING_FITS, err
