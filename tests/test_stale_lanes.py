"""A worker that rebooted or lost its lane folders: a probe marks the leases it can no longer have as lost."""

import subprocess
import time

import pytest

from fleet_lib import config, lanes, probe
from fleet_lib.config import Config


@pytest.fixture
def cfg():
    return config.load()


def _lease(lid, host="w1", created=None, state="running", **extra):
    lease = {**extra, "id": lid, "host": host, "state": state, "created_ts": created if created is not None else time.time() - 600,
             "title": lid, "repo_name": "r", "repo_path": "/x", "needs": {}}
    lanes.save(lease)
    return lease


def _view(boot=None, ids=(), ok=True, ts=None, driver_ts=None, rtt=0.2, name="w1"):
    ts = ts or time.time()
    return {"name": name, "reachable": True, "ts": ts, "driver_ts": driver_ts if driver_ts is not None else ts,
            "rtt_s": rtt, "boot_ts": boot, "lane_ids": list(ids), "lane_ids_ok": ok}


def _run(cfg, lid, view, listed_ids=None):
    with lanes.lock():
        listed = lanes.listed_for_probe("w1")
    if listed_ids is not None:
        listed = [x for x in listed if x["id"] in listed_ids]
    lanes.reconcile_probe(cfg, view, listed)
    return lanes.get(lid)["state"]


def test_lane_started_before_the_boot_is_lost_a_later_one_kept(cfg):
    now = time.time()
    _lease("old", created=now - 3600)
    _lease("new", created=now - 30)
    v = _view(boot=int(now - 600), ids=["old", "new"])
    assert _run(cfg, "old", v) == "lost" and lanes.get("new")["state"] == "running"


def test_a_lane_started_the_second_the_worker_booted_is_kept(cfg):
    now = time.time()
    _lease("edge", created=now - 600)
    assert _run(cfg, "edge", _view(boot=int(now - 600), ids=["edge"])) == "running"


def test_a_worker_clock_minutes_off_does_not_drop_a_live_lane_or_keep_a_dead_one(cfg):
    now = time.time()
    _lease("live", created=now - 120)
    _lease("dead", created=now - 7200)
    # the worker's clock is 10 minutes fast: its boot time and ts are both 600 s ahead of ours
    v = _view(boot=int(now - 3600 + 600), ids=["live", "dead"], ts=now + 600, driver_ts=now)
    assert _run(cfg, "live", v) == "running" and lanes.get("dead")["state"] == "lost"


def test_a_lane_folder_that_is_gone_is_lost_unless_the_listing_failed(cfg):
    _lease("gone")
    assert _run(cfg, "gone", _view(boot=None, ids=["other"], ok=False)) == "running"
    assert _run(cfg, "gone", _view(boot=None, ids=["other"], ok=True)) == "lost"


def test_unreadable_boot_time_keeps_the_listed_and_drops_the_unlisted(cfg):
    _lease("a")
    _lease("b")
    v = _view(boot=None, ids=["a"])
    _run(cfg, "a", v)
    assert lanes.get("a")["state"] == "running" and lanes.get("b")["state"] == "lost"


def test_a_lease_saved_during_the_probe_is_not_judged_by_it(cfg):
    _lease("early")
    with lanes.lock():
        listed = lanes.listed_for_probe("w1")
    _lease("late")  # dispatched while the SSH call was out: the probe's folder list cannot know it
    lanes.reconcile_probe(cfg, _view(boot=None, ids=[]), listed)
    assert lanes.get("early")["state"] == "lost" and lanes.get("late")["state"] == "running"


def test_reserved_leases_and_other_hosts_are_left_alone(cfg):
    import os
    _lease("res", state="reserved", pid=os.getpid())
    _lease("elsewhere", host="w2")
    _run(cfg, "res", _view(boot=None, ids=[]))
    assert lanes.get("res")["state"] == "reserved" and lanes.get("elsewhere")["state"] == "running"


