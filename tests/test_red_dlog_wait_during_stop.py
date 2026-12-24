"""Red lane: `fleet wait` running while `fleet stop` ends the job must hand back all the job printed.

The worker writes `stopped` before the job and its teardown have finished printing. A wait that polls in
between must not hand back (and call final) the part printed so far, then something longer when asked again.
"""

import threading
import time

from fleet_lib import config, lanes
import reap
from test_detach import _lane_dir, _start, _wait
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_a_wait_during_a_stop_hands_back_the_same_whole_output_as_the_next_wait(worker, monkeypatch, capsys):  # noqa: F811
    h = "rdlog-stopwait"
    (worker / ".fleet").mkdir()
    (worker / ".fleet" / "lane-post.sh").write_text("sleep 4\necho last\n")
    _start(worker, monkeypatch, capsys, h, "echo first; " + reap.hold(worker.parent / "never", 0.05))
    log, end = _lane_dir(worker, h) / "log", time.time() + 30
    while not (log.exists() and "first" in log.read_text()):
        assert time.time() < end, "the job never started"
        time.sleep(0.05)
    stopper = threading.Thread(target=lanes.stop, args=(config.load(), h))
    stopper.start()
    try:
        rc, out, _ = _wait(h, capsys=capsys)
    finally:
        stopper.join(60)
    rc2, again, _ = _wait(h, capsys=capsys)
    assert "last" in again.splitlines()
    assert (rc, out) == (rc2, again)
