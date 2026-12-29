"""Fair test placement: rejection kinds, waiting, running here, fair share."""

import pytest

from fleet_lib.place import REJECT_KINDS, Needs, place


def view(name="w", **kw):
    v = {
        "name": name, "provisioned": True, "reachable": True, "lane_runner": True, "arch": "x86_64",
        "on_ac": True, "docker": True, "tools": {"git": True}, "lanes_capacity": 8, "lanes_running": 0,
        "mem_total_gb": 64, "mem_free_pct": 60, "load1": 1.0, "cpus": 8, "cpu_speed_limit": 100,
        "repos": [], "link": {"class": "lan", "ms": 1.0},
    }
    v.update(kw)
    return v


KIND_CASES = [
    ("not provisioned", dict(provisioned=False), {}, "misfit"),
    ("unreachable", dict(reachable=False, error="timeout"), {}, "unreachable"),
    ("no lane runner", dict(lane_runner=False), {}, "misfit"),
    ("wrong arch", dict(arch="arm64"), dict(arch="x86_64"), "misfit"),
    ("battery", dict(on_ac=False), {}, "misfit"),
    ("no docker", dict(docker=False), dict(docker=True), "misfit"),
    ("missing tool", dict(tools={"git": True}), dict(tools=["claude"]), "misfit"),
    ("old runner", dict(lane_features=[]), dict(scoped_secrets=True), "misfit"),
    ("unreadable secret", dict(secrets={"A": False}), dict(secrets=["A"]), "misfit"),
    ("unchecked secret", dict(secrets={}), dict(secrets=["A"]), "stale_probe"),
    ("zero lane capacity", dict(lanes_capacity=0), {}, "misfit"),
    ("job over threads", dict(), dict(cpus=16), "misfit"),
    ("job over total RAM", dict(), dict(ram_gb=128), "misfit"),
    ("no free lanes", dict(lanes_running=8), {}, "capacity"),
    ("threads busy", dict(lanes_running=7), dict(cpus=4), "capacity"),
    ("RAM busy", dict(mem_free_pct=5), dict(ram_gb=8), "capacity"),
    ("relayed heavy", dict(link={"class": "relay"}), dict(data="heavy"), "capacity"),
]


@pytest.mark.parametrize("label,vkw,nkw,kind", KIND_CASES, ids=[c[0] for c in KIND_CASES])
def test_each_reject_branch_has_its_kind(label, vkw, nkw, kind):
    d = place(Needs(**nkw), [view(**vkw)])
    assert d.host is None
    assert d.rejected_kinds == {"w": kind}
    assert kind in REJECT_KINDS and d.rejected["w"]


# ---------- fair share, on its own ----------

import json
import os
import shutil
import subprocess
import sys
import time

from fleet_lib import cli, config, fairshare, lanes, probe, testrun, wait, waitroom
from fleet_lib.place import Decision
from timing import within
from test_fleet_test import RUNNER, SUITE, _test, needs_tmux, suite, worker  # noqa: F401  (fixtures)
from test_offload import ROOT


def test_max_min_keeps_what_a_small_run_wants_and_splits_the_rest():
    assert fairshare.max_min({"a": 1, "b": 20}, 10) == {"a": 1, "b": 9}
    assert fairshare.max_min({"a": 20, "b": 20, "c": 20}, 9) == {"a": 3, "b": 3, "c": 3}
    assert fairshare.max_min({"a": 2, "b": 3, "c": 20}, 10) == {"a": 2, "b": 3, "c": 5}


def _rec(run, state="placing", shards=None):
    return {"run": run, "pid": os.getpid(), "state": state, **({"shards": shards} if shards else {})}


def test_shares_never_count_local_runs_and_an_unplanned_run_wants_an_equal_split():
    assert fairshare.share_shards([_rec("me")], "me", 8) == 8
    assert fairshare.share_shards([_rec("me"), _rec("o", "local", 99)], "me", 8) == 8
    assert fairshare.share_shards([_rec("me"), _rec("o")], "me", 8) == 4
    assert fairshare.share_shards([_rec("me", shards=16), _rec("o")], "me", 8) == 4


