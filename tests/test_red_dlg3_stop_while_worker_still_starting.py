"""Red: a stop during a start that got no clear answer is recorded as done, while the job then runs on the worker.

The SSH call that starts a lane can time out with the worker still preparing the checkout, and the question that
follows can go unanswered too. The stop then reaches the worker before the lane has a session: `lane stop` writes
`stopped` and finds nothing to end, `lane start` goes on, opens the session, and the runner writes `running` and
runs the whole job. The lease here already reads `stopped`, so nothing tracks the lane that is left.
"""

import os
import shutil
import subprocess
import time

from fleet_lib import config, remote
from test_detach import _place_in_process, _stop_self
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_a_stopped_job_never_runs_on_a_worker_that_was_still_starting_it(worker, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.chdir(worker)
    marker, go = tmp_path / "marker", tmp_path / "go"
    slow = tmp_path / "slow"  # a worker slow to open the session: held until the stop has been and gone
    slow.mkdir()
    (slow / "tmux").write_text(f'#!/bin/sh\nif [ "$1" = new-session ]; then i=0; while [ ! -f "{go}" ] && [ $i -lt 600 ]; '
                               f'do sleep 0.1; i=$((i + 1)); done; fi\nexec "{shutil.which("tmux")}" "$@"\n')
    (slow / "tmux").chmod(0o755)
    run, starts, asked = remote.run, [], []

    def cut_off(host, argv, stdin=None, timeout=30):
        if argv[1:2] == ["start"]:  # the SSH call gives up; what it started on the worker does not
            home = remote.fake_home(host)
            proc = subprocess.Popen([str(home / argv[0]), *argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, cwd=home,
                                    env={**os.environ, "HOME": str(home), "PATH": f"{slow}:{os.environ['PATH']}"})
            proc.stdin.write(stdin)
            proc.stdin.close()
            starts.append(proc)
            status = home / ".fleet" / "lanes" / "red3-late" / "status"
            end = time.time() + 30
            while not (status.exists() and "worktree=" in status.read_text()):
                assert time.time() < end, "the start never got as far as its session"
                time.sleep(0.05)
            _stop_self()
            raise subprocess.TimeoutExpired(argv, timeout)
        if argv[1:2] == ["status"] and not asked:
            asked.append(1)
            raise subprocess.TimeoutExpired(argv, timeout)
        return run(host, argv, stdin, timeout)

    monkeypatch.setattr(remote, "run", cut_off)
    try:
        _place_in_process(monkeypatch, "red3-late", [f"touch {marker}; sleep 60"], "w1")
        go.touch()
        starts[0].wait(60)
        end = time.time() + 10
        while time.time() < end and not marker.exists():
            time.sleep(0.1)
        assert not marker.exists(), "the job ran on the worker after fleet had recorded it as stopped"
    finally:
        go.touch()
        for p in starts:
            p.wait(60)
        run("w1", [config.LANE_BIN, "stop", "red3-late"])
