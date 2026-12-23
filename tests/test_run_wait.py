"""`fleet run --wait`: blocking dispatch on the real lane runner (local transport), and its exit codes."""

import json
import subprocess
import time
import types

import pytest

from fleet_lib import cli, lanes, wait
from fleet_lib.place import Decision
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


def _job(tmp_path, repo, command, **extra):
    p = tmp_path / "job.toml"
    lines = ["title = 't'", f"repo = {json.dumps(str(repo))}", f"command = {json.dumps(command)}"]
    lines += [f"{k} = {json.dumps(v)}" for k, v in extra.items()]
    p.write_text("\n".join(lines) + "\n")
    return str(p)


def _run(*argv):
    return cli.main(["run", "--wait", "--interval", "0.2", *argv])


def _hook_sleep(monkeypatch, on_running):
    """Call on_running(lane_id) the first time the wait loop sleeps with the lane running."""
    fired = []

    def fake_sleep(s):
        running = [x for x in lanes.all_leases() if x["state"] == "running"]
        if running and not fired:
            fired.append(1)
            on_running(running[0]["id"])
        time.sleep(min(s, 0.2))

    monkeypatch.setattr(wait, "time", types.SimpleNamespace(time=time.time, sleep=fake_sleep))


@needs_tmux
def test_wait_streams_log_and_exits_zero(worker, tmp_path, capsys):
    job = _job(tmp_path, worker, "echo first; sleep 1; echo second; printf 'no newline'")
    assert _run("--host", "w1", "--id", "w0", job) == 0
    out, err = capsys.readouterr()
    assert out == "first\nsecond\nno newline"
    assert "lane w0 → w1" in err and "done on w1 rc=0" in err and "lane/w0" in err
    assert "log: " in err and str(wait.local_log_path("w0")) in err


@needs_tmux
def test_wait_exits_with_the_jobs_own_code(worker, tmp_path, capsys):
    assert _run("--host", "w1", "--id", "w1f", _job(tmp_path, worker, "echo boom; exit 7")) == 7
    out, err = capsys.readouterr()
    assert "boom" in out and "failed on w1 rc=7" in err


@needs_tmux
def test_wait_json(worker, tmp_path, capsys):
    assert _run("--host", "w1", "--id", "wj", "--json", _job(tmp_path, worker, "echo hi; exit 3")) == 3
    out, _ = capsys.readouterr()
    r = json.loads(out)  # stdout is only the JSON; the log isn't streamed into it
    assert r["dispatched"] and r["state"] == "failed" and r["exit"] == 3 and r["rc"] == "3"
    assert r["lane"]["id"] == "wj" and r["log_tail"] == ["hi"] and r["log"].endswith("wj.log")