def test_a_one_shard_run_planned_first_leaves_the_full_run_all_but_that_shard():
    recs = [_rec("small", shards=1), _rec("full")]
    assert fairshare.share_shards(recs, "full", 8) == 4  # not planned yet: an equal split
    recs = [_rec("small", shards=1), _rec("full", shards=40)]
    assert fairshare.share_shards(recs, "full", 8) == 7 and fairshare.share_shards(recs, "small", 8) == 1


def test_records_of_dead_processes_are_dropped_and_one_process_counts_once(tmp_path):
    with lanes.lock():
        fairshare.write("old", "placing", locked=True)
        p = config.TEST_RUNS / "active" / "old.json"
        rec = json.loads(p.read_text())
        rec["pid"] = 2 ** 22 + 12345  # no such process
        p.write_text(json.dumps(rec))
        fairshare.write("retry-a", "placing", locked=True)
        fairshare.write("retry-b", "waiting", locked=True)
        live = fairshare.records()
    assert [r["run"] for r in live] == ["retry-b"] and not p.exists()
    fairshare.remove("retry-b")
    fairshare.remove("retry-a")


# ---------- fleet test: waiting, running here, summaries ----------

def _set_views(monkeypatch, make):
    """probe.cached answers make(call number): the fake workers' state, one answer per look."""
    calls = {"n": 0}

    def cached(cfg, *a):
        calls["n"] += 1
        return make(calls["n"])

    monkeypatch.setattr(probe, "cached", cached)
    return calls


def _w(name="w1", **kw):
    from test_offload import view
    return view(name, lanes_capacity=2, cpus=8, **{"lanes_running": 0, **kw})


def _busy(n=0):
    return [_w("w1", lanes_running=2), _w("w2", lanes_running=2)]


def _free(n=0):
    return [_w("w1"), _w("w2")]


def _first_line(err: str) -> str:
    """The first stderr line, leaving out the note a session's first config load prints."""
    return [x for x in err.splitlines() if "from the defaults" not in x][0]


def _active():
    d = config.TEST_RUNS / "active"
    return sorted(d.glob("*.json")) if d.exists() else []


@needs_tmux
def test_busy_but_reachable_workers_mean_waiting_then_exit_120_with_nothing_here(suite, monkeypatch, capsys):
    _set_views(monkeypatch, _busy)
    t0 = time.time()
    rc, out, err = _test(capsys, "-q", "--wait-max", "1s", "--", "tests/test_math.py")
    assert rc == wait.NOTHING_FITS
    within(time.time() - t0, 10, "--wait-max 1s ends the wait")
    lines = [x for x in err.strip().splitlines() if "created" not in x]  # the first run of a session makes fleet.toml
    assert lines[0].startswith("fleet: waiting for a lane (w1: no free lanes")  # kept under -q, once
    assert sum("waiting for a lane" in x for x in lines) == 1
    assert lines[-1].startswith("fleet: FLEET-ERROR 120 nothing_fits: no lane came free within 1s (")
    assert "running here" not in err and out == "" and lanes.all_leases() == [] and _active() == []


@needs_tmux
def test_wait_max_zero_does_not_wait_and_bad_values_are_refused_first(suite, monkeypatch, capsys):
    _set_views(monkeypatch, _busy)
    rc, out, err = _test(capsys, "--json", "--wait-max", "0", "--shards", "2", "--", "tests/test_math.py")
    assert rc == wait.NOTHING_FITS and "waiting for a lane" not in err and "FLEET-ERROR 120" in err
    assert "shards" not in json.loads(out) and json.loads(out)["exit"] == 120  # shards planned, none started
    for bad in ("-5m", "soon", ""):
        rc, out, err = _test(capsys, f"--wait-max={bad}", "--", "tests/test_math.py")
        assert rc == wait.DISPATCH_ERROR and "FLEET-ERROR 125 dispatch_error: --wait-max" in err, bad
        assert lanes.all_leases() == []


