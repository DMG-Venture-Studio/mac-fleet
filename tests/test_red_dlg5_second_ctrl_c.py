"""Red: a second Ctrl-C while `fleet exec` ends the start it was making leaves the job running with nothing tracking it.

The first Ctrl-C sends a stop to the worker, which can take up to 15 s to answer. A second one in that time gives
the stop up: no lease was saved, so the job runs in full and no fleet command on this Mac knows it.
"""

import os
import signal
import time

import pytest

from fleet_lib import cli, lanes, remote
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)
from test_stop_before_start_arrives import _sessions, cut_off  # noqa: F401  (fixture)


@needs_tmux
@pytest.mark.parametrize("step", ["on its way", "unpacking the payload", "opening the session"])
def test_a_second_ctrl_c_does_not_leave_the_job_running_unseen(cut_off, tmp_path, monkeypatch, step):  # noqa: F811
    arm, finish = cut_off
    lid = f"red5twice{len(step)}"
    marker = tmp_path / "marker"

    def interrupt():
        raise KeyboardInterrupt

    arm(step, lid, interrupt, True)
    run, again = remote.run, []

    def impatient(host, argv, stdin=None, timeout=30):
        if argv[1:2] == ["stop"] and not again:
            again.append(1)
            os.kill(os.getpid(), signal.SIGINT)
            time.sleep(0.05)  # Python acts on it here, unless it is ignored while the start is being ended
        return run(host, argv, stdin, timeout)

    monkeypatch.setattr(remote, "run", impatient)
    # As at a terminal, also when pytest itself was started in the background with SIGINT ignored.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        assert cli.main(["exec", "-q", "--host", "w1", "--id", lid, "--", f"touch {marker}; sleep 60"]) == 130
    except KeyboardInterrupt:
        pass  # how the command ends is not the point; what it leaves is
    finally:
        signal.signal(signal.SIGINT, before)
    assert again, "no stop was sent for the first Ctrl-C"
    assert finish() == 1
    end = time.time() + 30
    while f"lane-{lid}" in _sessions() and not marker.exists() and time.time() < end:
        time.sleep(0.05)
    tracked = [x["state"] for x in lanes.all_leases() if x["id"] == lid]
    assert not marker.exists(), f"the interrupted job ran on the worker; leases for it on this Mac: {tracked}"
