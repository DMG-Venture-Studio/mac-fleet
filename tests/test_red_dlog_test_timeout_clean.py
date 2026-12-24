"""Red lane: `fleet test` stopping its shards must not delete a lane whose output it could not fetch."""

from fleet_lib import lanes, logs, wait
from test_detach import _no_answer
from test_fleet_test import _test, suite  # noqa: F401  (fixture)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_a_stopped_shard_whose_output_was_not_fetched_keeps_its_lane(suite, monkeypatch, capsys):  # noqa: F811
    (suite / "pkg" / "tests" / "test_wait.py").write_text(
        "import time\n\ndef test_long():\n    time.sleep(300)\n")
    before = {x["id"] for x in lanes.all_leases()}
    with monkeypatch.context() as m:
        _no_answer(m)
        rc, _, err = _test(capsys, "--collect-local", "--timeout", "30s", "--shards", "1", "--", "tests/test_wait.py")
    assert rc == wait.TIMEOUT, err
    mine = [x for x in lanes.all_leases() if x["id"] not in before and x["id"].endswith("-1")]
    assert mine, "no shard was started"
    for x in mine:
        on_worker = suite.parent / "hosts" / x["host"] / ".fleet" / "lanes" / x["id"] / "log"
        assert on_worker.exists() or logs.lane_log_path(x["id"]).exists(), err