@needs_tmux
def test_a_run_waits_for_a_lane_then_runs_on_the_workers(suite, monkeypatch, capsys):
    _set_views(monkeypatch, lambda n: _busy() if n <= 3 else _free())
    rc, out, err = _test(capsys, "-q", "--json", "--shards", "2", "--", "-m", "not serial", "tests/test_math.py")
    r = json.loads(out)
    assert rc == 1, err
    assert sum("waiting for a lane" in x for x in err.splitlines()) == 1 and "running here" not in err
    assert r["where"] == "workers" and r["waited_s"] > 0 and "fallback" not in r
    assert {s["host"] for s in r["shards"]} <= {"w1", "w2"}
    assert all(lanes.get(s["lane"]).get("test") == {"run": r["run"]} for s in r["shards"])
    assert _active() == []


@needs_tmux
def test_shards_wait_when_the_collection_was_cached(suite, monkeypatch, capsys):
    _set_views(monkeypatch, _free)
    assert _test(capsys, "-q", "--shards", "1", "--", "tests/test_math.py")[0] == 1
    _set_views(monkeypatch, _busy)
    rc, out, err = _test(capsys, "-q", "--wait-max", "1s", "--shards", "2", "--", "tests/test_math.py")
    assert rc == wait.NOTHING_FITS and "waiting for a lane" in err and "running here" not in err
    assert lanes.all_leases() == [] or all(x["state"] not in lanes.ACTIVE for x in lanes.all_leases())


@needs_tmux
def test_a_worker_dropping_during_the_wait_sends_the_run_here(suite, monkeypatch, capsys):
    down = [_w("w1", reachable=False, error="timeout"), _w("w2", reachable=False, error="timeout")]
    monkeypatch.setattr(waitroom, "GONE_S", 0)  # gone for good; one missed probe is test_queue_missed_probe.py
    _set_views(monkeypatch, lambda n: _busy() if n <= 2 else down)
    rc, out, err = _test(capsys, "-q", "--json", "--shards", "2", "--", "-m", "not serial", "tests/test_math.py")
    r = json.loads(out)
    lines = err.strip().splitlines()
    assert lines[0].startswith("fleet: waiting for a lane") and lines[1] == "fleet: running here: no worker reachable"
    assert r["where"] == "here" and r["fallback"] == "no worker reachable" and rc == 1


@needs_tmux
def test_a_cancelled_wait_releases_everything_and_starts_nothing(suite, monkeypatch, capsys):
    def make(n):
        if n > 3:
            raise KeyboardInterrupt
        return _busy()

    _set_views(monkeypatch, make)
    rc, out, err = _test(capsys, "-q", "--shards", "2", "--", "-m", "not serial", "tests/test_math.py")
    assert rc == wait.INTERRUPTED and "running here" not in err
    assert lanes.all_leases() == [] and _active() == []


