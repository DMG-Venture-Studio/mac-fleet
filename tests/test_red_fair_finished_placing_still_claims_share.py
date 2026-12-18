"""Red lane: a run that has finished placing keeps claiming its planned share, and the fleet sits idle.

Run A planned 4 shards and is now following the one shard it still has running (its other shards have
ended); its record stays `placing` with `shards: 4` until A exits, and A never places again. Run B
starts on a fleet of 4 lanes with 3 free and nobody else waiting. B's share is worked out as half the
pool (A "wants" 4), so B takes 2 of the 3 free lanes and leaves the third idle for as long as A's last
shard runs, while B's suite is packed into fewer shards than the free lanes allow.

Run A is the record and lease a real run in that state has: a live process (this test's parent), its
record as `fleet test` writes it, one running lane naming the run.
"""

import json
import os
import time

from fleet_lib import config, fairshare, lanes
from test_fair_placement import _set_views, _w
from test_fleet_test import _test, suite, worker  # noqa: F401  (fixtures)


def test_a_run_done_placing_does_not_hold_back_free_lanes_from_a_new_run(suite, monkeypatch, capsys):
    now = time.time()
    lease_id = f"{lanes.new_id()}-red1"
    lanes.save({"id": lease_id, "title": "fleet test: other shard 1/4", "host": "w1", "state": "running",
                "created": "", "created_ts": now - 60, "lease_until": now + 900, "repo_path": None,
                "repo_name": "other", "base_sha": None, "branch": f"lane/{lease_id}", "command": "true",
                "brief": False, "agent": None, "needs": {"cpus": 1}, "placement": "", "touches": [],
                "proposal_id": None, "test": {"run": "red-run-a"}})
    views = [_w("w1", lanes_running=1), _w("w2")]  # 4 lanes; A's last shard holds one of them
    config.PROBE.parent.mkdir(parents=True, exist_ok=True)
    config.PROBE.write_text(json.dumps({"ts": now - 30, "hosts": views}))
    _set_views(monkeypatch, lambda n: views)
    path = config.TEST_RUNS / "active" / "red-run-a.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"run": "red-run-a", "pid": os.getppid(), "state": "placing", "ts": now - 120,
                                "shards": 4, "threads": 4, "lanes": 4}))
    try:
        rc, out, err = _test(capsys, "-q", "--json", "--collect-local", "--wait-max", "0", "--shards", "4",
                             "--cpus", "1", "--", "-m", "not serial", "tests")
    finally:
        path.unlink(missing_ok=True)
        lanes._path(lease_id).unlink(missing_ok=True)
    r = json.loads(out)
    assert (r.get("share_shards") or 0) >= 3, (r.get("share_shards"), err)
