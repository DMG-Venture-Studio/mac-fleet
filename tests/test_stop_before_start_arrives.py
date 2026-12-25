"""A job stopped while its `lane start` is under way on the worker never runs, wherever that start had got to and
whatever stopped it, and leaves no lane that nothing tracks."""

import os
import shutil
import subprocess
import time

import pytest

import reap
from fleet_lib import cli, config, lanes, probe, remote
from test_detach import _place_in_process, _stop_self
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)

# Where the start is held while the stop comes and goes: the program it runs there, and its arguments.
STEPS = {"on its way": None, "before its folder": ("mkdir", '*"/lanes/{lid}/payload"*'), "unpacking the payload": ("tar", "*"),
         "making the checkout": ("git", '*" worktree add "*'), "opening the session": ("tmux", '*" new-session "*')}
# Who stops it, and what the worker says when asked whether the start got through.
STOPS = ["fleet stop, no answer", "fleet stop, no lane yet", "ctrl-c"]


@pytest.fixture
def cut_off(worker, tmp_path, monkeypatch):  # noqa: F811
    """`arm(step, lid, stop, answers)`: the SSH call that starts lane `lid` gives up, after `stop()`, with the start
    itself held at `step` on the worker. The returned call lets the start go on and waits for its end."""
    monkeypatch.chdir(worker)
    held, go, run, starts = tmp_path / "held", tmp_path / "go", remote.run, []
    shims = tmp_path / "shims"
    shims.mkdir()

    def begin(host, argv, stdin):
        home = remote.fake_home(host)
        proc = subprocess.Popen([str(home / argv[0]), *argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, cwd=home,
                                env={**os.environ, "HOME": str(home), "PATH": f"{shims}:{os.environ['PATH']}"})
        proc.stdin.write(stdin)
        proc.stdin.close()
        return proc

    def arm(step, lid, stop, answers):
        if STEPS[step]:
            exe, pattern = STEPS[step]
            (shims / exe).write_text(f'#!/bin/sh\ncase " $* " in {pattern.format(lid=lid)}) [ -e "{held}" ] || '
                                     f'{{ : >"{held}"; {reap.hold(go, 0.05)} }} ;; esac\nexec "{shutil.which(exe)}" "$@"\n')
            (shims / exe).chmod(0o755)
        asked = []

        def fake(host, argv, stdin=None, timeout=30):
            if argv[1:2] == ["start"]:
                if STEPS[step]:
                    starts.append(begin(host, argv, stdin))
                    end = time.time() + 30
                    while not held.exists():
                        assert time.time() < end, "the start never reached this step"
                        time.sleep(0.02)
                else:
                    starts.append((host, argv, stdin))
                stop()
                raise subprocess.TimeoutExpired(argv, timeout)
            if argv[1:2] == ["status"] and not answers and not asked:
                asked.append(1)
                raise subprocess.TimeoutExpired(argv, timeout)
            return run(host, argv, stdin, timeout)

        monkeypatch.setattr(remote, "run", fake)

    def finish():
        go.touch()
        for i, p in enumerate(starts):
            if isinstance(p, tuple):
                starts[i] = p = begin(*p)
            p.wait(60)
        return len(starts)

    yield arm, finish
    finish()


def _sessions():
    return subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True).stdout.split()


@needs_tmux
@pytest.mark.parametrize("stopped_by", STOPS)
@pytest.mark.parametrize("step", STEPS)
def test_a_job_stopped_while_its_start_is_under_way_never_runs(cut_off, tmp_path, monkeypatch, step, stopped_by):
    arm, finish = cut_off
    lid = f"sbs{list(STEPS).index(step)}{STOPS.index(stopped_by)}"
    marker = tmp_path / "marker"
    command = f"touch {marker}; sleep 60"
    if stopped_by == "ctrl-c":
        def interrupt():
            raise KeyboardInterrupt
        arm(step, lid, interrupt, True)
        assert cli.main(["exec", "-q", "--host", "w1", "--id", lid, "--", command]) == 130
    else:
        arm(step, lid, _stop_self, stopped_by == "fleet stop, no lane yet")
        _place_in_process(monkeypatch, lid, [command], "w1")
        # Collecting it may clean the lane before the start gets any further.
        assert cli.main(["wait", "--interval", "0.1", "--timeout", "60s", lid]) == 121
    assert finish() == 1
    end = time.time() + 30
    while f"lane-{lid}" in _sessions() and not marker.exists() and time.time() < end:
        time.sleep(0.05)  # a session the start still opened ends by itself, with nothing run
    assert not marker.exists() and f"lane-{lid}" not in _sessions()
    assert not [x for x in lanes.all_leases() if x["id"] == lid and x["state"] in lanes.ACTIVE]
    assert probe.probe_host("w1", config.load())["lanes_running"] == 0
    if stopped_by == "ctrl-c":  # no lease was ever saved, so nothing would remove what is left
        assert not (remote.fake_home("w1") / ".fleet" / "lanes" / lid).exists()


@needs_tmux
def test_an_id_stopped_before_it_started_can_be_given_again(worker, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.chdir(worker)
    lanes.end_start("w1", "sbs-again")
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "sbs-again", "--", "true"]) == 0
