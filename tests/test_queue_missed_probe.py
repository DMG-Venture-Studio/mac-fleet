"""A job that waits for a worker keeps waiting when that worker misses a probe; it goes elsewhere only once the worker
has been silent for GONE_S. On 2026-12-28 a full worker missed one 5 s probe and two waiting jobs ran on the main Mac."""

import pytest

from fleet_lib import waitroom
from fleet_lib.place import Decision
from test_exec_queue import FULL, GONE, _exec, _leave_no_host_profile, _script  # noqa: F401  (fixture)
from test_exec_robust import provisioned  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)

HERE = Decision("local", "interactive work stays on this machine")


def _both(w1, w2):
    return Decision(None, "no host fits; run it here or wait", [], {"w1": w1, "w2": w2}, {"w1": w1, "w2": w2})


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(waitroom.time, "time", lambda: now[0])
    return now


def test_one_missed_probe_does_not_end_the_wait(provisioned, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(provisioned)
    seen = _script(monkeypatch, [FULL, GONE, GONE, FULL, HERE])
    assert _exec("--wait-max", "10", "--", "echo hi") == 0
    assert len(seen) == 5
    err = capsys.readouterr().err
    assert "no worker reachable" not in err and err.count("waiting for a lane") == 1


def test_a_job_that_is_not_waiting_runs_here_at_once(provisioned, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(provisioned)
    seen = _script(monkeypatch, [GONE])
    assert _exec("--wait-max", "10", "--", "echo hi") == 0
    assert len(seen) == 1 and "no worker reachable; running here instead" in capsys.readouterr().err


def test_a_silent_worker_is_gone_after_a_minute(clock):
    p = waitroom.Patience()
    assert p.judge(FULL)[0] == "wait"
    clock[0] += 59
    assert p.judge(GONE) == ("wait", "w1: unreachable (timeout)")
    clock[0] += 2
    assert p.judge(GONE) == ("here", "no worker reachable")


def test_an_answer_starts_the_minute_again(clock):
    p = waitroom.Patience()
    for _ in range(4):
        assert p.judge(FULL)[0] == "wait"
        clock[0] += 40
        assert p.judge(GONE)[0] == "wait"


def test_only_a_worker_the_job_could_use_is_waited_for(clock):
    p = waitroom.Patience()
    assert p.judge(_both("misfit", "capacity"))[0] == "wait"
    assert p.judge(_both("misfit", "unreachable"))[0] == "wait"  # the main case: one worker never fits, the other is silent
    assert p.judge(_both("unreachable", "misfit"))[0] == "here"


def test_a_detached_job_already_waits_when_its_process_starts(clock):
    p = waitroom.Patience(waiting=True)
    assert p.judge(GONE)[0] == "wait"
    clock[0] += 61
    assert p.judge(GONE)[0] == "here"


def test_a_failed_hand_off_is_no_missed_probe(clock):
    p = waitroom.Patience()
    p.saw("w1")
    p.forget("w1")
    assert p.judge(GONE)[0] == "here"


def test_all_three_queues_use_it():
    """`fleet exec`, a detached job and `fleet test` read an answer through Patience, never through outcome() itself."""
    from fleet_lib import cli, detach, testrun
    for module in (cli, detach, testrun):
        text = open(module.__file__).read()
        assert "atience.judge(" in text and "outcome(d" not in text, module.__name__
