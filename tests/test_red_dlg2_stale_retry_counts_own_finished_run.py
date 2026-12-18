"""Red lane: a `fleet test` retry after a stale collection is refused by its own first try's load record.

aac578d made a process count its own local-run record in its next load check. The stale-collection
retry is `main(args)` again in the same process: the first try went here, was admitted for every core
(`go_local` asks for `local_cpus()`), and wrote that into this process's record. The first try's shards
are stopped (`stop_all`) before the retry starts, yet the retry's own admission adds those threads on top
of the load again. On 8 cores with the load at 5.0 (limit 12.0), any fresh caller is let through, the
first try was let through, but the retry reads 5.0 + 8 = 13.0 and exits 120 main_mac_busy: the run the
user asked for never runs, refused for threads that no longer exist.
"""

import json
import os

from fleet_lib import config
from test_fair_placement import _set_views  # noqa: F401
from test_fleet_test import _test, needs_tmux, suite, worker  # noqa: F401  (fixtures)


def _clear_records():
    for f in (config.STATE / "local-jobs").glob("*.json"):
        f.unlink()


@needs_tmux
def test_a_stale_collection_retry_is_not_refused_by_its_own_stopped_first_try(suite, monkeypatch, capsys):
    _set_views(monkeypatch, lambda n: [])  # no workers: the run goes here, through the load check
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.setenv("FLEET_TEST_LOAD", "5.0/8")  # limit 1.5 x 8 = 12.0: a fresh caller may start
    assert _test(capsys, "-q", "--shards", "1", "--", "-m", "not serial", "tests")[0] == 1  # caches the collection
    (entry,) = sorted(config.COLLECT_CACHE.rglob("*.json"))
    data = json.loads(entry.read_text())
    data["data"]["items"].append(["tests/test_math.py::test_gone", "pkg/tests/test_math.py::test_gone", False])
    entry.write_text(json.dumps(data))
    _clear_records()  # the warm-up run is long past: only the run under test may weigh

    rc, out, err = _test(capsys, "-q", "--wait-max", "0", "--shards", "1", "--", "-m", "not serial", "tests")
    assert "cached collection is dropped" in err, err
    assert "main_mac_busy" not in err, err
    assert rc == 1, (rc, err)  # the suite ran (its one failing test), as the first try would have