@needs_tmux
def test_here_runs_split_on_this_mac_even_with_free_workers_and_is_never_counted(suite, monkeypatch, capsys):
    _set_views(monkeypatch, _free)
    for extra in ((), ("--collect-local",)):
        rc, out, err = _test(capsys, "-q", "--here", "--json", *extra, "--shards", "4", "--cpus", "2", "--",
                             "-m", "not serial", "tests")
        r = json.loads(out)
        assert _first_line(err) == "fleet: running here: asked to with --here", err
        assert r["where"] == "here" and r["fallback"] == "asked to with --here" and "share_shards" in r
        assert {s["host"] for s in r["shards"]} == {"local"} and lanes.all_leases() == []
        assert 1 < len(r["shards"]) <= max(1, (os.cpu_count() or 1) // 2) or (os.cpu_count() or 1) < 4
        assert r["counts"]["passed"] >= 8
    rc, out, err = _test(capsys, "--here", "--rerun-failed")
    assert "running here: asked to with --here" in err and rc == 1


@needs_tmux
def test_a_run_inside_a_lane_runs_here_bounded_by_its_cpus(suite, monkeypatch, capsys):
    _set_views(monkeypatch, _free)
    monkeypatch.setenv("FLEET_LANE", "l1")
    monkeypatch.setenv("FLEET_CPUS", "2")
    rc, out, err = _test(capsys, "-q", "--json", "--shards", "4", "--cpus", "1", "--", "-m", "not serial", "tests")
    r = json.loads(out)
    assert _first_line(err) == "fleet: running here: this is a lane; lanes don't start lanes"
    assert 1 <= len(r["shards"]) <= 2 and r["where"] == "here"


@needs_tmux
def test_every_worker_unreachable_or_a_misfit_runs_here_with_the_why(suite, monkeypatch, capsys):
    _set_views(monkeypatch, lambda n: [_w("w1", docker=False), _w("w2", reachable=False, error="timeout")])
    rc, out, err = _test(capsys, "-q", "--docker", "--shards", "3", "--cpus", "1", "--json", "--", "-m", "not serial",
                         "tests/test_math.py")
    r = json.loads(out)
    first = [x for x in err.splitlines() if "from the defaults" not in x][0]  # that line only on a session's first config load
    assert first.startswith("fleet: running here: no worker fits (w1: OrbStack")
    assert r["where"] == "here" and r["waited_s"] == 0 and len(r["shards"]) >= 1


@needs_tmux
def test_a_misfit_beside_a_busy_worker_waits_for_the_busy_one(suite, monkeypatch, capsys):
    _set_views(monkeypatch, lambda n: [_w("w1", lanes_running=2), _w("w2", docker=False)])
    rc, out, err = _test(capsys, "-q", "--docker", "--wait-max", "1s", "--", "tests/test_math.py")
    assert rc == wait.NOTHING_FITS and "waiting for a lane (w1:" in err and "running here" not in err


@needs_tmux
def test_a_local_split_never_exceeds_threads_over_cpus(suite, monkeypatch, capsys):
    _set_views(monkeypatch, lambda n: [])
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    rc, out, err = _test(capsys, "-q", "--json", "--shards", "16", "--cpus", "2", "--", "-m", "not serial", "tests")
    r = json.loads(out)
    assert len(r["shards"]) == 2 and r["fallback"] == "no workers set up"
    assert _first_line(err) == "fleet: running here: no workers set up"


@needs_tmux
def test_a_stale_collection_retry_does_not_count_twice_and_carries_the_wait(suite, monkeypatch, capsys):
    _set_views(monkeypatch, _free)
    assert _test(capsys, "-q", "--shards", "1", "--", "-m", "not serial", "tests")[0] == 1
    (entry,) = sorted(config.COLLECT_CACHE.rglob("*.json"))
    data = json.loads(entry.read_text())
    data["data"]["items"].append(["tests/test_math.py::test_gone", "pkg/tests/test_math.py::test_gone", False])
    entry.write_text(json.dumps(data))
    seen = []
    real = fairshare.records

    def spy():
        recs = real()
        seen.append(len(recs))
        return recs

    monkeypatch.setattr(fairshare, "records", spy)
    rc, out, err = _test(capsys, "-q", "--shards", "1", "--", "-m", "not serial", "tests")
    assert "cached collection is dropped" in err and seen and max(seen) == 1 and _active() == []


# ---------- two runs at once, in separate processes ----------

BARRIER = """
import sys, time
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
t = float(sys.argv[1])
from fleet_lib import cli
while time.time() < t:
    time.sleep(0.005)
sys.exit(cli.main(["test", "--interval", "0.2", "--runner", {runner!r}, "-q", "--json", "--shards", "4", "--cpus", "1",
                   "--", "-m", "not serial", "tests"]))
"""


@needs_tmux
def test_two_runs_started_together_both_get_workers_and_neither_over_its_share(suite, monkeypatch, tmp_path, capsys):
    views = [_w("w1"), _w("w2")]  # 4 lanes in all, 16 threads: lane capacity is what limits
    _set_views(monkeypatch, lambda n: views)
    assert _test(capsys, "-q", "--shards", "1", "--", "-m", "not serial", "tests")[0] == 1  # caches the collection
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(suite), str(clone)], check=True)
    (clone / "pkg").mkdir(exist_ok=True)
    config.PROBE.write_text(json.dumps({"ts": time.time(), "hosts": views}))
    cwds = [suite / "pkg", clone / "pkg"]
    for c in cwds[1:]:  # warm the second checkout's own collection cache the same way
        subprocess.run([sys.executable, "-c", BARRIER.format(root=str(ROOT), tests=str(ROOT / "tests"), runner=RUNNER)
                        .replace('"--shards", "4"', '"--shards", "1"'), "0"], cwd=c, capture_output=True, check=False)
    t = time.time() + 1.5
    code = BARRIER.format(root=str(ROOT), tests=str(ROOT / "tests"), runner=RUNNER)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(t)], cwd=c, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) for c in cwds]
    results = []
    for p in procs:
        o, e = p.communicate(timeout=240)
        results.append((p.returncode, json.loads(o), e))
    for rc, r, e in results:
        assert rc in (0, 1), e
        assert r["where"] == "workers" and "fallback" not in r, e
        par = [s for s in r["shards"] if not s["serial"]]
        assert r["share_shards"] == 2 and len(par) == 4, r["shards"]  # split as for the whole fleet, none merged
        spans = [(lanes.get(s["lane"])["created_ts"], float(lanes.get(s["lane"]).get("ended_at") or 0))
                 for s in r["shards"]]
        at_once = max(sum(1 for a, b in spans if a <= t < b) for t, _ in spans)
        assert at_once <= r["share_shards"], spans  # the pieces beyond its share waited for its own lanes
    assert _active() == []


