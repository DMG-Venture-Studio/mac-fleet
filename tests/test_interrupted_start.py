"""An interrupt while a job is being started on a worker lets the start finish and then ends the job, whichever
signal it is, wherever the start had got to, and however often it is sent: nothing of the job is left anywhere."""

import os
import shutil
import signal
import subprocess
import sys
import time

import pytest

import reap
import test_stop_before_start_arrives as sbs
from fleet_lib import cli, config, lanes, remote, slots
from test_fleet_test import RUNNER, suite  # noqa: F401  (fixture)
from test_offload import ROOT, needs_tmux, worker  # noqa: F401  (fixture)
from test_stop_before_start_arrives import _sessions, cut_off  # noqa: F401  (fixture)

SIGNALS = [signal.SIGHUP, signal.SIGINT, signal.SIGTERM]
STEPS = {**sbs.STEPS, "naming its branch": ("git", '*" checkout -q -b lane/{lid} "*')}
FRESH = ("making the checkout",)  # what a start in a fresh worktree does and one in a warm slot may not
ENTRIES = {"exec": ["exec", "-q"], "exec --detach": ["exec", "-q", "--detach"]}


def _left(lid, host="w1"):
    """What there is of the lane, on its worker and here."""
    fleet = remote.fake_home(host) / ".fleet"
    refs = "".join(subprocess.run(["git", "-C", str(r), "for-each-ref", "--format=%(refname)"], capture_output=True,
                                  text=True).stdout for r in (fleet / "repos").glob("*.git"))
    locks = [p for p in (fleet / "slots").glob("*/*.lock") if p.read_text().strip() == lid]
    return [str(x) for x in [*(p for p in (fleet / "lanes" / lid, fleet / "work" / lid, lanes._path(lid),
                                           config.STATE / "detached" / lid) if p.exists()),
                             *locks, *(r for r in refs.split() if r == f"refs/heads/lane/{lid}"),
                             *(s for s in _sessions() if s == f"lane-{lid}")]]


@pytest.fixture
def usual_signals():
    """As at a terminal, also when pytest itself was started in the background with SIGINT ignored."""
    before = {s: signal.signal(s, signal.default_int_handler if s == signal.SIGINT else signal.SIG_DFL) for s in SIGNALS}
    yield
    for s, h in before.items():
        signal.signal(s, h)


@needs_tmux
@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("sig", SIGNALS, ids=lambda s: s.name)
@pytest.mark.parametrize("step", STEPS)
def test_a_start_cut_off_from_here_ends_itself_on_the_worker(cut_off, usual_signals, tmp_path, monkeypatch,  # noqa: F811
                                                              step, sig, entry):
    """The call to the worker breaks off with the start still at work there, and every later step is interrupted too."""
    arm, finish = cut_off
    lid, marker = f"int{list(STEPS).index(step)}{int(sig)}{list(ENTRIES).index(entry)}", tmp_path / "marker"
    monkeypatch.setitem(sbs.STEPS, step, STEPS[step])
    monkeypatch.setattr(slots, "lane_conf", lambda *a, **k: "slots=0\n" if step in FRESH else "slots=2\n")
    arm(step, lid, lambda: os.kill(os.getpid(), sig), True)
    run, steps = remote.run, []

    def interrupted_again(host, argv, stdin=None, timeout=30):
        if argv[1] in ("stop", "clean"):
            steps.append(argv[1])
            os.kill(os.getpid(), sig)
        return run(host, argv, stdin, timeout)

    monkeypatch.setattr(remote, "run", interrupted_again)
    assert cli.main([*ENTRIES[entry], "--host", "w1", "--id", lid, "--", f"touch {marker}; sleep 60"]) == 130
    assert steps == ["stop", "clean"]
    assert not lanes._path(lid).exists() and not (config.STATE / "detached" / lid).exists()
    assert finish() == 1
    assert _left(lid) == [] and not marker.exists()


