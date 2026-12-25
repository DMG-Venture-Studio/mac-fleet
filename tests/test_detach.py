"""`fleet exec --detach` and `fleet wait`: handles, the local run on a snapshot, every wait rule."""

import fcntl
import itertools
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleet_lib import cli, config, detach, exec_, lanes, logs, remote
import reap
from test_exec import git
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


def _detach(*argv, capsys):
    capsys.readouterr()
    rc = cli.main(["exec", "--detach", "-q", "--interval", "0.2", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def _wait(*argv, capsys):
    capsys.readouterr()
    rc = cli.main(["wait", "--interval", "0.2", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


@pytest.fixture
def nowhere(worker, monkeypatch):  # noqa: F811
    """No worker at all: a detached job must run here."""
    from fleet_lib import mesh, probe
    mesh.save_known({})
    monkeypatch.setattr(probe, "cached", lambda *a, **k: [])  # another test's probe file must not place it
    monkeypatch.chdir(worker)
    return worker


@needs_tmux
def test_detach_prints_only_the_handle_and_wait_returns_output_and_code(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    rc, out, err = _detach("--host", "w1", "--id", "d1", "--", "echo hi; exit 3", capsys=capsys)
    assert (rc, out) == (0, "d1\n")
    rc, out, err = _wait("d1", capsys=capsys)
    assert (rc, out) == (3, "hi\n") and "fleet: d1 failed rc=3" in err
    # asked again, with the worker's lane directory gone: the same output and code
    shutil.rmtree(config.HOSTS, ignore_errors=True)
    rc2, out2, _ = _wait("d1", capsys=capsys)
    assert (rc2, out2) == (3, "hi\n")


@needs_tmux
def test_wait_any_returns_in_finishing_order_and_names_unknown_handles(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    go = worker.parent / "go-slow"  # slow ends only when released, however long the first wait takes
    for h, cmd in (("slow", reap.hold(go, 0.05) + "echo slow"), ("fast", "echo fast; exit 5")):
        assert _detach("--host", "w1", "--id", h, "--", cmd, capsys=capsys)[0] == 0
    rc, out, err = _wait("--any", "nope", "slow", "fast", capsys=capsys)
    assert (rc, out) == (5, "fast\n") and "unknown handle nope" in err
    assert "FLEET-ERROR" not in err
    go.touch()
    rc, out, err = _wait("--any", "slow", capsys=capsys)
    assert (rc, out) == (0, "slow\n")


def test_a_held_job_ends_by_itself_when_its_go_file_folder_is_gone(nowhere, tmp_path, capsys):
    """A test that dies before releasing its job (killed, or failed early) leaves no job looping."""
    folder = tmp_path / "gone"
    folder.mkdir()
    rc, out, err = _detach("--id", "orphan", "--", reap.hold(folder / "go") + "echo ended", capsys=capsys)
    assert rc == 0, err
    folder.rmdir()
    assert _wait("--timeout", "20s", "orphan", capsys=capsys)[:2] == (0, "ended\n")


def test_the_suite_end_reaper_stops_a_detached_job_left_running_here(nowhere, capsys):
    if reap.running() is None:
        pytest.skip("this sandbox cannot list processes; held jobs end by themselves")
    go = nowhere.parent / "go-never"  # never created: only the reaper or the hold limit ends it
    rc, out, err = _detach("--id", "leaked", "--", reap.hold(go, 0.05), capsys=capsys)
    assert (rc, detach.record("leaked")["kind"]) == (0, "local"), err
    assert reap.running(), "the job should be running before the reaper"
    reap.reap()
    end = time.time() + 10
    while reap.running() and time.time() < end:
        time.sleep(0.05)
    assert reap.running() == []


def test_the_reaper_also_stops_a_process_that_starts_just_after_its_first_kill(monkeypatch):
    if reap.running() is None:
        pytest.skip("this sandbox cannot list processes; held jobs end by themselves")
    run, late = subprocess.run, []

    def kill_then_start(argv, **kw):
        done = run(argv, **kw)
        if argv[0] == "pkill" and not late:
            late.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)",
                                          reap.detached_root() + "late"]))
        return done

    monkeypatch.setattr(reap.subprocess, "run", kill_then_start)
    try:
        reap.reap()
        assert late[0].wait(10) == -signal.SIGKILL
    finally:
        for p in late:
            p.kill()


def test_every_job_a_test_holds_on_a_file_uses_the_self_ending_hold():
    raw_wait = "while [ ! " + "-e"  # built in two parts so this line is not itself a match
    raw = [f"{p.name}:{n}" for p in Path(__file__).parent.glob("test_*.py")
           for n, line in enumerate(p.read_text().splitlines(), 1) if raw_wait in line]
    assert raw == [], f"use reap.hold() so the job ends by itself: {raw}"


def test_only_unknown_handles_is_125(worker, capsys):  # noqa: F811
    rc, out, err = _wait("nope", capsys=capsys)
    assert rc == 125 and "fleet: FLEET-ERROR 125 dispatch_error: unknown handle nope" in err and out == ""


@pytest.mark.parametrize("bad", ["", "../x", "a b", "a;b", ".", "..", "$(x)", "a\n"])
def test_made_up_handles_are_refused(worker, bad, capsys):  # noqa: F811
    rc, _, err = _wait(bad, capsys=capsys)
    assert rc == 125 and "unknown handle" in err


@needs_tmux
def test_a_run_lane_is_not_a_handle(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    assert cli.main(["exec", "-q", "--host", "w1", "--id", "plain", "--", "true"]) == 0
    assert detach.record("plain") is None
    rc, _, err = _wait("plain", capsys=capsys)
    assert rc == 125


@needs_tmux
def test_duplicate_handle_counts_once(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    _detach("--host", "w1", "--id", "dup", "--", "echo once", capsys=capsys)
    rc, out, _ = _wait("dup", "dup", capsys=capsys)
    assert (rc, out) == (0, "once\n")
    rc, out, _ = _wait("--any", "dup", "dup", capsys=capsys)
    assert (rc, out) == (0, "once\n")


@needs_tmux
def test_wait_without_any_gathers_all_and_exits_with_first_failure(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    _detach("--host", "w1", "--id", "g1", "--", "echo a", capsys=capsys)
    _detach("--host", "w1", "--id", "g2", "--", "echo b; exit 4", capsys=capsys)
    rc, out, err = _wait("g1", "g2", capsys=capsys)
    assert rc == 4 and out == "a\nb\n" and "g1 done rc=0" in err and "g2 failed rc=4" in err


@needs_tmux
def test_timeout_is_124_and_leaves_the_job_running(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    _detach("--host", "w1", "--id", "t1", "--", "sleep 20; echo done", capsys=capsys)
    rc, out, err = _wait("--timeout", "1", "t1", capsys=capsys)
    assert rc == 124 and "FLEET-ERROR 124" in err
    assert lanes.get("t1")["state"] in lanes.ACTIVE
    cli.main(["stop", "t1"])


@needs_tmux
def test_a_lost_lane_ends_with_122_and_counts_first(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    _detach("--host", "w1", "--id", "l1", "--", "sleep 30", capsys=capsys)
    time.sleep(1)
    subprocess.run(["tmux", "kill-server"], capture_output=True)
    shutil.rmtree(config.HOSTS / "w1" / ".fleet" / "lanes", ignore_errors=True)
    rc, _, err = _wait("--any", "l1", capsys=capsys)
    assert rc == 122 and "FLEET-ERROR 122 lost: lane l1 lost on w1" in err


@pytest.mark.parametrize("flag", [["--pull"], ["--timeout", "5s"]])
def test_detach_refuses_what_needs_a_waiter(worker, flag, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(worker)
    assert cli.main(["exec", "--detach", *flag, "--", "true"]) != 0
    assert "--detach can't be used with" in capsys.readouterr().err


def test_detach_remote_only_without_workers_is_120(nowhere, capsys):
    rc, out, err = _detach("--remote-only", "--", "true", capsys=capsys)
    assert rc == 120 and out == ""


# ---------- no worker: runs here, on the snapshot ----------

def _wait_local(h, capsys):
    return _wait(h, capsys=capsys)


def test_local_detach_runs_the_snapshot_not_the_live_tree(nowhere, capsys):
    repo = nowhere
    (repo / ".gitattributes").write_text("secret.txt export-ignore\n")
    (repo / "secret.txt").write_text("present\n")
    (repo / "a.txt").write_text("at detach\n")
    git(repo, "add", ".gitattributes")
    rc, out, err = _detach("--id", "loc", "--", "sleep 1; cat a.txt secret.txt; exit 3", capsys=capsys)
    assert rc == 0 and out == "loc\n"
    assert detach._local_state("loc") is None  # the handle came back while the job still ran
    assert "running here instead" in err
    (repo / "a.txt").write_text("edited after\n")  # the live tree moves on; the job must not see it
    rc, out, err = _wait("--any", "loc", capsys=capsys)
    assert rc == 3 and out == "at detach\npresent\n" and "loc failed rc=3" in err
    assert not (config.STATE / "detached" / "loc" / detach.TREE).exists()
    assert _wait("loc", capsys=capsys)[:2] == (3, "at detach\npresent\n")


def test_local_job_runs_lane_pre_first(nowhere, capsys):
    repo = nowhere
    (repo / ".fleet").mkdir()
    (repo / ".fleet" / "lane-pre.sh").write_text("echo pre-ran\n")
    _detach("--id", "pre", "--", "echo cmd", capsys=capsys)
    assert _wait("pre", capsys=capsys)[:2] == (0, "pre-ran\ncmd\n")


def test_local_job_outlives_its_caller_and_is_lost_if_killed(nowhere, capsys):
    import os
    import signal
    _detach("--id", "kill", "--", "sleep 30", capsys=capsys)
    d = config.STATE / "detached" / "kill"
    assert detach._local_state("kill") is None
    out = subprocess.run(["pgrep", "-f", str(d)], capture_output=True, text=True).stdout.split()
    assert out
    for pid in out:
        with __import__("contextlib").suppress(ProcessLookupError):
            os.killpg(os.getpgid(int(pid)), signal.SIGKILL)
    time.sleep(0.5)
    rc, _, err = _wait("--any", "kill", capsys=capsys)
    assert rc == 122 and "FLEET-ERROR 122 lost" in err


def test_a_handle_in_use_is_refused(nowhere, capsys):
    _detach("--id", "same", "--", "true", capsys=capsys)
    rc, _, err = _detach("--id", "same", "--", "true", capsys=capsys)
    assert rc == 125 and "already in use" in err
    assert _wait("same", capsys=capsys)[0] == 0


def test_detach_json(nowhere, capsys):
    capsys.readouterr()
    assert cli.main(["exec", "--detach", "-q", "--json", "--id", "js", "--", "true"]) == 0
    assert json.loads(capsys.readouterr().out)["handle"] == "js"
    _wait("js", capsys=capsys)


@needs_tmux
@pytest.mark.parametrize("n", [99_999, 100_001, 250_000])
@pytest.mark.parametrize("via", ["fetched by wait", "copy kept when the lane ended"])
def test_wait_hands_back_every_line_of_a_worker_job(worker, monkeypatch, capsys, n, via):  # noqa: F811
    """However long the output, and whether `fleet wait` fetches it or reads the copy kept when the lane
    ended (its worker directory gone since), every line comes back, first to last."""
    from test_offload import _wait as wait_lane
    monkeypatch.chdir(worker)
    h = f"long{n}{'c' if via.startswith('copy') else 'w'}"
    assert _detach("--host", "w1", "--id", h, "--", f"seq 1 {n}", capsys=capsys)[0] == 0
    if via.startswith("copy"):
        wait_lane(config.load(), h, lanes.TERMINAL, timeout=60)
        shutil.rmtree(worker.parent / "hosts" / "w1" / ".fleet" / "lanes" / h)
    rc, out, err = _wait(h, capsys=capsys)
    assert rc == 0, err
    assert out == "".join(f"{i}\n" for i in range(1, n + 1))


def _ended_at(h):
    """The sub-second end of a job that has ended, its end recorded and (here) its lock let go."""
    from test_offload import _wait as wait_lane
    if detach.record(h)["kind"] == "local":
        from test_red_delta2_any_order_exit_tail import _ended
        return _ended(h)
    return detach.ended_at(wait_lane(config.load(), h, lanes.TERMINAL, timeout=30))


def _same_whole_second(h):
    """Leave only `ended` equal, the whole-second end, as two jobs ending in one second are recorded."""
    if detach.record(h)["kind"] == "local":
        p = config.STATE / "detached" / h / "rc"
        p.write_text(json.dumps({**json.loads(p.read_text()), "ended": "2026-01-01T00:00:00Z"}))
    else:
        lanes.save({**lanes.get(h), "ended": "2026-01-01T00:00:00Z"})


@pytest.mark.parametrize("kind", ["here", "on a worker"])
@pytest.mark.parametrize("typed", ["later finisher first", "earlier finisher first"])
def test_wait_any_hands_back_the_earliest_finisher_even_within_one_second(worker, monkeypatch, capsys, kind, typed):  # noqa: F811
    """Both jobs ended before `fleet wait --any` is called, with the same whole-second end: the one that
    ended first still comes back first, whichever way the handles are typed and wherever the jobs ran."""
    if kind == "here":
        from fleet_lib import mesh, probe
        mesh.save_known({})
        monkeypatch.setattr(probe, "cached", lambda *a, **k: [])
        where = ()
    else:
        if not shutil.which("tmux"):
            pytest.skip("tmux not installed")
        where = ("--host", "w1")
    monkeypatch.chdir(worker)
    tag = f"{'h' if kind == 'here' else 'w'}{'l' if typed.startswith('later') else 'e'}-{time.time_ns()}"
    fast, slow = f"fast{tag}", f"slow{tag}"
    gos = {h: worker.parent / f"go-{h}" for h in (fast, slow)}
    for h in (fast, slow):
        hold = reap.hold(gos[h])
        assert _detach(*where, "--id", h, "--", hold + f"echo {h[:4]}", capsys=capsys)[0] == 0
    gos[fast].touch()
    first = _ended_at(fast)
    gos[slow].touch()
    second = _ended_at(slow)
    assert first < second
    _same_whole_second(fast)
    _same_whole_second(slow)
    order = (slow, fast) if typed.startswith("later") else (fast, slow)
    rc, out, err = _wait("--any", *order, capsys=capsys)
    assert out == "fast\n", err
    assert _wait(slow, capsys=capsys)[1] == "slow\n"


def _scripted_wait(monkeypatch, capsys, ends: dict[str, float], any_: bool):
    """wait_main against jobs that end at set points of a clock each poll moves on by one."""
    clock = [0.0]

    def poll(cfg, h, rec):
        clock[0] += 1
        return {"ended_at": ends[h]} if ends[h] <= clock[0] else None

    def finish(cfg, h, rec, note):
        return {"state": "done", "exit": 0, "rc": 0, "host": "w1", "fleet_error": False}, f"{h}\n".encode()

    monkeypatch.setattr(detach, "record", lambda h: {"kind": "lane"})
    monkeypatch.setattr(detach, "_poll_once", poll)
    monkeypatch.setattr(detach, "_finish", finish)
    monkeypatch.setattr(detach.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    capsys.readouterr()
    rc = detach.wait_main(list(ends), any_=any_, interval=1.0)
    return rc, capsys.readouterr().out.split()


@pytest.mark.parametrize("any_", [True, False])
@pytest.mark.parametrize("times", list(itertools.permutations([0.5, 1.5, 2.5, 3.5, 4.5, 5.5], 3)))
def test_wait_hands_back_jobs_in_finishing_order_whichever_poll_they_end_during(monkeypatch, capsys, times, any_):
    """Every way three jobs can end during the polls of one another, typed in one order: `--any` hands back
    the earliest finisher and a plain wait hands back all of them, in the order they ended."""
    ends = dict(zip("abc", times))
    first_to_last = sorted(ends, key=ends.__getitem__)
    rc, out = _scripted_wait(monkeypatch, capsys, ends, any_)
    assert out == (first_to_last[:1] if any_ else first_to_last)


def test_fleet_stop_ends_a_local_job_and_its_children_with_143(nowhere, capsys):
    import os
    import signal
    _detach("--id", "stp", "--", "sleep 300 & echo $! > child.pid; wait", capsys=capsys)
    end = time.time() + 20
    while time.time() < end and not (detach.record("stp") or {}).get("wrapper_pid"):
        time.sleep(0.1)
    tree = config.STATE / "detached" / "stp" / detach.TREE
    pid_file = tree / "child.pid"

    def written() -> str:
        try:
            return pid_file.read_text().strip()  # empty while the shell is still writing it
        except OSError:
            return ""

    while time.time() < end and not written():
        time.sleep(0.1)
    log = config.STATE / "detached" / "stp" / "log"
    assert written(), f"the job never wrote child.pid in its tree; log: {log.read_text() if log.exists() else '-'}"
    child = int(written())
    assert cli.main(["stop", "stp"]) == 0
    rc, out, err = _wait("stp", capsys=capsys)
    assert rc == 143
    time.sleep(0.3)
    with pytest.raises(OSError):
        os.kill(child, signal.SIGKILL if False else 0)


# ---------- a stop during the hand-off ----------

def _place_in_process(monkeypatch, handle, command, host):
    """Run a waiting job's placer in this process, so a test can raise a stop at one exact step of the hand-off."""
    job = exec_.build_job(command)
    sha, _ = exec_.snapshot(job["repo"], "test")
    job["ref"], job["exec"] = sha, {"command": job["exec_command"], "snapshot": sha}
    with monkeypatch.context() as m:  # no placer process of its own; the pid is one nothing has
        m.setattr(detach, "subprocess", SimpleNamespace(run=subprocess.run, DEVNULL=subprocess.DEVNULL,
                                                        Popen=lambda *a, **k: SimpleNamespace(pid=99_999_999)))
        detach.start_waiting(handle, job, False, 30, False, 0.1)
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: SimpleNamespace(host=host, reason="test", rejected_kinds={}))
    d = config.STATE / "detached" / handle
    handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    try:
        with open(d / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            detach.placer(str(d), lock.fileno())
    finally:
        for s in handlers:
            signal.signal(s, signal.SIG_IGN)  # drops one still pending, before it can end pytest
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        for s, h in handlers.items():
            signal.signal(s, h)


def _stop_self():
    os.kill(os.getpid(), signal.SIGTERM)


def _no_session(handle):
    return subprocess.run(["tmux", "has-session", "-t", f"lane-{handle}"], capture_output=True).returncode != 0


@needs_tmux
def test_a_stop_between_the_workers_start_and_the_saved_lease_stops_the_lane(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    saved = lanes._save_started
    monkeypatch.setattr(lanes, "_save_started", lambda *a, **k: (_stop_self(), saved(*a, **k))[1])
    _place_in_process(monkeypatch, "hs1", ["sleep", "60"], "w1")
    rc, _, err = _wait("hs1", capsys=capsys)
    assert rc == 121 and "FLEET-ERROR 121 stopped" in err
    assert lanes.get("hs1")["outcome"] == "stopped" and _no_session("hs1")


@needs_tmux
@pytest.mark.parametrize("reached", [True, False], ids=["it had reached the worker", "it never arrived"])
def test_a_stop_during_a_start_that_then_times_out_leaves_no_lane(worker, monkeypatch, capsys, reached):
    monkeypatch.chdir(worker)
    run = remote.run

    def timing_out_start(host, argv, *a, **k):
        if argv[1:2] != ["start"]:
            return run(host, argv, *a, **k)
        if reached:
            run(host, argv, *a, **k)
        _stop_self()
        raise subprocess.TimeoutExpired(argv, 30)

    monkeypatch.setattr(remote, "run", timing_out_start)
    handle = f"ht{int(reached)}"
    _place_in_process(monkeypatch, handle, ["sleep", "60"], "w1")
    rc, _, err = _wait(handle, capsys=capsys)
    assert rc == 121 and "FLEET-ERROR 121 stopped" in err
    assert not [x for x in lanes.all_leases() if x["id"] == handle and x["state"] in lanes.ACTIVE]
    assert _no_session(handle)


@needs_tmux
def test_a_stop_during_the_hand_off_to_a_silent_worker_leaves_a_handle_a_second_stop_works_on(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    saved, stop = lanes._save_started, lanes.stop
    monkeypatch.setattr(lanes, "_save_started", lambda *a, **k: (_stop_self(), saved(*a, **k))[1])

    def silent(cfg, lane_id):
        raise lanes.LaneError("w1: no answer")

    monkeypatch.setattr(lanes, "stop", silent)
    _place_in_process(monkeypatch, "hu1", ["sleep", "60"], "w1")
    assert detach.record("hu1")["kind"] == "lane" and lanes.get("hu1")["state"] in lanes.ACTIVE
    monkeypatch.setattr(lanes, "stop", stop)
    assert cli.main(["stop", "hu1"]) == 0
    assert _wait("hu1", capsys=capsys)[0] == 121 and _no_session("hu1")


def _nothing_left_here():
    end = time.time() + 10
    while reap.running() and time.time() < end:
        time.sleep(0.05)
    assert not reap.running()  # None where processes can't be listed


def test_a_stop_during_the_hand_off_to_this_mac_ends_the_job(nowhere, monkeypatch, capsys):
    start = detach.start_local
    monkeypatch.setattr(detach, "start_local", lambda *a, **k: (_stop_self(), start(*a, **k))[1])
    _place_in_process(monkeypatch, "hl1", ["sleep", "300"], "local")
    assert _wait("--timeout", "60s", "hl1", capsys=capsys)[0] == 143
    _nothing_left_here()


def test_a_stop_on_a_local_record_waits_for_its_wrappers_pid(nowhere, monkeypatch, capsys):
    spawn, timers = detach._spawn_wrapper, []

    def late(d, fd):
        held = os.dup(fd)
        timers.append(threading.Timer(1.0, lambda: (spawn(d, held), os.close(held))))
        timers[-1].start()

    monkeypatch.setattr(detach, "_spawn_wrapper", late)
    assert _detach("--id", "hw1", "--", "sleep 300", capsys=capsys)[0] == 0
    assert detach.record("hw1")["kind"] == "local" and not detach.record("hw1").get("wrapper_pid")
    assert cli.main(["stop", "hw1"]) == 0
    assert capsys.readouterr().out == "hw1: stopping\n"
    timers[0].join()
    assert _wait("--timeout", "60s", "hw1", capsys=capsys)[0] == 143
    _nothing_left_here()


# ---------- a saved log is never emptied or lost ----------
# Lane ids here start with "lf-", which no other test uses: saved logs are shared by the whole session.

def _lane_dir(worker, h):
    return worker.parent / "hosts" / "w1" / ".fleet" / "lanes" / h


def _worker_status(h, state):
    """The worker's own `lane status` once it says `state`. No lease here is moved on."""
    end = time.time() + 30
    while time.time() < end:
        text = remote.run("w1", [config.LANE_BIN, "status", h]).stdout.decode()
        if text.split("\t")[1:2] == [state]:
            return text
        time.sleep(0.05)
    raise AssertionError(f"{h} never became {state}: {text!r}")


def _start(worker, monkeypatch, capsys, h, cmd):
    monkeypatch.chdir(worker)
    rc, _, err = _detach("--host", "w1", "--id", h, "--", cmd, capsys=capsys)
    assert rc == 0, err


def _no_answer(monkeypatch):
    monkeypatch.setattr(lanes, "fetch_log", lambda lease: None)


@needs_tmux
def test_a_late_second_reconcile_leaves_the_saved_output_whole(worker, monkeypatch, capsys):
    """A second process asked the worker before the lane was cleaned and fetches the log only after."""
    h = "lf-late"
    _start(worker, monkeypatch, capsys, h, "echo short")
    seen, status = lanes.get(h), _worker_status(h, "done")
    assert _wait(h, capsys=capsys)[:2] == (0, "short\n")
    assert not _lane_dir(worker, h).exists()
    lanes.apply_status(config.load(), "w1", [seen], status)
    assert _wait(h, capsys=capsys)[:2] == (0, "short\n")


@needs_tmux
def test_output_is_kept_when_only_the_process_that_did_not_move_the_lane_fetched_it(worker, monkeypatch, capsys):
    h = "lf-mover"
    _start(worker, monkeypatch, capsys, h, "echo held")
    seen, status = lanes.get(h), _worker_status(h, "done")
    fetched, moved, real = threading.Event(), threading.Event(), lanes.fetch_log

    def fetch(lease):
        if threading.current_thread() is not late:
            return None  # the mover gets no answer
        data = real(lease)
        fetched.set()
        assert moved.wait(20)
        return data

    monkeypatch.setattr(lanes, "fetch_log", fetch)
    late = threading.Thread(target=lanes.apply_status, args=(config.load(), "w1", [dict(seen)], status))
    late.start()
    assert fetched.wait(20)
    lanes.apply_status(config.load(), "w1", [dict(seen)], status)
    moved.set()
    late.join(20)
    assert logs.lane_log_path(h).read_bytes() == b"held\n"
    assert not list(config.LANE_LOGS.glob(f".{h}.log.*"))


@needs_tmux
def test_what_a_job_prints_while_fleet_stop_ends_it_is_saved(worker, monkeypatch, capsys):
    """Another process saw the lane stopped, and saved its log, before the job had printed its last line."""
    h = "lf-stop"
    go = worker.parent / "go-never-stop"
    (worker / ".fleet").mkdir()
    (worker / ".fleet" / "lane-post.sh").write_text("echo last\n")  # the teardown prints during the stop
    _start(worker, monkeypatch, capsys, h, "echo first; " + reap.hold(go, 0.05))
    end = time.time() + 30
    log = _lane_dir(worker, h) / "log"
    while not (log.exists() and "first" in log.read_text()):
        assert time.time() < end, "the job never started"
        time.sleep(0.05)
    row = _worker_status(h, "running").split("\t")
    row[1] = "stopped"
    lanes.apply_status(config.load(), "w1", [lanes.get(h)], "\t".join(row))
    assert logs.lane_log_path(h).read_text() == "first\n"
    lanes.stop(config.load(), h)
    assert "last" in logs.lane_log_path(h).read_text()


def _ended_with_no_saved_output(monkeypatch, h):
    status = _worker_status(h, "done")
    with monkeypatch.context() as m:
        _no_answer(m)
        lanes.apply_status(config.load(), "w1", [lanes.get(h)], status)
    assert not logs.lane_log_path(h).exists()


@needs_tmux
def test_two_waits_at_once_on_a_lane_with_no_saved_output_both_get_it(worker, monkeypatch, capsys):
    h = "lf-two"
    _start(worker, monkeypatch, capsys, h, "echo both")
    _ended_with_no_saved_output(monkeypatch, h)
    second_at_the_lock, fetches, real, real_lock = threading.Event(), [], lanes.fetch_log, detach._tidy_lock
    entries = []

    def tidy_lock(handle):
        entries.append(handle)
        if len(entries) == 2:
            second_at_the_lock.set()
        return real_lock(handle)

    def fetch(lease):
        fetches.append(lease["id"])
        assert second_at_the_lock.wait(20), "the other wait never asked for the lock"
        return real(lease)

    monkeypatch.setattr(detach, "_tidy_lock", tidy_lock)
    monkeypatch.setattr(lanes, "fetch_log", fetch)
    capsys.readouterr()
    codes = []
    waits = [threading.Thread(target=lambda: codes.append(cli.main(["wait", h]))) for _ in range(2)]
    for t in waits:
        t.start()
    for t in waits:
        t.join(40)
    assert (codes, capsys.readouterr().out, fetches) == ([0, 0], "both\nboth\n", [h])


@needs_tmux
def test_a_failed_fetch_keeps_the_lane_and_the_next_wait_hands_the_output_back(worker, monkeypatch, capsys):
    h = "lf-keep"
    _start(worker, monkeypatch, capsys, h, "echo kept")
    with monkeypatch.context() as m:
        _no_answer(m)
        rc, out, err = _wait(h, capsys=capsys)
    assert (rc, out) == (0, "") and f"could not fetch the output of {h}" in err
    assert _lane_dir(worker, h).exists()
    assert _wait(h, capsys=capsys)[:2] == (0, "kept\n")
    assert not _lane_dir(worker, h).exists()


@needs_tmux
def test_output_lost_with_its_lane_is_said_to_be_gone(worker, monkeypatch, capsys):
    h = "lf-gone"
    _start(worker, monkeypatch, capsys, h, "echo unseen")
    with monkeypatch.context() as m:
        _no_answer(m)
        _wait(h, capsys=capsys)
    shutil.rmtree(_lane_dir(worker, h))
    rc, out, err = _wait(h, capsys=capsys)
    assert (rc, out) == (0, "") and f"the output of {h} is gone" in err and "clean" not in err
    assert not logs.lane_log_path(h).exists()


@needs_tmux
def test_collect_clean_saves_the_output_first(worker, monkeypatch, capsys):
    h = "lf-collect"
    _start(worker, monkeypatch, capsys, h, "echo mine")
    _ended_with_no_saved_output(monkeypatch, h)
    with monkeypatch.context() as m:
        _no_answer(m)
        assert cli.main(["collect", h, "--clean"]) == 1
    assert f"fleet collect {h} --clean" in capsys.readouterr().err
    assert lanes.get(h)["state"] == "done" and _lane_dir(worker, h).exists()
    assert cli.main(["collect", h, "--clean"]) == 0
    assert logs.lane_log_path(h).read_bytes() == b"mine\n" and not _lane_dir(worker, h).exists()


@needs_tmux
def test_a_log_over_4_mb_comes_back_whole(worker, monkeypatch, capsys):
    h = "lf-big"
    _start(worker, monkeypatch, capsys, h, "head -c 5000000 /dev/zero | tr '\\0' a; echo end")
    rc, out, err = _wait(h, capsys=capsys)
    assert rc == 0 and out == "a" * 5_000_000 + "end\n", err


@needs_tmux
@pytest.mark.parametrize("how", ["printed nothing", "has no log file"])
def test_a_job_with_no_output_is_still_cleaned(worker, monkeypatch, capsys, how):
    h = f"lf-empty-{how.split()[0]}"
    _start(worker, monkeypatch, capsys, h, "true")
    _worker_status(h, "done")
    if how == "has no log file":  # as a lane stopped before its command began is left
        (_lane_dir(worker, h) / "log").unlink(missing_ok=True)
    rc, out, err = _wait(h, capsys=capsys)
    assert (rc, out) == (0, "") and "could not" not in err and "gone" not in err
    assert not _lane_dir(worker, h).exists() and logs.lane_log_path(h).read_bytes() == b""
    assert _wait(h, capsys=capsys)[:2] == (0, "")