# ---------- --wait-max bounds a run's waiting in all ----------

class _Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, s)


# (limit, carried from a stale-collection retry, each wait's seconds until room; None: never)
WAIT_CASES = [
    ("collection waits, then the shards never fit", 4, 0, [3, None]),
    ("collection fits at once, the shards never", 4, 0, [0, None]),
    ("two short waits, then one that never ends", 4, 0, [1, 1.5, None]),
    ("a retry carries most of the limit", 4, 3, [None]),
    ("a retry carries the whole limit", 4, 4, [None]),
    ("a retry carries more than the limit", 4, 9, [None]),
    ("collection alone outlasts the limit", 4, 0, [None]),
    ("no waiting allowed", 0, 0, [None]),
    ("no waiting allowed, collection fits", 0, 0, [0, None]),
]


@pytest.mark.parametrize("label,limit,carried,waits", WAIT_CASES, ids=[c[0] for c in WAIT_CASES])
def test_wait_max_bounds_every_wait_of_a_run_together(suite, monkeypatch, label, limit, carried, waits):
    import argparse
    import types
    args = argparse.Namespace(pytest_args=[], runner=RUNNER, junitxml=None, timeout=None, wait_max=f"{limit:g}s",
                              interval=0.2, fresh=False, docker=False, secret=None, carried_waited_s=carried)
    run = testrun.Run(args, note=lambda *a, **k: None)
    clock = _Clock()
    monkeypatch.setattr(testrun, "time", types.SimpleNamespace(time=clock.time, sleep=clock.sleep))
    t0 = clock.t
    with pytest.raises(testrun.TestRunError) as e:
        for room_after in waits:
            start = clock.t

            def attempt(fresh, start=start, room_after=room_after):
                if room_after is not None and clock.t - start >= room_after:
                    return "ok", None, False
                return "wait", "w1: no free lanes", False

            assert run._until_room(attempt)[0] == "ok"
    assert e.value.code == wait.NOTHING_FITS
    assert run.waited_s <= max(limit, carried) + 1e-6, run.waited_s
    assert clock.t - t0 <= max(0, limit - carried) + 1e-6
    fairshare.remove(run.id)


# ---------- the fair-share pool counts only lanes placement would take ----------

def _placed_by_placement(views, needs, pending, cpu_used):
    """Shards place() itself puts on these workers, one after another, each counted as started."""
    pending, cpu_used, n = dict(pending), dict(cpu_used), 0
    while True:
        d = place(needs, views, pending, 0, cpu_used)
        if d.host in (None, "local"):
            return n
        pending[d.host] = pending.get(d.host, 0) + 1
        cpu_used[d.host] = cpu_used.get(d.host, 0) + needs.cpus
        n += 1


