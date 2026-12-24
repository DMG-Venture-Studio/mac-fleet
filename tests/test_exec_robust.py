"""Never a hard dependency (local fallback), parallel execs spreading out, CPU slots, SSH reuse, lane shell rules."""

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import threading
from pathlib import Path
import time

import pytest

from fleet_lib import cli, config, events, lanes, mesh, probe, remote, wait, logs
from fleet_lib.place import Needs, place
from timing import within
from test_offload import ROOT, needs_tmux, view, worker  # noqa: F401  (fixture)


def _exec(*argv):
    return cli.main(["exec", "--interval", "0.2", *argv])


def _fake_home(worker, host="w1"):
    return worker.parent / "hosts" / host


@pytest.fixture
def provisioned(worker):
    """w1 as `fleet up` leaves it: a profile with lane capacity, so placement will consider it."""
    config.HOSTS.mkdir(parents=True, exist_ok=True)
    (config.HOSTS / "w1.json").write_text(json.dumps({"profile": {"lanes": 4, "role": "worker"}}))
    config.PROBE.unlink(missing_ok=True)
    yield worker
    config.PROBE.unlink(missing_ok=True)
    (config.HOSTS / "w1.json").unlink(missing_ok=True)  # it has no specs: `fleet up`'s table can't print it


# ---------- 1. never a hard dependency ----------

def test_no_worker_reachable_runs_here_in_your_directory(provisioned, monkeypatch, capsys):
    """The real placement path, with every worker timing out: fast probe, then the command runs here."""
    worker = provisioned
    (worker / "sub").mkdir()
    (worker / "a.txt").write_text("dirty\n")
    monkeypatch.chdir(worker / "sub")
    seen = []

    def offline(host, script, timeout=20, connect_timeout=6):
        seen.append((host, timeout, connect_timeout))
        raise subprocess.TimeoutExpired("ssh", timeout)

    monkeypatch.setattr(remote, "run_script", offline)
    started = time.time()
    rc = _exec("--", 'pwd; cat ../a.txt; echo "cpus=$FLEET_CPUS local=$FLEET_LOCAL"; exit 9')
    took = time.time() - started
    out, err = capsys.readouterr()
    assert rc == 9
    assert out.splitlines() == [str((worker / "sub").resolve()), "dirty", f"cpus={min(4, os.cpu_count())} local=1"]
    lines = [x for x in err.splitlines() if "from the defaults" not in x]  # first run in this test session
    assert lines == ["fleet: no worker reachable; running here instead"]
    assert seen == [("w1", probe.FAST["script"], probe.FAST["connect"])]  # the placement probe is the fast one
    within(took, 5, "falling back to running here")
    assert lanes.all_leases() == []


def test_remote_only_keeps_exit_120(provisioned, monkeypatch, capsys):
    worker = provisioned
    monkeypatch.chdir(worker)
    monkeypatch.setattr(remote, "run_script", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("ssh", 1)))
    assert _exec("--remote-only", "--", "echo ran > ran.txt") == wait.NOTHING_FITS
    err = capsys.readouterr().err
    assert "fleet: FLEET-ERROR 120 nothing_fits: no worker reachable\n" in err and not (worker / "ran.txt").exists()
    # A command's own 124 (as from `timeout`) has no FLEET-ERROR line: only that line marks a fleet failure.
    assert _exec("--", "exit 124") == 124
    assert "FLEET-ERROR" not in capsys.readouterr().err
    assert _exec("--remote-only", "--json", "--", "true") == wait.NOTHING_FITS
    assert json.loads(capsys.readouterr().out)["fleet_error"] is True


def test_failed_hand_off_runs_here_and_marks_the_worker_unreachable(provisioned, monkeypatch, capsys):
    worker = provisioned
    monkeypatch.chdir(worker)
    probe.probe_all(config.load())  # w1 looks fine in the cache
    assert probe.cached(config.load())[0]["reachable"]

    def no_route(*a, **k):
        raise lanes.LaneError("hand-off to w1: ssh: connect to host 100.64.0.21 port 22: Operation timed out")

    monkeypatch.setattr(lanes, "hand_off", no_route)
    assert _exec("--id", "h1", "--", "echo here; exit 3") == 3
    out, err = capsys.readouterr()
    assert out == "here\n"
    assert "fleet: hand-off to w1 failed (" in err and "Operation timed out" in err
    assert err.endswith("; running here instead\n") and err.count("\n") == 1
    assert lanes.all_leases() == []  # the reservation is gone
    assert probe.cached(config.load())[0]["reachable"] is False  # the next exec won't wait on it again
    assert _exec("--remote-only", "--id", "h2", "--", "true") == wait.NOTHING_FITS


