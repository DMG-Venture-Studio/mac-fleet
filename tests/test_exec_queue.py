"""`fleet exec` on a full fleet waits for a lane instead of running here; --here, --wait-max, --remote-only."""

import subprocess

import pytest

from fleet_lib import cli, lanes, remote
from fleet_lib.place import Decision
from test_exec_robust import provisioned  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)
from timing import within

FULL = Decision(None, "no host fits; run it here or wait", [], {"w1": "no free lanes (1 running, 0 starting, capacity 1)"},
                {"w1": "capacity"})
GONE = Decision(None, "no host fits; run it here or wait", [], {"w1": "unreachable (timeout)"}, {"w1": "unreachable"})


def _script(monkeypatch, answers):
    """_decide answers from `answers` in turn (the last one repeats); returns the list of calls' `fresh`."""
    seen = []

    def decide(cfg, job, fresh, reserve=None, fast=False):
        seen.append(fresh)
        return answers[min(len(seen), len(answers)) - 1]

    monkeypatch.setattr(cli, "_decide", decide)
    return seen


def _exec(*argv):
    return cli.main(["exec", "--interval", "0.1", *argv])


def test_full_fleet_waits_then_runs_here_nothing_when_a_worker_vanishes(provisioned, monkeypatch, capsys):
    monkeypatch.chdir(provisioned)
    seen = _script(monkeypatch, [FULL, FULL, GONE])
    rc = _exec("--wait-max", "5", "--", "echo hi")
    out, err = capsys.readouterr()
    assert rc == 0 and out == "hi\n" and len(seen) == 3
    assert err.count("waiting for a lane (w1: no free lanes") == 1
    assert "no worker reachable; running here instead" in err


def test_full_fleet_with_wait_max_zero_exits_120_and_runs_nothing(provisioned, monkeypatch, capsys):
    monkeypatch.chdir(provisioned)
    _script(monkeypatch, [FULL])
    rc = _exec("--wait-max", "0", "--", "echo ran > marker")
    err = capsys.readouterr().err
    assert rc == 120 and "FLEET-ERROR 120 nothing_fits: no lane came free within 0 (w1: no free lanes" in err
    assert "running here" not in err and not (provisioned / "marker").exists()


def test_full_fleet_past_wait_max_exits_120(provisioned, monkeypatch, capsys):
    monkeypatch.chdir(provisioned)
    _script(monkeypatch, [FULL])
    import time
    t = time.time()
    assert _exec("--wait-max", "0.5", "--", "true") == 120
    within(time.time() - t, 1, "giving up after --wait-max 0.5")
    assert "no lane came free within 0.5" in capsys.readouterr().err


def test_a_lane_freed_between_the_first_placement_and_the_first_tick_is_taken(provisioned, monkeypatch, capsys):
    monkeypatch.chdir(provisioned)
    seen = _script(monkeypatch, [FULL, Decision("local", "interactive work stays on this machine")])
    assert _exec("--wait-max", "5", "--", "echo taken") == 0
    assert len(seen) == 2 and capsys.readouterr().out == "taken\n"


def test_reprobes_at_most_every_15_seconds(provisioned, monkeypatch):
    monkeypatch.chdir(provisioned)
    seen = _script(monkeypatch, [FULL])
    _exec("--wait-max", "1", "--", "true")
    assert len(seen) > 3 and seen[1:] == [False] * (len(seen) - 1)


def test_here_runs_at_once_even_on_a_busy_mac_and_never_asks_the_workers(provisioned, monkeypatch, capsys):
    monkeypatch.chdir(provisioned)
    monkeypatch.setenv("FLEET_TEST_LOAD", "40.0/8")
    seen = _script(monkeypatch, [FULL])
    assert _exec("--here", "--", "echo now") == 0
    assert seen == [] and capsys.readouterr().out == "now\n"


@pytest.mark.parametrize("extra", [["--remote-only"], ["--host", "w1"]])
def test_here_with_remote_only_or_host_exits_2(provisioned, monkeypatch, capsys, extra):
    monkeypatch.chdir(provisioned)
    assert _exec("--here", *extra, "--", "true") == 2
    assert "--here can't be used" in capsys.readouterr().err


def test_remote_only_waits_the_same_and_exits_120_when_no_worker_is_reachable(provisioned, monkeypatch, capsys):
    monkeypatch.chdir(provisioned)
    seen = _script(monkeypatch, [FULL, GONE])
    assert _exec("--remote-only", "--wait-max", "5", "--", "true") == 120
    assert len(seen) == 2 and "waiting for a lane" in capsys.readouterr().err


def test_exec_writes_no_fair_share_record_while_waiting(provisioned, monkeypatch):
    from fleet_lib import config
    monkeypatch.chdir(provisioned)
    _script(monkeypatch, [FULL])
    _exec("--wait-max", "0.3", "--", "true")
    assert not (config.TEST_RUNS / "active").exists() or not list((config.TEST_RUNS / "active").glob("*.json"))


def test_run_here_needs_wait(provisioned, capsys):
    assert cli.main(["run", "--here", str(provisioned / "x.toml")]) == 1