# (label, views, needs, held by counted runs: host -> (threads, lanes))
POOL_CASES = [
    ("all free", [view("a", lanes_capacity=2), view("b", lanes_capacity=2)], Needs(), {}),
    ("one short of free RAM", [view("a", lanes_capacity=2), view("b", lanes_capacity=2, mem_free_pct=5)],
     Needs(ram_gb=8), {}),
    ("every one short of free RAM", [view("a", mem_free_pct=5), view("b", mem_free_pct=5)], Needs(ram_gb=8), {}),
    ("threads short for the shard size", [view("a", lanes_capacity=4, cpus=8, lanes_running=2)], Needs(cpus=4), {}),
    ("no free lanes", [view("a", lanes_capacity=2, lanes_running=2), view("b", lanes_capacity=2)], Needs(), {}),
    ("relayed link, heavy data", [view("a", link={"class": "relay"}), view("b", lanes_capacity=1)],
     Needs(data="heavy"), {}),
    ("a misfit beside a free one", [view("a", docker=False), view("b", lanes_capacity=2)], Needs(docker=True), {}),
    ("unreachable beside a free one", [view("a", reachable=False), view("b", lanes_capacity=2)], Needs(), {}),
    ("secret not yet checked", [view("a", secrets={}), view("b", lanes_capacity=2, secrets={"S": True})],
     Needs(secrets=["S"]), {}),
    ("a counted run holds a full worker", [view("a", lanes_capacity=2, lanes_running=2), view("b", lanes_capacity=2)],
     Needs(), {"a": (2, 2)}),
    ("a counted run holds lanes on a RAM-tight worker", [view("a", lanes_capacity=2, lanes_running=1, mem_free_pct=5),
                                                        view("b", lanes_capacity=2)], Needs(ram_gb=8), {"a": (1, 1)}),
    ("a counted run holds threads", [view("a", lanes_capacity=8, cpus=8, lanes_running=2)], Needs(cpus=2),
     {"a": (4, 2)}),
]


@pytest.mark.parametrize("label,views,needs,held", POOL_CASES, ids=[c[0] for c in POOL_CASES])
def test_the_pool_is_what_placement_would_take_once_counted_runs_let_go(label, views, needs, held):
    cpu_used = {h: t for h, (t, _) in held.items()}
    want = _placed_by_placement(views, needs, {h: -n for h, (_, n) in held.items()},
                                {h: 0 for h in held})
    assert fairshare.pool_slots(views, needs, {}, cpu_used, held) == want


# ---------- a run's claim ends with its placing ----------

def _lease(lid, host, run, collect=False):
    now = time.time()
    lanes.save({"id": lid, "title": "fleet test: other", "host": host, "state": "running", "created": "",
                "created_ts": now - 60, "lease_until": now + 900, "repo_path": None, "repo_name": "other",
                "base_sha": None, "branch": f"lane/{lid}", "command": "true", "brief": False, "agent": None,
                "needs": {"cpus": 1}, "placement": "", "touches": [], "proposal_id": None,
                "test": {"run": run, **({"collect": True} if collect else {})}})


# Run A's phase, as (its record's state, its planned shards, shard lanes it holds, holds a collection lane), and
# the share of a newcomer wanting 4 on a fleet of 4 lanes: an equal split while A is still to place, else
# every lane A does not hold.
CLAIM_CASES = [
    ("collecting on a worker", "placing", None, 0, True, 2),
    ("collecting here", "placing", None, 0, False, 2),
    ("planned, not yet placed", "placing", 4, 0, False, 2),
    ("waiting for room", "waiting", 4, 0, False, 2),
    ("placed all it planned", "placed", 4, 3, False, 1),
    ("placed, some shards ended", "placed", 4, 1, False, 3),
    ("placed, every shard ended", "placed", 4, 0, False, 4),
    ("placed, its record still placing", "placing", 4, 1, False, 3),
    ("placed all, its record still placing", "placing", 4, 3, False, 1),
    ("running here", "local", 4, 0, False, 4),
]