def test_a_returning_worker_is_reconciled_by_the_probe_itself(cfg, monkeypatch):
    from fleet_lib import mesh
    _lease("stale", created=time.time() - 3600)
    now = int(time.time())
    out = f"ts={now}\nboot_ts={now - 60}\nlane_ids_ok=1\nlane_ids=\nlanes_running=0\nlane_runner=1\ncpus=8\n"
    monkeypatch.setattr(mesh, "load_known", lambda: {"w1": {"hostname": "fleet-w1", "ip": None}})
    monkeypatch.setattr(probe.remote, "run_script",
                        lambda *a, **k: subprocess.CompletedProcess([], 0, stdout=out.encode(), stderr=b""))
    views = probe.probe_all(cfg, ["w1"])
    assert lanes.get("stale")["state"] == "lost" and "_listed" not in views[0] and views[0]["rtt_s"] >= 0


# ---------- the probe script itself ----------

def _script(home, sessions=""):
    """Run the probe script with HOME=home and a `tmux` that lists `sessions`."""
    bin_ = home / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "tmux").write_text(f"#!/bin/sh\nprintf '%s\\n' {sessions}\n")
    (bin_ / "tmux").chmod(0o755)
    import os
    env = {**os.environ, "HOME": str(home), "PATH": f"{bin_}:{os.environ['PATH']}"}
    res = subprocess.run(["sh", "-s"], input=probe.PROBE_SCRIPT.replace("__TOOLS__", "true"), capture_output=True, text=True,
                         env=env, timeout=30)
    return probe.parse_probe(res.stdout, [])


def _folder(home, lid, status=None):
    d = home / ".fleet" / "lanes" / lid
    d.mkdir(parents=True)
    if status is not None:
        (d / "status").write_text(status)


def test_the_probe_counts_only_lanes_with_a_live_session(tmp_path):
    now = int(time.time())
    _folder(tmp_path, "alive", "state=running\n")
    _folder(tmp_path, "nosession", "state=running\n")
    _folder(tmp_path, "starting-new", f"state=starting\ncreated_epoch={now - 30}\n")
    _folder(tmp_path, "starting-old", f"state=starting\ncreated_epoch={now - 3000}\n")
    _folder(tmp_path, "nostatus")
    _folder(tmp_path, "done", "state=done\n")
    v = _script(tmp_path, sessions="lane-alive")
    assert v["lanes_running"] == 2  # alive + starting-new; the session-less and the old one are not counted
    assert set(v["lane_ids"]) == {"alive", "nosession", "starting-new", "starting-old", "nostatus", "done"}
    assert v["lane_ids_ok"] is True


@pytest.mark.real_boot_line
def test_the_probe_reads_the_boot_time_from_sysctl_output(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "sysctl").write_text("#!/bin/sh\n[ \"$2\" = kern.boottime ] && echo '{ sec = 1700000000, usec = 5 } Tue Nov 14'\n")
    (tmp_path / "bin" / "sysctl").chmod(0o755)
    assert _script(tmp_path)["boot_ts"] == 1700000000


def test_the_probe_script_in_tests_reports_the_fake_boot(tmp_path):
    assert abs(_script(tmp_path)["boot_ts"] - (time.time() - 30 * 86400)) < 60


def test_a_missing_lanes_folder_is_a_good_empty_listing(tmp_path):
    v = _script(tmp_path)
    assert v["lane_ids"] == [] and v["lane_ids_ok"] is True and v["lanes_running"] == 0


def test_two_hundred_lane_folders_fit_the_fast_probe(tmp_path):
    from timing import within
    for i in range(200):
        _folder(tmp_path, f"l{i}", "state=running\n")
    t = time.time()
    v = _script(tmp_path, sessions="lane-l1")
    within(time.time() - t, probe.FAST["script"] / 2, "counting 200 lane folders")
    assert v["lanes_running"] == 1 and len(v["lane_ids"]) == 200


def test_the_reason_is_kept_on_the_lease(cfg):
    _lease("why")
    _run(cfg, "why", _view(boot=None, ids=[]))
    assert lanes.get("why")["lost_why"] == "lane missing on host"
