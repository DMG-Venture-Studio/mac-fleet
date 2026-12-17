"""Red lane: --wait-max bounds each wait on its own, so a run can wait about twice its limit.

`fleet test` waits for room twice in one run: once for the collection lane, once for the shards. The
limit is meant to bound the run's waiting ("--wait-max DURATION bounds the wait"; the retry after a
stale collection carries what was waited forward for that reason). After the collection waited most of
the limit, the shard placement waits the whole limit again before exit 120, so `--wait-max 5m` (the
stop check's setting) can hold a session for about ten minutes.

Driven through the run's own wait loop with the waits a busy fleet gives: the collection's attempt
finds no room for 3 s and then gets a lane; the shards' attempt never finds room. With --wait-max 4s,
the run must give up with 120 once 4 s of waiting are spent in all.
"""

import argparse
import time

import pytest

from fleet_lib import testrun, wait
from timing import within
from test_fleet_test import RUNNER, suite, worker  # noqa: F401  (fixtures)

LIMIT = 4.0


def test_the_wait_limit_bounds_the_collection_and_shard_waits_together(suite):
    args = argparse.Namespace(pytest_args=[], runner=RUNNER, junitxml=None, timeout=None, wait_max=f"{LIMIT:g}s",
                              interval=0.2, fresh=False, docker=False, secret=None)
    run = testrun.Run(args, note=lambda *a, **k: None)
    t0 = time.time()

    def collection(fresh):  # every worker busy for 3 s, then the collection lane fits
        return ("ok", None, False) if time.time() >= t0 + 3.0 else ("wait", "w1: no free lanes", False)

    assert run._until_room(collection)[0] == "ok"
    with pytest.raises(testrun.TestRunError) as e:
        run._until_room(lambda fresh: ("wait", "w1: no free lanes", False))  # the shards never fit
    took = time.time() - t0
    assert e.value.code == wait.NOTHING_FITS
    assert run.waited_s <= LIMIT + 0.5, run.waited_s
    within(took, LIMIT, "the wait limit bounds collection and shard waits together")
