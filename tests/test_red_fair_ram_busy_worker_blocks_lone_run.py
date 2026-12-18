"""Red lane: a worker rejected for busy RAM is counted in the fair-share pool as if its lanes were free.

A lone `fleet test` run (no other run anywhere) on a fleet where one worker has two free lanes and a
second worker has free lanes but too little free memory for the suite's `ram_gb` should run on the
free worker's lanes at once, packing into what fits ("with fewer free than planned, it packs into what
it got"). Its share is computed from a pool that counts the memory-tight worker's lanes, so it refuses
to start until it can place that whole share, waits out --wait-max and exits 120 with nothing run,
although two lanes stood free the whole time. Without the second worker it would have run at once.
"""

from fleet_lib import lanes, wait
from test_fair_placement import _set_views, _w
from test_fleet_test import _cfg_with, _test, suite, worker  # noqa: F401  (fixtures)


def test_a_lone_run_uses_the_free_lanes_beside_a_memory_tight_worker(suite, monkeypatch, tmp_path, capsys):
    name = lanes.repo_info(str(suite))[1]
    _cfg_with(tmp_path, monkeypatch, f"[repos.{name}]\ntest_needs = {{ram_gb = 8}}\n")
    # w1: 2 lanes free, plenty of memory. w2: 2 lanes free, but 64 GB x 5% = 3 GB free < 8 GB needed.
    _set_views(monkeypatch, lambda n: [_w("w1"), _w("w2", mem_free_pct=5)])
    rc, out, err = _test(capsys, "-q", "--json", "--collect-local", "--wait-max", "3s", "--shards", "4",
                         "--cpus", "1", "--", "-m", "not serial", "tests/test_math.py")
    assert rc != wait.NOTHING_FITS and "waiting for a lane" not in err, err
