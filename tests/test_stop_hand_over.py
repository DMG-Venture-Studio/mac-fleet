"""A stop at every step of a job's hand-over from one process to the next ends the job, and only the job.

A detached job passes from `fleet exec` to its placer, then to a wrapper here or to `lane start` and the lane's
session on a worker. Each step is held open while the stop lands."""

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

import reap
from fleet_lib import cli, config, detach, lanes, remote, slots
from test_detach import nowhere  # noqa: F401  (fixture)
from test_offload import _wait as wait_lane
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


# ---------- the worker's side: `lane start`, one step at a time ----------

STEPS = {"unpacking the payload": ("tar", "*"), "making the checkout": ("git", '*" worktree add "*'),
         "opening the session": ("tmux", '*" new-session "*')}


@needs_tmux
@pytest.mark.parametrize("conf", ["", "slots=1\n"], ids=["fresh worktree", "warm slot"])
@pytest.mark.parametrize("step", STEPS)
def test_a_lane_stopped_while_its_start_prepares_it_never_runs(worker, monkeypatch, tmp_path, step, conf):  # noqa: F811
    lid = f"sho{list(STEPS).index(step)}{len(conf)}"
    marker, held, go = tmp_path / "marker", tmp_path / "held", tmp_path / "go"
    exe, pattern = STEPS[step]
    shims = tmp_path / "shims"
    shims.mkdir()
    (shims / exe).write_text(f'#!/bin/sh\ncase " $* " in {pattern}) [ -e "{held}" ] || {{ : >"{held}"; '
                             f'{reap.hold(go, 0.05)} }} ;; esac\nexec "{shutil.which(exe)}" "$@"\n')
    (shims / exe).chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    monkeypatch.setattr(slots, "lane_conf", lambda *a: conf)
    cfg = config.load()
    start = threading.Thread(target=lanes.dispatch, args=(cfg, {"repo": str(worker), "command": f"touch {marker}; sleep 60"},
                                                          "w1", "test", lid))
    start.start()
    try:
        end = time.time() + 30
        while not held.exists():
            assert time.time() < end, "the start never reached this step"
            time.sleep(0.02)
        assert remote.run("w1", [config.LANE_BIN, "stop", lid]).returncode == 0
        go.touch()
        start.join(60)
        end = time.time() + 30
        while not marker.exists() and time.time() < end and f"lane-{lid}" in subprocess.run(
                ["tmux", "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True).stdout.split():
            time.sleep(0.05)  # the session `lane start` opened ends by itself, with nothing run
        wait_lane(cfg, lid, {"stopped"}, timeout=30)
        assert not marker.exists()
    finally:
        go.touch()
        start.join(60)
        remote.run("w1", [config.LANE_BIN, "stop", lid])


# ---------- this Mac's side ----------

def test_a_stop_before_the_placer_can_act_on_it_waits_for_it(nowhere, tmp_path, monkeypatch, capsys):  # noqa: F811
    """The placer's Python takes a second to start, as on a busy Mac; the stop is sent as soon as it exists."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text("import time\ntime.sleep(1)\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(site), os.environ.get("PYTHONPATH")])))
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    assert cli.main(["exec", "--detach", "-q", "--id", "sho-early", "--", "true"]) == 0
    assert cli.main(["stop", "sho-early"]) == 0
    assert cli.main(["wait", "--interval", "0.1", "--timeout", "60s", "sho-early"]) == 121, capsys.readouterr().err


@contextlib.contextmanager
def _job(handle, rec, running):
    d = config.STATE / "detached" / handle
    detach._write_record(handle, {"handle": handle, **rec})
    with open(d / "lock", "w") as lock:
        if running:
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            shutil.rmtree(d)


WAITING, LOCAL, LANE = {"kind": "waiting", "placer_pid": 111}, {"kind": "local", "wrapper_pid": 222}, {"kind": "lane"}


@pytest.mark.parametrize("before,after,running,signalled,answer", [
    (WAITING, WAITING, True, [111], True),
    (WAITING, LOCAL, True, [111, 222], True),  # too late for the placer's last look: the wrapper gets it
    (WAITING, LANE, True, [111], False),  # the same with a lane: `fleet stop` goes on to stop that
    (LOCAL, LOCAL, True, [222], True),
    (WAITING, WAITING, False, [], False),  # over: the ids may be anyone's
    (LOCAL, LOCAL, False, [], False),
])
def test_a_stop_signals_whoever_has_the_job_now_and_nobody_once_it_is_over(monkeypatch, before, after, running,
                                                                            signalled, answer):
    sent = []

    def kill(pid, sig):
        sent.append(pid)
        detach._write_record("sho-sig", {"handle": "sho-sig", **after})

    monkeypatch.setattr(detach, "os", SimpleNamespace(**{**vars(os), "kill": kill}))
    with _job("sho-sig", before, running):
        assert detach.signal_job(detach.record("sho-sig")) is answer
    assert sent == signalled


@pytest.mark.parametrize("wrote", [{"kind": "waiting", "why": "w1: no free lanes"}, LOCAL, {**LANE, "host": "w1"}],
                         ids=["waiting", "local", "lane"])
def test_what_the_placer_wrote_stands_however_late_the_command_goes_on(monkeypatch, wrote):
    """The placer gets this far before `fleet exec --detach` runs another line."""
    handle = "sho-late"
    rec = {"handle": handle, **wrote}

    def popen(*_, **__):
        detach._write_record(handle, rec)
        return SimpleNamespace(pid=99_999_999)

    monkeypatch.setattr(detach, "subprocess", SimpleNamespace(DEVNULL=subprocess.DEVNULL, Popen=popen))
    try:
        detach.start_waiting(handle, {"command": "true"}, False, 30, False, 0.1)
        got = detach.record(handle)
        assert got == ({**rec, "placer_pid": 99_999_999} if wrote["kind"] == "waiting" else rec)
        assert json.loads((config.STATE / "detached" / handle / "record.json").read_text()) == rec
    finally:
        shutil.rmtree(config.STATE / "detached" / handle)