@needs_tmux
def test_a_silent_lane_gets_a_heartbeat_line_even_under_quiet(worker, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(wait, "HEARTBEAT_S", 0.5)
    job = _job(tmp_path, worker, "echo started; sleep 2; echo ended")
    assert _run("-q", "--host", "w1", "--id", "hb", job) == 0
    out, err = capsys.readouterr()
    assert out == "started\nended\n"
    beats = [x for x in err.splitlines() if "still running on w1" in x]
    assert beats and beats[0].startswith("fleet: lane hb still running on w1 after 0m, no new output for 0m; ")
    assert "fleet logs hb · fleet stop hb" in beats[0]


@needs_tmux
def test_a_silent_exec_with_quiet_and_remote_only_gets_the_heartbeat_line(worker, monkeypatch, capsys):
    monkeypatch.setattr(wait, "HEARTBEAT_S", 0.5)
    monkeypatch.chdir(worker)
    rc = cli.main(["exec", "-q", "--remote-only", "--interval", "0.2", "--host", "w1", "--id", "hx", "--",
                   "echo a; sleep 2; echo b"])
    out, err = capsys.readouterr()
    assert (rc, out) == (0, "a\nb\n"), err
    assert "fleet: lane hx still running on w1 after 0m, no new output for 0m; " in err


def test_heartbeat_line_counts_hours():
    assert wait.heartbeat_line("x", "i9b", 3725, 1800) == (
        "lane x still running on i9b after 1h 2m, no new output for 30m; fleet logs x · fleet stop x")


@needs_tmux
def test_wait_timeout_leaves_lane_running(worker, tmp_path, capsys):
    assert _run("--host", "w1", "--id", "wt", "--timeout", "1s", _job(tmp_path, worker, "sleep 60")) == wait.TIMEOUT
    _, err = capsys.readouterr()
    assert "timed out" in err and "fleet stop wt" in err
    assert "fleet: FLEET-ERROR 124 timeout: lane wt timeout on w1" in err
    assert lanes.get("wt")["state"] in lanes.ACTIVE
    lanes.stop(cli.config.load(), "wt")


@needs_tmux
def test_ctrl_c_stops_the_lane(worker, tmp_path, capsys, monkeypatch):
    def interrupt(_):
        raise KeyboardInterrupt

    _hook_sleep(monkeypatch, interrupt)
    assert _run("--host", "w1", "--id", "wc", _job(tmp_path, worker, "echo started; sleep 60")) == wait.INTERRUPTED
    assert lanes.get("wc")["state"] == "stopped"
    assert "stopping lane wc" in capsys.readouterr().err


@needs_tmux
def test_lane_stopped_elsewhere(worker, tmp_path, monkeypatch):
    _hook_sleep(monkeypatch, lambda lid: lanes.stop(cli.config.load(), lid))
    assert _run("--host", "w1", "--id", "ws", _job(tmp_path, worker, "sleep 60")) == wait.STOPPED


@needs_tmux
def test_lost_lane(worker, tmp_path, monkeypatch, capsys):
    _hook_sleep(monkeypatch, lambda lid: subprocess.run(["tmux", "kill-session", "-t", f"lane-{lid}"], check=True))
    assert _run("--host", "w1", "--id", "wl", _job(tmp_path, worker, "sleep 60")) == wait.LOST
    assert "lost on w1" in capsys.readouterr().err


def test_nothing_fits_remote_only(worker, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: Decision(None, "no host fits", [], {"w1": "on battery"}))
    assert _run("--remote-only", _job(tmp_path, worker, "true")) == wait.NOTHING_FITS
    assert "not w1: on battery" in capsys.readouterr().err
    assert lanes.all_leases() == []


def test_nothing_fits_runs_here(worker, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: Decision(None, "no host fits", [], {"w1": "unreachable (timeout)"}, {"w1": "unreachable"}))
    assert _run(_job(tmp_path, worker, 'echo "local=$FLEET_LOCAL cpus=$FLEET_CPUS"; exit 6')) == 6
    out, err = capsys.readouterr()
    assert out == "local=1 cpus=1\n"
    assert [x for x in err.splitlines() if "from the defaults" not in x] == ["fleet: no worker reachable; running here instead"]
    assert lanes.all_leases() == []


def test_agent_and_container_jobs_never_fall_back(worker, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: Decision(None, "no host fits", [], {"w1": "on battery"}))
    job = _job(tmp_path, worker, 'echo ran > ran.txt')
    with open(job, "a") as f:
        f.write('[needs]\nimage = "alpine"\n')
    assert _run(job) == wait.NOTHING_FITS
    assert "not running it here: a container job" in capsys.readouterr().err
    assert not (worker / "ran.txt").exists()


def test_stays_local_runs_here(worker, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: Decision("local", "estimated 1 min"))
    job = _job(tmp_path, worker, 'echo "local=$FLEET_LOCAL" > ran.txt; echo out; exit 5')
    assert _run(job) == 5
    out, err = capsys.readouterr()
    assert out == "out\n" and "running here" in err
    assert (worker / "ran.txt").read_text() == "local=1\n"
    assert lanes.all_leases() == []


def test_dispatch_errors(worker, tmp_path, capsys):
    job = _job(tmp_path, worker, "true")
    assert _run("--host", "nope", job) == wait.DISPATCH_ERROR
    assert "nope is not in the fleet" in capsys.readouterr().err
    assert _run("--host", "w1", str(tmp_path / "missing.toml")) == wait.DISPATCH_ERROR
    assert _run("--host", "w1", "--json", _job(tmp_path, worker, "")) == wait.DISPATCH_ERROR
    assert json.loads(capsys.readouterr().out)["state"] == "dispatch_error"


def test_timeout_needs_wait(worker, tmp_path):
    assert cli.main(["run", "--timeout", "5m", _job(tmp_path, worker, "true")]) == 1


def test_exit_codes_are_distinct_and_documented():
    from test_offload import ROOT
    codes = sorted(set(wait.EXIT.values()))
    assert wait.EXIT["main_mac_busy"] == wait.EXIT["nothing_fits"]  # both: "nothing was started, nothing ran here"
    assert len(set(wait.EXIT) - {"main_mac_busy"}) == len(codes)
    readme = (ROOT / "README.md").read_text()
    for code in codes:
        assert f"{code} " in readme
    assert wait.parse_duration("90") == 90 and wait.parse_duration("30m") == 1800 and wait.parse_duration("2h") == 7200
    with pytest.raises(ValueError):
        wait.parse_duration("soon")