@pytest.mark.parametrize("label,state,shards,holds,collecting,share", CLAIM_CASES, ids=[c[0] for c in CLAIM_CASES])
def test_a_run_claims_only_what_it_holds_once_it_has_placed(label, state, shards, holds, collecting, share):
    running = holds + collecting
    views = [_w("w1", lanes_running=min(2, running)), _w("w2", lanes_running=max(0, running - 2))]
    hosts = ["w1", "w1", "w2", "w2"]
    ids = [f"{lanes.new_id()}-{i + 1}" for i in range(holds)] + ([f"{lanes.new_id()}-c"] if collecting else [])
    for i, lid in enumerate(ids):
        _lease(lid, hosts[i], "run-a", collect=lid.endswith("-c"))
    d = config.TEST_RUNS / "active"
    d.mkdir(parents=True, exist_ok=True)
    (d / "run-a.json").write_text(json.dumps({"run": "run-a", "pid": os.getppid(), "state": state, "ts": time.time(),
                                              **({"shards": shards, "lanes": shards} if shards else {})}))
    try:
        with lanes.lock():
            fairshare.write("run-b", "placing", locked=True, shards=4, lanes=4)
            got = fairshare.share_now("run-b", views, Needs(), time.time())
    finally:
        fairshare.remove("run-a")
        fairshare.remove("run-b")
        for lid in ids:
            lanes._path(lid).unlink(missing_ok=True)
    assert got == share


# ---------- a run never takes lanes beyond its share ----------

# (label, free lanes per worker, the other counted runs' records: "unplanned" or planned lanes, serial tests?,
#  shards wanted, lanes the others are owed). Every run takes at most its share in lanes, its serial shard's
# included, and leaves the other runs what max-min owes them. The suite is split as for the whole fleet: the
# shards beyond the share are held back whole, and start only as the run's own lanes end.
BEYOND_CASES = [
    ("alone, serial", [2, 2], [], True, 4, 0),
    ("alone, no serial", [2, 2], [], False, 4, 0),
    ("alone, serial, one shard wanted", [2, 2], [], True, 1, 0),
    ("one lane free in all, serial", [1], [], True, 4, 0),
    ("beside an unplanned run, serial", [2, 2], ["unplanned"], True, 2, 2),
    ("beside an unplanned run, no serial", [2, 2], ["unplanned"], False, 2, 2),
    ("beside a planned run, serial", [2, 2], [4], True, 4, 2),
    ("beside a planned run, three workers, serial", [2, 2, 2], [4], True, 4, 3),
    ("two lanes beside an unplanned run, serial", [2], ["unplanned"], True, 4, 1),
    ("two lanes beside an unplanned run, serial, one shard wanted", [2], ["unplanned"], True, 1, 1),
    ("two lanes beside a run planned on one, serial", [2], [1], True, 4, 1),
    ("two lanes beside an unplanned run, no serial", [2], ["unplanned"], False, 4, 1),
    ("three lanes beside two unplanned runs, serial", [2, 1], ["unplanned", "unplanned"], True, 4, 2),
    ("three lanes beside two runs planned on one, serial", [2, 1], [1, 1], True, 4, 2),
]
BEYOND_CASES = [(*c, 1, False) for c in BEYOND_CASES] + [  # and with pytest-xdist and wide shards
    ("one lane free in all, xdist, serial", [1], [], True, 2, 0, 4, True),
    ("one lane free in all, xdist, no serial", [1], [], False, 4, 0, 4, True),
    ("two lanes beside an unplanned run, xdist, serial", [2], ["unplanned"], True, 2, 1, 4, True),
    ("beside a planned run, xdist, serial", [2, 2], [4], True, 4, 2, 2, True),
]


@pytest.mark.parametrize("label,free,others,serial,k,owed,cpus,xdist", BEYOND_CASES,
                         ids=[c[0] for c in BEYOND_CASES])
