"""Red lane: `fleet collect --clean` must not delete the only whole copy of a job's output.

A worker out of reach past the lease makes the lane `lost` while its job runs on. A `fleet wait` once the
worker is back saves what the job had printed by then; after the job ends, cleaning the lane must first save
the rest.
"""

import time

from fleet_lib import cli, config, lanes, logs
import reap
from test_detach import _lane_dir, _start, _wait, _worker_status
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_collect_clean_saves_what_a_lost_lane_printed_after_the_first_wait(worker, monkeypatch, capsys):  # noqa: F811
    h = "rdlog-lost"
    go = worker.parent / "go-lost"
    _start(worker, monkeypatch, capsys, h, "echo first; " + reap.hold(go, 0.05) + "echo last")
    log, end = _lane_dir(worker, h) / "log", time.time() + 30
    while not (log.exists() and "first" in log.read_text()):
        assert time.time() < end, "the job never started"
        time.sleep(0.05)
    lease = lanes.get(h)
    lease["lease_until"] = time.time() - 1
    lanes.save(lease)
    lanes.apply_status(config.load(), "w1", [lease], None)  # no answer, past the lease
    assert lanes.get(h)["state"] == "lost"
    _wait(h, capsys=capsys)
    go.touch()
    _worker_status(h, "done")
    assert log.read_text() == "first\nlast\n"
    cli.main(["collect", h, "--clean"])
    kept = [p.read_text() for p in (logs.lane_log_path(h), log) if p.exists()]
    assert "first\nlast\n" in kept, kept
