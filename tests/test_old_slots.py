"""`lane gc-slots`: a warm slot nobody has used for days goes, one in use or just used stays."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

LANE = Path(__file__).resolve().parent.parent / "worker" / "lane"
DAY = 86400


@pytest.fixture
def fleet(tmp_path):
    f = tmp_path / ".fleet"
    for d in ("bin", "lanes", "repos", "shims"):
        (f / d).mkdir(parents=True)
    shutil.copy(LANE, f / "bin" / "lane")
    disk(f, 200)
    (f / "shims" / "docker").write_text("#!/bin/sh\n")  # no containers
    (f / "shims" / "docker").chmod(0o755)
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", str(seed)], check=True)
    subprocess.run(["git", "-C", str(seed), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
                   check=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(f / "repos" / "web.git")], check=True)
    return f


def disk(fleet, free_gb):
    df = fleet / "shims" / "df"
    df.write_text(f"#!/bin/sh\necho head\necho /dev/x 1 1 {free_gb * 1024 * 1024} 1% /\n")
    df.chmod(0o755)


def run(fleet, *argv):
    env = {**os.environ, "TMUX_TMPDIR": str(fleet), "PATH": f"{fleet}/shims:{os.environ['PATH']}"}
    res = subprocess.run([str(fleet / "bin" / "lane"), *argv], env=env, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return res.stdout


def slot(fleet, n, days, owner=None, branch=None):
    path = fleet / "slots" / "web" / str(n)
    path.parent.mkdir(parents=True, exist_ok=True)
    where = ["-b", branch] if branch else ["--detach"]
    subprocess.run(["git", "-C", str(fleet / "repos" / "web.git"), "worktree", "add", "-q", *where, str(path)], check=True)
    (path / "node_modules").mkdir()
    last_used = time.time() - days * DAY
    if owner:
        lock = path.with_name(f"{n}.lock")
        lock.write_text(owner + "\n")
        os.utime(lock, (last_used, last_used))
    os.utime(path, (last_used, last_used))
    return path


def lane(fleet, lane_id, state, **files):
    d = fleet / "lanes" / lane_id
    d.mkdir()
    (d / "status").write_text(f"state={state}\nrepo=web\nbranch=lane/{lane_id}\nslot=1\ncreated=c\nended=e\n"
                              f"created_epoch={int(time.time())}\n")


def test_only_long_unused_slots_go(fleet):
    old, fresh = slot(fleet, 1, 4), slot(fleet, 2, 2)
    assert "removed 1 " in run(fleet, "gc-slots")
    assert not old.exists() and fresh.exists() and not (fleet / "slot-trash").exists()
    kept = subprocess.run(["git", "-C", str(fleet / "repos" / "web.git"), "worktree", "list"], capture_output=True, text=True).stdout
    assert str(fresh) in kept and str(old) not in kept


def test_a_lane_at_work_keeps_its_slot_and_a_finished_one_does_not(fleet):
    lane(fleet, "live", "starting")
    lane(fleet, "over", "failed")
    live, over, gone = slot(fleet, 1, 9, "live"), slot(fleet, 2, 9, "over", branch="lane/over"), slot(fleet, 3, 9, "no-such-lane")
    run(fleet, "gc-slots")
    assert live.exists() and live.with_name("1.lock").exists()
    assert not over.exists() and not over.with_name("2.lock").exists() and not gone.exists()
    heads = subprocess.run(["git", "-C", str(fleet / "repos" / "web.git"), "branch"], capture_output=True, text=True).stdout
    assert "lane/over" in heads  # the work of a lane is on its branch


def test_a_slot_taken_just_now_stays_however_old_its_folder(fleet):
    path = slot(fleet, 1, 9, "new")
    os.utime(path.with_name("1.lock"))
    run(fleet, "gc-slots")
    assert path.exists()


def test_a_nearly_full_disk_keeps_slots_for_less_long(fleet):
    path, just_used = slot(fleet, 1, 1), slot(fleet, 2, 0.1)
    run(fleet, "gc-slots")
    assert path.exists()
    disk(fleet, 10)
    run(fleet, "gc-slots")
    assert not path.exists() and just_used.exists()


def test_the_automatic_one_runs_once_an_hour(fleet):
    slot(fleet, 2, 0)
    run(fleet, "gc-slots", "--auto")
    path = slot(fleet, 1, 9)
    run(fleet, "gc-slots", "--auto")
    assert path.exists()
    hour = time.time() - 3700
    os.utime(fleet / "slots-swept", (hour, hour))
    run(fleet, "gc-slots", "--auto")
    assert not path.exists()


def test_it_waits_for_no_one_who_holds_the_slots(fleet):
    path = slot(fleet, 1, 9)
    mutex = path.parent / ".mutex"
    mutex.mkdir()
    (mutex / "pid").write_text(str(os.getpid()))
    run(fleet, "gc-slots")
    assert path.exists() and mutex.exists()


def test_what_a_cut_off_sweep_left_goes(fleet):
    slot(fleet, 1, 0)
    (fleet / "slot-trash" / "1.0" / "x").mkdir(parents=True)
    run(fleet, "gc-slots")
    assert not (fleet / "slot-trash").exists()


def test_gc_scan_starts_no_process_per_finished_lane(fleet):
    for tool in ("sed", "head", "basename", "cut", "tmux", "ps"):
        shim = fleet / "shims" / tool
        shim.write_text(f'#!/bin/sh\necho {tool} >> "{fleet}/calls"\nPATH="${{PATH#*:}}"; exec {tool} "$@"\n')
        shim.chmod(0o755)

    def calls():
        (fleet / "calls").write_text("")
        out = run(fleet, "gc-scan")
        return out, len((fleet / "calls").read_text().splitlines())

    lane(fleet, "lost", "running")
    (fleet / "lanes" / "empty").mkdir()
    _, few = calls()
    assert few  # the count sees the tools the runner starts
    for i in range(100):
        lane(fleet, f"d{i}", "done")
    out, many = calls()
    rows = [r.split("\t") for r in out.splitlines()]
    assert many == few and len(rows) == 102
    assert ["lane", "d7", "done", "c", "e", "web", "lane/d7", "1"] in rows
    assert ["lane", "lost", "dead", "c", "e", "web", "lane/lost", "1"] in rows