def test_a_run_takes_no_lane_beyond_its_share(suite, monkeypatch, label, free, others, serial, k, owed, cpus, xdist):
    import argparse
    views = [_w(f"w{i + 1}", lanes_running=2 - n) for i, n in enumerate(free)]
    _set_views(monkeypatch, lambda n: views)
    config.PROBE.parent.mkdir(parents=True, exist_ok=True)
    config.PROBE.write_text(json.dumps({"ts": time.time() - 5, "hosts": views}))
    active = config.TEST_RUNS / "active"
    active.mkdir(parents=True, exist_ok=True)
    alive = [subprocess.Popen(["sleep", "120"]) for _ in others]  # records are kept one per live process
    for j, other in enumerate(others):
        (active / f"other{j}.json").write_text(json.dumps({
            "run": f"other{j}", "pid": alive[j].pid, "state": "placing", "ts": time.time(),
            **({} if other == "unplanned" else {"shards": other, "lanes": other})}))
    args = argparse.Namespace(pytest_args=[], runner=RUNNER, junitxml=None, timeout=None, wait_max="0",
                              interval=0.2, fresh=False, docker=False, secret=None, cpus=cpus, shards=str(k), by="id")
    run = testrun.Run(args, note=lambda *a, **kw: None)
    items = [[f"tests/test_x.py::test_{i}", f"pkg/tests/test_x.py::test_{i}", False] for i in range(8)]
    if serial:
        items.append(["tests/test_x.py::test_serial", "pkg/tests/test_x.py::test_serial", True])
    whole = None

    def started(shards=None):  # stands in for the hand-off: the shard's lane is running on its worker
        for s in shards:
            s.state = "running"

    monkeypatch.setattr(run, "start", started)
    try:
        fairshare.write(run.id, "placing")
        run.plan(items, xdist, [])
        run._pack(run.wanted)
        whole = sorted((sorted(s.ids), s.serial, s.cpus) for s in run.shards)  # the split with the whole fleet
        run.place()
        mine = [x for x in lanes.all_leases() if (x.get("test") or {}).get("run") == run.id]
        lanes_run = len([s for s in run.shards if s.lane])
        with lanes.lock():
            still_counted = [r["run"] for r in fairshare.records() if r.get("state") in fairshare.COUNTED]
        # Each placed shard's lane ends in turn: a held shard takes its place, never more than the share at once.
        later = []
        for _ in range(len(run.shards)):
            ran = next((s for s in run.shards if s.state in ("reserved", "running")), None)
            if ran is None:
                break
            lanes.save({**lanes.get(ran.lane), "state": "done"})
            ran.state, ran.ended_ts = "done", time.time()
            run._start_held()
            now = [x for x in lanes.all_leases() if (x.get("test") or {}).get("run") == run.id
                   and x["state"] in lanes.ACTIVE]
            later.append((len(now), sum(free) - len(now)))
    finally:
        for x in lanes.all_leases():
            if (x.get("test") or {}).get("run") == run.id:
                lanes._path(x["id"]).unlink(missing_ok=True)
        fairshare.remove(run.id)
        for j, p in enumerate(alive):
            fairshare.remove(f"other{j}")
            p.kill()
            p.wait()
    assert 1 <= len(mine) <= run.share_shards, (len(mine), run.share_shards)
    assert sum(free) - len(mine) >= owed, (len(mine), owed)
    assert len(mine) == lanes_run  # every lane held runs a shard
    assert sorted((sorted(s.ids), s.serial, s.cpus) for s in run.shards) == whole  # nothing merged
    assert all(s.serial == any(i.endswith("test_serial") for i in s.ids) for s in run.shards)
    assert run.id not in still_counted
    assert all(n <= run.share_shards and left >= owed for n, left in later), later
    assert all(s.state != "held" for s in run.shards), [(s.index, s.state) for s in run.shards]  # all ran


@needs_tmux
def test_a_test_run_with_no_worker_on_a_busy_mac_exits_120_naming_the_load(suite, monkeypatch, capsys):
    _set_views(monkeypatch, lambda n: [_w("w1", reachable=False, error="timeout")])
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    rc, out, err = _test(capsys, "-q", "--wait-max", "0", "--shards", "2", "--cpus", "1", "--", "tests/test_math.py")
    assert rc == 120
    assert "main_mac_busy: load 14.0 on 8 cores is over 12.0" in err and "running here" not in err
    assert not _active()


@needs_tmux
def test_here_on_a_busy_mac_starts_at_once(suite, monkeypatch, capsys):
    _set_views(monkeypatch, _busy)
    monkeypatch.setenv("FLEET_TEST_LOAD", "40.0/8")
    rc, out, err = _test(capsys, "-q", "--here", "--shards", "2", "--cpus", "1", "--", "-m", "not serial", "tests/test_math.py")
    assert "running here: asked to with --here" in err and rc in (0, 1)
