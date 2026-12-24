"""Red lane: a part of a stopped job's output, saved while it still printed, must not pass for the whole.

Another process (the watcher) saves the log while the job is being stopped; `fleet stop`'s own last fetch
gets no answer. The worker still has the whole output, so the next `fleet wait` must hand it back, not
the saved part, and must not delete the worker's copy with the rest unread.
"""

import time

from fleet_lib import config, lanes
import reap
from test_detach import _lane_dir, _no_answer, _start, _wait, _worker_status
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_output_saved_during_a_stop_whose_last_fetch_failed_is_completed(worker, monkeypatch, capsys):  # noqa: F811
    h = "rdlog-stopfail"
    (worker / ".fleet").mkdir()
    (worker / ".fleet" / "lane-post.sh").write_text("echo last\n")
    _start(worker, monkeypatch, capsys, h, "echo first; " + reap.hold(worker.parent / "never", 0.05))
    log, end = _lane_dir(worker, h) / "log", time.time() + 30
    while not (log.exists() and "first" in log.read_text()):
        assert time.time() < end, "the job never started"
        time.sleep(0.05)
    row = _worker_status(h, "running").split("\t")
    row[1] = "stopped"  # what the watcher reads just after the stop begins
    lanes.apply_status(config.load(), "w1", [lanes.get(h)], "\t".join(row))
    with monkeypatch.context() as m:
        _no_answer(m)
        lanes.stop(config.load(), h)
    assert "last" in log.read_text().splitlines()  # the worker has it all
    _, out, err = _wait(h, capsys=capsys)
    assert "last" in out.splitlines(), (out, err, "lane still on the worker:", _lane_dir(worker, h).exists())