def test_start_that_never_reached_the_worker_runs_here(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    real = remote.run

    def refuse_start(host, argv, stdin=None, timeout=30):
        if argv[1:2] == ["start"]:
            return subprocess.CompletedProcess(argv, 255, b"", b"ssh: connection reset")
        return real(host, argv, stdin=stdin, timeout=timeout)

    monkeypatch.setattr(remote, "run", refuse_start)
    assert _exec("--host", "w1", "--id", "s1", "--", "echo here") == 0
    out, err = capsys.readouterr()
    assert out == "here\n" and "hand-off to w1 failed" in err and lanes.all_leases() == []


@needs_tmux
def test_a_start_that_may_have_run_is_never_run_here_too(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    real = remote.run

    def lose_the_answer(host, argv, stdin=None, timeout=30):
        res = real(host, argv, stdin=stdin, timeout=timeout)
        if argv[1:2] == ["start"]:
            raise subprocess.TimeoutExpired("ssh", timeout)  # it started, but we never heard back
        return res

    monkeypatch.setattr(remote, "run", lose_the_answer)
    assert _exec("--host", "w1", "--id", "s2", "--", "echo ran > ran.txt") == wait.DISPATCH_ERROR
    assert "Not running it here too" in capsys.readouterr().err
    assert not (worker / "ran.txt").exists()
    lease = lanes.get("s2")  # tracked, so reconcile finds it
    assert lease["state"] in ("starting", "running", "done")
    monkeypatch.setattr(remote, "run", real)
    end = time.time() + 10
    while lanes.get("s2")["state"] in lanes.ACTIVE and time.time() < end:
        lanes.reconcile(config.load())
        time.sleep(0.2)
    assert lanes.get("s2")["state"] == "done"


def test_bad_usage_is_still_an_error(worker, monkeypatch):
    monkeypatch.chdir(worker)
    assert _exec("--host", "nope", "--", "true") == wait.DISPATCH_ERROR
    assert _exec("--cpus", "0", "--", "true") == wait.DISPATCH_ERROR


# ---------- 2. parallel execs spread out ----------

def _views(monkeypatch, *names, **kw):
    views = [view(n, lanes_running=0, lanes_capacity=4, **kw) for n in names]
    monkeypatch.setattr(probe, "cached", lambda cfg, *a: views)
    config.PROBE.unlink(missing_ok=True)
    return views


def test_parallel_placements_reserve_and_spread(worker, monkeypatch):
    _views(monkeypatch, "w1", "w2", "w3", "w4")
    cfg = config.load()
    job = {"title": "t", "command": "true", "repo": str(worker), "needs": {"cpus": 4}}
    picks, barrier = [], threading.Barrier(4)

    def go(i):
        barrier.wait()
        picks.append(cli._decide(cfg, job, False, reserve=f"r{i}", fast=True).host)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(picks) == ["w1", "w2", "w3", "w4"]
    leases = lanes.all_leases()
    assert {x["state"] for x in leases} == {"reserved"} and lanes.pending_by_host(0) == {h: 1 for h in picks}
    assert lanes.cpus_by_host() == {h: 4 for h in picks}
    assert lanes.reconcile(cfg) == [] and lanes.get("r0")["state"] == "reserved"  # not "lost": it isn't there yet
    for i in range(4):
        lanes.release(f"r{i}")
    assert lanes.all_leases() == []


def test_reservation_of_a_dead_process_is_dropped(worker):
    lanes.save({"id": "ghost", "state": "reserved", "host": "w1", "pid": 999999, "created_ts": time.time(),
                "needs": {}})
    assert lanes.all_leases() == [] and not (config.LANES / "ghost.json").exists()


def test_ties_go_to_the_less_busy_host():
    # Half free on both, so the same score; b has fewer lanes going, so it wins over the first name.
    a = view("a", lanes_running=3, lanes_capacity=8, cpus=0)
    b = view("b", lanes_running=1, lanes_capacity=4, cpus=0)
    d = place(Needs(), [a, b], pending={"a": 1, "b": 1})
    assert d.ranked[0]["score"] == d.ranked[1]["score"] and d.host == "b"


# ---------- 3. CPU slots ----------

def test_cpu_slots_are_counted():
    v = view("w", cpus=8, lanes_running=1, lanes_capacity=8)
    assert place(Needs(cpus=4), [v]).host == "w"
    d = place(Needs(cpus=4), [v], cpu_used={"w": 6})
    assert d.host is None and d.rejected["w"] == "2 of 8 CPU threads free, job needs 4"
    assert place(Needs(cpus=16), [v]).rejected["w"] == "8 CPU threads, job needs 16"
    # Lanes this driver didn't start still take at least one thread each.
    assert "CPU threads free" in place(Needs(cpus=4), [view("w", cpus=8, lanes_running=5, lanes_capacity=14)]).rejected["w"]
    assert "8/8 CPU threads free" in place(Needs(cpus=1), [view("w", cpus=8, lanes_running=0)]).reason
    with pytest.raises(ValueError):
        Needs.from_dict({"cpus": 0})
    with pytest.raises(ValueError):
        Needs.from_dict({"cpus": "4"})


def test_cpus_reach_the_lane_payload(worker, monkeypatch):
    payloads = []
    real = remote.run

    def spy(host, argv, stdin=None, timeout=30):
        if argv[1:2] == ["start"]:
            payloads.append(stdin)
            return subprocess.CompletedProcess(argv, 1, b"", b"stop here")
        return real(host, argv, stdin=stdin, timeout=timeout)

    monkeypatch.setattr(remote, "run", spy)
    with pytest.raises(lanes.HandoffError) as e:
        lanes.dispatch(config.load(), {"command": "make", "repo": str(worker), "needs": {"cpus": 6}}, "w1", "", "c1")
    assert e.value.started is False and lanes.all_leases() == []
    cmd = tarfile.open(fileobj=io.BytesIO(payloads[0])).extractfile("cmd.sh").read().decode()
    assert cmd == "export FLEET_CPUS=6\nmake\n"


# ---------- 4. SSH reuse and one call per poll ----------

def test_ssh_config_reuses_connections():
    text = mesh.render_config({"w": {"hostname": "fleet-w", "ip": "100.64.0.9", "user": "u"}}, "~/.ssh/k")
    assert "  ControlMaster auto\n" in text and "  ControlPersist 10m\n" in text
    assert f"  ControlPath {mesh.CONTROL_PATH}\n" in text and "%C" in mesh.CONTROL_PATH
    # %C is 40 hex chars; ssh adds up to 17 while creating the socket. A 24-character user name still fits.
    longest = f"/Users/{'u' * 24}" + mesh.CONTROL_PATH[1:].replace("%C", "f" * 40) + ".XXXXXXXXXXXXXXXX"
    assert len(longest) < mesh.SOCKET_MAX


@needs_tmux
def test_wait_polls_once_per_round_and_emits_each_event_once(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    calls = []
    real_run, real_script = remote.run, remote.run_script
    monkeypatch.setattr(remote, "run", lambda h, argv, **k: calls.append(argv[1]) or real_run(h, argv, **k))
    monkeypatch.setattr(remote, "run_script", lambda h, s, **k: calls.append("script") or real_script(h, s, **k))
    assert _exec("--host", "w1", "--id", "ev0", "--keep", "--", "echo one; sleep 1; echo two") == 0
    assert capsys.readouterr().out == "one\ntwo\n"
    # Each poll is one script (status + new output); nothing reconciles every lane of every host.
    assert "status" not in calls and calls.count("script") >= 3

    # A watcher reconciling all lanes at the same time, as `fleet watch` does in the background.
    stop = threading.Event()

    def watcher():
        while not stop.is_set():
            lanes.reconcile(config.load())
            time.sleep(0.02)

    t = threading.Thread(target=watcher)
    t.start()
    try:
        assert _exec("--host", "w1", "--id", "ev1", "--keep", "--", "echo one; sleep 1; echo two") == 0
    finally:
        stop.set()
        t.join()
    assert capsys.readouterr().out == "one\ntwo\n"
    types = [e["type"] for e in events.tail(500) if e["lane"]["id"] == "ev1"]
    assert types.count("lane.done") == 1 and types.count("lane.running") == 1 and types.count("lane.dispatched") == 1


# ---------- 5. lane shell rules ----------

def test_local_and_lane_preludes_match():
    lane = (ROOT / "worker" / "lane").read_text()
    m = re.search(r"^PRELUDE='(.*)'$", lane, re.M)
    assert m and m.group(1) == wait.SHELL_PRELUDE


@needs_tmux
def test_lane_word_splits_like_sh_and_prefers_local_bin(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    bin_dir = _fake_home(worker) / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    cmd = 'x="a b"; for i in $x; do echo "[$i]"; done; echo "cpus=$FLEET_CPUS"; echo "${PATH%%:*}"'
    assert _exec("--host", "w1", "--id", "sh1", "--cpus", "3", "--", cmd) == 0
    assert capsys.readouterr().out.splitlines() == ["[a]", "[b]", "cpus=3", str(bin_dir)]


def test_local_fallback_word_splits_like_sh(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    job = {"repo": str(worker), "command": 'x="a b"; for i in $x; do echo "[$i]"; done', "needs": {}}
    assert wait.run_local(job, out=sys.stdout) == 0
    assert capsys.readouterr().out == "[a]\n[b]\n"


def test_cached_probe_json_is_written_atomically(worker):
    probe.probe_all(config.load())
    assert json.loads(config.PROBE.read_text())["hosts"][0]["name"] == "w1"
    assert not list(config.PROBE.parent.glob(".probe.*.tmp"))


def test_two_threads_saving_one_lane_log_do_not_take_each_others_temp_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LANE_LOGS", tmp_path)
    both_written, real = threading.Barrier(2, timeout=10), Path.replace
    monkeypatch.setattr(Path, "replace", lambda self, to: both_written.wait() is None or real(self, to))
    failed = []

    def save():
        try:
            logs.save_lane_log("x", b"whole\n")
        except OSError as e:
            failed.append(e)

    threads = [threading.Thread(target=save) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert failed == [] and (tmp_path / "x.log").read_bytes() == b"whole\n"
