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

def _stand_in_tmux(home, sessions):
    """A `tmux` whose `list-sessions` and `has-session` answer from the same list."""
    bin_ = home / "bin"
    bin_.mkdir(exist_ok=True)
    (home / "sessions").write_text("".join(f"{s}\n" for s in sessions.split()))
    (bin_ / "tmux").write_text(f'#!/bin/sh\ncase "$1" in has-session) grep -qxF -- "$3" "{home}/sessions" ;; *) cat "{home}/sessions" ;; esac\n')
    (bin_ / "tmux").chmod(0o755)
    return bin_


def _script(home, sessions=""):
    """Run the probe script with HOME=home and a `tmux` that lists `sessions`."""
    bin_ = _stand_in_tmux(home, sessions)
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


def _mixed_folders(home):
    """One folder per case the count turns on; returns the ids whose session is alive and the ids that hold a slot."""
    now = int(time.time())
    held = {"alive", "stopped-live", "done-live", "failed-live", "starting-new", "starting-old-live"}
    for lid, status in (("alive", "state=running\n"), ("nosession", "state=running\n"),
                        ("stopped-live", "state=stopped\n"), ("stopped-gone", "state=stopped\n"),
                        ("done-live", "state=done\n"), ("done-gone", "state=done\n"),
                        ("failed-live", "state=failed\n"), ("failed-gone", "state=failed\n"),
                        ("starting-new", f"state=starting\ncreated_epoch={now - 30}\n"),
                        ("starting-old", f"state=starting\ncreated_epoch={now - 3000}\n"),
                        ("starting-old-live", f"state=starting\ncreated_epoch={now - 3000}\n"),
                        ("starting-undated", "state=starting\n"), ("nostatus", None)):
        _folder(home, lid, status)
    live = " ".join(f"lane-{i}" for i in ("alive", "stopped-live", "done-live", "failed-live", "starting-old-live"))
    return live, held


def test_the_probe_counts_a_lane_while_its_session_is_alive_whatever_its_state(tmp_path):
    live, held = _mixed_folders(tmp_path)
    v = _script(tmp_path, sessions=live)
    assert v["lanes_running"] == len(held)
    assert len(v["lane_ids"]) == 13 and v["lane_ids_ok"] is True


def test_the_probe_and_the_lane_runner_count_the_same_folders(tmp_path):
    import os
    import shutil
    from pathlib import Path
    live, held = _mixed_folders(tmp_path)
    bin_ = _stand_in_tmux(tmp_path, live)
    runner = tmp_path / ".fleet" / "bin" / "lane"
    runner.parent.mkdir(parents=True)
    shutil.copy(Path(__file__).parent.parent / "worker" / "lane", runner)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_}:{os.environ['PATH']}"}
    folders = sorted(p.name for p in (tmp_path / ".fleet" / "lanes").iterdir())
    active = {i for i in folders
              if subprocess.run(["bash", "-c", f'. "$0" features >/dev/null; lane_active {i}', str(runner)],
                                env=env, timeout=30).returncode == 0}
    assert active == held
    assert _script(tmp_path, sessions=live)["lanes_running"] == len(active)


@pytest.mark.parametrize("state", ["", "starting", "stopped"])
@pytest.mark.parametrize("at_work", [True, False], ids=["at work", "its process id is another's"])
def test_a_lane_whose_start_is_at_work_is_held_whatever_its_state(tmp_path, state, at_work):
    """A stop during the start writes `stopped`, and the start works on in the lane's slot until it ends."""
    import os
    import shutil
    from pathlib import Path
    _folder(tmp_path, "busy", f"state={state}\n")
    proc = subprocess.Popen(["sh", "-c", "sleep 60; :", "lane", "start", "busy" if at_work else "other", "repo"], start_new_session=True)
    try:
        (tmp_path / ".fleet" / "lanes" / "busy" / "start.pid").write_text(f"{proc.pid}\n")
        runner = tmp_path / ".fleet" / "bin" / "lane"
        runner.parent.mkdir(parents=True)
        shutil.copy(Path(__file__).parent.parent / "worker" / "lane", runner)
        env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{_stand_in_tmux(tmp_path, '')}:{os.environ['PATH']}"}
        active = subprocess.run(["bash", "-c", '. "$0" features >/dev/null; lane_active busy', str(runner)], env=env, timeout=30)
        assert (active.returncode == 0) is at_work
        assert _script(tmp_path)["lanes_running"] == int(at_work)
    finally:
        os.killpg(proc.pid, 9)
        proc.wait()


@pytest.mark.real_boot_line
def test_the_probe_reads_the_boot_time_from_sysctl_output(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "sysctl").write_text("#!/bin/sh\n[ \"$2\" = kern.boottime ] && echo '{ sec = 1700000000, usec = 5 } Tue Nov 14'\n")
    (tmp_path / "bin" / "sysctl").chmod(0o755)
    assert _script(tmp_path)["boot_ts"] == 1700000000


def test_the_probe_script_in_tests_reports_the_fake_boot(tmp_path):
    assert _script(tmp_path)["boot_ts"] + 29 * 86400 < time.time()


def test_a_missing_lanes_folder_is_a_good_empty_listing(tmp_path):
    v = _script(tmp_path)
    assert v["lane_ids"] == [] and v["lane_ids_ok"] is True and v["lanes_running"] == 0


def test_two_hundred_lane_folders_fit_the_fast_probe(tmp_path):
    from timing import within
    for i in range(200):
        _folder(tmp_path, f"l{i}", "state=stopped\n" if i % 10 else "state=running\n")
    t = time.time()
    v = _script(tmp_path, sessions="lane-l1")
    within(time.time() - t, probe.FAST["script"] / 2, "counting 200 lane folders")
    assert v["lanes_running"] == 1 and len(v["lane_ids"]) == 200


def test_a_stop_outlasts_a_runner_that_was_still_starting(tmp_path):
    """The runner writes `running` after `lane stop` wrote `stopped`, then dies on the Ctrl-C."""
    import os
    import shutil
    from pathlib import Path
    _folder(tmp_path, "young", "state=starting\n")
    status = tmp_path / ".fleet" / "lanes" / "young" / "status"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (tmp_path / "session").write_text("")
    (bin_ / "tmux").write_text(f'#!/bin/sh\ncase "$1" in has-session) [ -f "{tmp_path}/session" ] ;; '
                               f'send-keys) printf "state=running\\n" > "{status}"; rm "{tmp_path}/session" ;; esac\n')
    (bin_ / "tmux").chmod(0o755)
    runner = tmp_path / ".fleet" / "bin" / "lane"
    runner.parent.mkdir(parents=True)
    shutil.copy(Path(__file__).parent.parent / "worker" / "lane", runner)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_}:{os.environ['PATH']}"}
    subprocess.run([str(runner), "stop", "young"], env=env, check=True, capture_output=True, timeout=30)
    assert "state=stopped\n" in status.read_text() and "state=running" not in status.read_text()


def test_the_reason_is_kept_on_the_lease(cfg):
    _lease("why")
    _run(cfg, "why", _view(boot=None, ids=[]))
    assert lanes.get("why")["lost_why"] == "lane missing on host"