@needs_tmux
@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("sig", SIGNALS, ids=lambda s: s.name)
def test_the_whole_process_group_is_signalled_and_the_start_still_finishes(worker, tmp_path, sig, entry):  # noqa: F811
    """As a terminal does it: fleet and every process it started get the signal, twice, while the worker opens the session."""
    lid, held, go, shims = f"grp{int(sig)}{list(ENTRIES).index(entry)}", tmp_path / "held", tmp_path / "go", tmp_path / "shims"
    shims.mkdir()
    (shims / "tmux").write_text(f'#!/bin/sh\ncase " $* " in *" new-session "*) : >"{held}"; {reap.hold(go, 0.05)} '
                                f': >"{tmp_path}/landed" ;; esac\nexec "{shutil.which("tmux")}" "$@"\n')
    (shims / "tmux").chmod(0o755)

    def usual():
        for s in SIGNALS:
            signal.signal(s, signal.SIG_DFL)

    with open(tmp_path / "out", "w") as out:
        proc = subprocess.Popen([sys.executable, "-m", "fleet_lib", *ENTRIES[entry], "--host", "w1", "--id", lid, "--",
                                 "sleep 60"], cwd=worker, stdout=out, stderr=out, start_new_session=True, preexec_fn=usual,
                                env={**os.environ, "PYTHONPATH": str(ROOT), "PATH": f"{shims}:{os.environ['PATH']}"})
    try:
        end = time.time() + 60
        while not held.exists():
            assert time.time() < end and proc.poll() is None, (tmp_path / "out").read_text()
            time.sleep(0.05)
        for _ in range(2):
            os.killpg(proc.pid, sig)
            time.sleep(0.3)
        assert proc.poll() is None, "it did not wait for the start to finish"
        go.touch()
        assert proc.wait(60) == 130, (tmp_path / "out").read_text()
    finally:
        go.touch()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert (tmp_path / "landed").exists() and _left(lid) == []


@needs_tmux
@pytest.mark.parametrize("sig", SIGNALS, ids=lambda s: s.name)
def test_an_interrupt_while_a_test_runs_shards_start_leaves_none_of_them(suite, usual_signals, monkeypatch, capsys, sig):  # noqa: F811
    run, started = remote.run, []

    def interrupting(host, argv, stdin=None, timeout=30):
        res = run(host, argv, stdin, timeout)
        if argv[1:2] == ["start"]:
            started.append((host, argv[2]))
            os.kill(os.getpid(), sig)
        return res

    monkeypatch.setattr(remote, "run", interrupting)
    rc = cli.main(["test", "-q", "--interval", "0.2", "--collect-local", "--runner", RUNNER, "--shards", "2", "--",
                   "-m", "not serial and not slow", "tests"])
    assert rc == 130, capsys.readouterr().err
    assert started and [x for host, lid in started for x in _left(lid, host)] == []
    assert [x["id"] for x in lanes.all_leases() if x["state"] in lanes.ACTIVE] == []


@needs_tmux
def test_a_job_that_could_not_be_ended_stays_known(worker, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(worker)
    run = remote.run

    def silent(host, argv, stdin=None, timeout=30):
        if argv[1:2] == ["stop"]:
            raise subprocess.TimeoutExpired(argv, timeout)
        res = run(host, argv, stdin, timeout)
        if argv[1:2] == ["start"]:
            raise KeyboardInterrupt
        return res

    monkeypatch.setattr(remote, "run", silent)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "int-silent", "--", "sleep 60"]) == 130
    assert lanes.get("int-silent")["state"] in lanes.ACTIVE and "fleet stop int-silent" in capsys.readouterr().err
    monkeypatch.setattr(remote, "run", run)
    assert cli.main(["stop", "int-silent"]) == 0 and lanes.get("int-silent")["state"] == "stopped"


@needs_tmux
def test_a_branch_that_was_there_before_the_interrupted_start_is_kept(cut_off, usual_signals, monkeypatch):  # noqa: F811
    """An earlier job's work is on it: the start fails on it, and ending that start must not take it along."""
    arm, finish = cut_off
    monkeypatch.setattr(slots, "lane_conf", lambda *a, **k: "slots=0\n")
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "int-kept", "--", "echo work >work.txt"]) == 0
    lanes._path("int-kept").unlink()  # as after `fleet gc` or on another Mac: the id is free to give again
    bare = next((remote.fake_home("w1") / ".fleet" / "repos").glob("*.git"))
    tip = subprocess.run(["git", "-C", str(bare), "rev-parse", "lane/int-kept"], capture_output=True, text=True, check=True).stdout
    arm("unpacking the payload", "int-kept", lambda: os.kill(os.getpid(), signal.SIGINT), True)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "int-kept", "--", "true"]) == 130
    finish()
    assert not (remote.fake_home("w1") / ".fleet" / "lanes" / "int-kept").exists()
    assert subprocess.run(["git", "-C", str(bare), "rev-parse", "lane/int-kept"], capture_output=True, text=True).stdout == tip
