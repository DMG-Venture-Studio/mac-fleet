"""Red lane: a lane whose runner was killed can be cleaned, also when it was the worker's first lane.

The tmux server keeps the command line of the `tmux new-session` that started it, which ends in that first
lane's `lane _run <id>`. It must not be taken for the lane's own runner while other lanes keep it alive.
"""

import os
import signal
import subprocess
import time

from fleet_lib import cli
import reap
from test_detach import _lane_dir, _start, _wait
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


def _tmux(*args):
    return subprocess.run(["tmux", *args], capture_output=True, text=True)


@needs_tmux
def test_the_first_lane_can_be_cleaned_after_its_runner_was_killed(worker, monkeypatch, capsys):  # noqa: F811
    h, other = "rdelta-first", "rdelta-second"
    assert _tmux("list-sessions").returncode != 0, "a tmux server from another test is still up"
    hold = reap.hold(worker.parent / "never", 0.05)
    _start(worker, monkeypatch, capsys, h, "echo first; " + hold)
    _start(worker, monkeypatch, capsys, other, hold)
    log, end = _lane_dir(worker, h) / "log", time.time() + 30
    while not (log.exists() and "first" in log.read_text()):
        assert time.time() < end, "the job never started"
        time.sleep(0.05)
    os.kill(int(_tmux("display-message", "-p", "-t", f"lane-{h}", "#{pane_pid}").stdout), signal.SIGKILL)
    while _tmux("has-session", "-t", f"lane-{h}").returncode == 0:
        assert time.time() < end, "the session outlived its runner"
        time.sleep(0.05)
    rc, out, err = _wait(h, capsys=capsys)
    assert (rc, out) == (122, "first\n"), err  # lost
    rc = cli.main(["collect", h, "--clean"])
    ps = subprocess.run(["pgrep", "-fl", f"lane _run {h}"], capture_output=True, text=True).stdout
    assert rc == 0 and not _lane_dir(worker, h).exists(), (capsys.readouterr().err, err, ps)
