"""Red: a stop that reaches the worker before `lane start` has made the lane's folder is lost, and the job runs.

`lane stop` leaves its mark in the lane's folder, so with no folder yet it leaves none and fails. When the SSH start
call and the question after it both got no answer, the job may still be on its way there: the stop is asked for, the
lane is recorded as lost, and then `lane start` makes the folder, finds no mark and runs the whole job.
"""

import os
import shutil
import subprocess
import time

import reap
from fleet_lib import config, remote
from test_detach import _place_in_process, _stop_self
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)

LID = "red4-nofolder"


@needs_tmux
def test_a_job_stopped_before_its_lane_folder_exists_never_runs(worker, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.chdir(worker)
    marker, held, go = tmp_path / "marker", tmp_path / "held", tmp_path / "go"
    slow = tmp_path / "slow"  # a worker slow to make the lane's folder: held until the stop has been and gone
    slow.mkdir()
    (slow / "mkdir").write_text(f'#!/bin/sh\ncase "$*" in *"/lanes/{LID}/payload"*) : >"{held}"; {reap.hold(go, 0.05)} ;; '
                                f'esac\nexec "{shutil.which("mkdir")}" "$@"\n')
    (slow / "mkdir").chmod(0o755)
    run, starts, asked = remote.run, [], []

    def cut_off(host, argv, stdin=None, timeout=30):
        if argv[1:2] == ["start"]:  # the SSH call gives up; what it started on the worker does not
            home = remote.fake_home(host)
            proc = subprocess.Popen([str(home / argv[0]), *argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, cwd=home,
                                    env={**os.environ, "HOME": str(home), "PATH": f"{slow}:{os.environ['PATH']}"})
            starts.append(proc)
            proc.stdin.write(stdin)
            proc.stdin.close()
            end = time.time() + 30
            while not held.exists():
                assert time.time() < end, "the start never got as far as its folder"
                time.sleep(0.02)
            _stop_self()
            raise subprocess.TimeoutExpired(argv, timeout)
        if argv[1:2] == ["status"] and not asked:
            asked.append(1)
            raise subprocess.TimeoutExpired(argv, timeout)
        return run(host, argv, stdin, timeout)

    monkeypatch.setattr(remote, "run", cut_off)
    try:
        _place_in_process(monkeypatch, LID, [f"touch {marker}; sleep 60"], "w1")
        go.touch()
        starts[0].wait(60)
        end = time.time() + 10
        while time.time() < end and not marker.exists():
            time.sleep(0.1)
        assert not marker.exists(), "the job ran on the worker after it had been stopped"
    finally:
        go.touch()
        for p in starts:
            p.wait(60)
        run("w1", [config.LANE_BIN, "stop", LID])
