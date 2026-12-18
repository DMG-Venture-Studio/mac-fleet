"""Red lane (delta 2): a one-lane share records every test as serial-marked.

The fix runs a run whose share is one lane as one shard of every test, marked serial. The run's
last-run record (what `fleet test --rerun-failed` reads to know which tests are serial-marked) then
lists every test as serial, not only the ones the suite marks: a rerun of the failures treats tests
that are not serial as serial (one process, one lane, never split).
"""

import json
import time

from fleet_lib import config, lanes, testrun
from test_fair_placement import _set_views, _w
from test_fleet_test import _test, suite  # noqa: F401  (fixtures)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_a_one_lane_share_records_only_the_serial_marked_tests_as_serial(suite, monkeypatch, capsys):
    views = [_w("w1", lanes_running=1)]  # one lane free in all: a share of one lane
    _set_views(monkeypatch, lambda n: views)
    config.PROBE.parent.mkdir(parents=True, exist_ok=True)
    config.PROBE.write_text(json.dumps({"ts": time.time() - 5, "hosts": views}))
    rc, out, err = _test(capsys, "--json", "--collect-local", "--wait-max", "0", "--shards", "2", "--",
                         "-m", "not slow", "tests")
    r = json.loads(out)
    assert r["counts"].get("failed") == 1, r["counts"]  # test_broken, a test with no serial mark
    last = testrun.load_last(lanes.repo_info(str(suite))[1])
    assert "pkg/tests/test_math.py::test_broken" in last["failed"]
    assert last["serial"] == ["pkg/tests/test_io.py::test_alone"], last["serial"]
