"""`fleet doctor --fix`, `--pin` and `--unpin` against stand-in Macs: what changes, what waits, what is refused."""

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from fleet_lib import cli, config, doctor, drain, fairshare, fix, lanes, mesh, place, remote, update, versions

HERE = Path(__file__).resolve().parent
ME = config.DRIVER

# Answers from $HOME/claude.json; `claude.die` fails a change midway, `claude.slow` holds one open.
CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys, time
home = os.environ["HOME"]
state = home + "/claude.json"
d = json.load(open(state))
a = sys.argv[1:]
def save():
    json.dump(d, open(state, "w"))
if a[:1] == ["--version"]:
    print(d["version"] + " (Claude Code)")
elif a == ["plugin", "list", "--json"]:
    print(json.dumps([{**p, "enabled": True} for p in d["plugins"]]))
else:
    open(home + "/claude.changes", "a").write(" ".join(a) + "\n")
    while os.path.exists(home + "/claude.slow"):
        open(home + "/claude.waiting", "w").write(str(os.getpid()))
        time.sleep(0.05)
    if os.path.exists(home + "/claude.die"):
        sys.exit("No space left on device")
    if a[:1] == ["install"]:
        d["version"] = a[1]
    elif a[:2] == ["plugin", "update"]:
        d["plugins"] = [{**p, "version": d["market"]} if p["id"] == a[2] else p for p in d["plugins"]]
    save()
"""
PS = '#!/bin/sh\ncase "$*" in *pid=,args=*) cat "$HOME/ps.txt" 2>/dev/null; exit 0 ;; esac\nexit 1\n'
LSOF = '#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ "$1" = -p ]; then echo "n$(cat "$HOME/cwd.$2")"; fi; shift; done\n'
OLD_LANE = "#!/bin/sh\n# an older lane runner\ncase \"$1\" in features) echo scoped-secrets ;; repos) ;; esac\n"


def make_mac(home: Path, version="1.0.0", plugin=None, lane=True):
    home.mkdir(parents=True, exist_ok=True)
    plugins = [{"id": versions.FLEET_PLUGIN, "version": plugin, "scope": "user", "installPath": "/x"}] if plugin else []
    (home / "claude.json").write_text(json.dumps({"version": version, "plugins": plugins, "market": "2.0.0"}))
    if lane:
        (home / ".fleet" / "bin").mkdir(parents=True, exist_ok=True)
        (home / ".fleet" / "bin" / "lane").write_text(OLD_LANE)
        (home / ".fleet" / "bin" / "lane").chmod(0o755)


@pytest.fixture
def macs(tmp_path, monkeypatch):
    """A main Mac and worker w1, both current except what a test makes behind."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in (("claude", CLAUDE), ("ps", PS), ("lsof", LSOF)):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "main"))
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(tmp_path / "workers"))
    monkeypatch.setenv("FLEET_STATE", str(tmp_path / "state"))
    for name, sub in (("STATE", ""), ("LANES", "lanes"), ("LOGS", "logs"), ("PROBE", "probe.json"),
                      ("TEST_RUNS", "test-runs"), ("PROBE_HISTORY", "logs/probe.jsonl")):
        monkeypatch.setattr(config, name, tmp_path / "state" / sub)
    monkeypatch.setattr(mesh, "load_known", lambda: {"w1": {"hostname": "w1", "ip": None, "user": "x"}})
    monkeypatch.setattr(versions, "claude_latest", lambda channel, timeout=8: ("2.0.0", ""))
    monkeypatch.setattr(versions, "plugin_latest", lambda pid, market, timeout=8: ("2.0.0", ""))
    monkeypatch.setattr(versions, "checkout_row", lambda: None)
    monkeypatch.setattr(fix, "CHILD", [sys.executable, str(HERE / "fix_child.py")])
    monkeypatch.setattr(update, "has_tty", lambda: False)
    make_mac(tmp_path / "main", version="2.0.0", lane=False)
    make_mac(tmp_path / "workers" / "w1")
    return argparse.Namespace(main=tmp_path / "main", w1=tmp_path / "workers" / "w1", root=tmp_path)


def args(**kw):
    return argparse.Namespace(**{"fix": True, "pin": None, "unpin": None, "only": None, "wait_max": None, "yes": True, **kw})


def doctor_fix(**kw):
    return fix.run(args(**kw), up=None)


def claude_version(home: Path) -> str:
    return json.loads((home / "claude.json").read_text())["version"]


def changes(home: Path) -> list[str]:
    p = home / "claude.changes"
    return p.read_text().splitlines() if p.exists() else []


def lease(lane_id="l1", state="running"):
    lanes.save({"id": lane_id, "host": "w1", "state": state, "created_ts": time.time(), "pid": os.getpid()})


def free(host="w1") -> bool:
    fd = lanes.hold_update(host)
    if fd is None:
        return False
    os.close(fd)
    return True


def test_without_yes_off_a_terminal_nothing_changes(macs, capsys):
    assert doctor_fix(yes=False) == 0
    assert "nothing changed" in capsys.readouterr().out
    assert changes(macs.w1) == [] and (macs.w1 / ".fleet" / "bin" / "lane").read_text() == OLD_LANE
    assert not (versions.state_dir() / "history.jsonl").exists()


def test_fix_updates_only_what_is_behind_and_records_the_old(macs, capsys):
    assert doctor_fix() == 0
    out = capsys.readouterr().out
    assert claude_version(macs.w1) == "2.0.0" and changes(macs.main) == []
    assert (macs.w1 / ".fleet" / "bin" / "lane").read_bytes() == (config.ROOT / "worker" / "lane").read_bytes()
    assert "updated  Claude Code on w1: 1.0.0 → 2.0.0   undo: fleet doctor --pin claude-code=1.0.0 --only w1" in out
    old = next(h for h in fix.history() if h["item"] == "lane-runner")["from"]
    assert (versions.state_dir() / "lane" / old).read_text() == OLD_LANE
    assert f"--pin lane={old}" in out and free()


def test_fleet_here_is_updated_first_and_restarts_on_the_new_code(macs, monkeypatch):
    row = versions.Row(ME, "fleet", "", "1.0.0", "2.0.0", "behind")
    make_mac(macs.main, version="1.0.0", lane=False)
    order = []
    monkeypatch.setattr(versions, "checkout_row", lambda: row)
    monkeypatch.setattr(fix, "pull_fleet", lambda r: order.append("fleet") or {"row": r.__dict__, "status": "done", "why": ""})

    class Restarted(Exception):
        pass

    def execv(exe, argv):
        order.append("restart")
        assert os.environ[fix.REEXEC] and os.environ["FLEET_FIX_LOCK_FD"] and argv[1:4] == ["doctor", "--fix", "--yes"]
        raise Restarted

    monkeypatch.setattr(fix.os, "execv", execv)
    with pytest.raises(Restarted):
        doctor_fix()
    assert order == ["fleet", "restart"] and changes(macs.w1) == [] and changes(macs.main) == []
    os.environ.pop(fix.REEXEC)
    os.environ.pop("FLEET_FIX_LOCK_FD")


@pytest.mark.parametrize("dirty,branch,why", [(True, "main", "uncommitted"), (False, "topic", "not main")])
def test_a_dirty_or_off_main_checkout_is_left_alone(macs, monkeypatch, dirty, branch, why):
    monkeypatch.setattr(update, "checkout_state", lambda root, fetch=True: {"dirty": dirty, "branch": branch})
    res = fix.pull_fleet(versions.Row(ME, "fleet", "", "1", "2", "behind"))
    assert res["status"] == "skipped" and why in res["why"]


def test_fleet_here_waits_for_a_live_run(macs):
    (config.STATE / "local-jobs").mkdir(parents=True)
    (config.STATE / "local-jobs" / "x.json").write_text(json.dumps({"pid": os.getpid(), "cpus": 1, "started_ts": 0}))
    assert "fleet run" in fix.fleet_in_use()


@pytest.mark.parametrize("state", ["reserved", "starting", "running"])
def test_a_worker_with_a_lane_is_skipped_and_waited_for_120(macs, capsys, state):
    lease(state=state)
    assert doctor_fix() == 0
    assert "busy: w1 has lane l1" in capsys.readouterr().out
    assert doctor_fix(wait_max="1s") == 120
    assert changes(macs.w1) == [] and free()


def test_wait_max_goes_on_once_the_lane_ends(macs):
    lease()
    t = threading.Timer(1.0, lambda: lanes._path("l1").unlink())
    t.start()
    assert doctor_fix(wait_max="60s") == 0
    assert claude_version(macs.w1) == "2.0.0"


@pytest.mark.parametrize("folder,extra", [("fresh", None), ("torn", "state=stopped")])
def test_a_lane_the_leases_lost_still_reads_busy(macs, capsys, folder, extra):
    """A start still arriving (no status yet), or a stopped lane whose session is still tearing down."""
    d = macs.w1 / ".fleet" / "lanes" / folder
    d.mkdir(parents=True)
    if extra:
        (d / "status").write_text(extra + "\n")
        (d / "start.pid").write_text(str(os.getpid()))
        (macs.root / "bin" / "ps").write_text(PS.replace("exit 1\n", f'echo "lane start {folder} x"\n'))
    assert doctor_fix() == 0
    assert "still has a lane running or starting" in capsys.readouterr().out
    assert changes(macs.w1) == [] and free()


def test_a_lane_reserved_between_the_lease_read_and_the_lock_cannot_happen(macs, monkeypatch):
    """A placer can only reserve under lanes.lock(), which the fix holds across both steps."""
    seen = []
    real = lanes.hold_update

    def hooked(name):
        if name == "w1":
            t = threading.Thread(target=lambda: seen.append(_try_reserve()))
            t.start()
            t.join(0.3)
            seen.append("blocked" if t.is_alive() else "ran")
        return real(name)

    monkeypatch.setattr(lanes, "hold_update", hooked)
    res = fix.lock_worker(config.load(), "w1")
    assert res[0] == "ok" and seen[0] == "blocked"
    time.sleep(0.3)
    assert seen[1] == "refused"
    os.close(res[1])


def _try_reserve():
    with lanes.lock():
        try:
            lanes.reserve({"command": "true"}, "w1", "t", "late")
        except lanes.LaneError:
            return "refused"
    return "reserved"


VIEW = {"name": "w1", "provisioned": True, "reachable": True, "lane_runner": True, "arch": "x86_64", "cpus": 8,
        "lanes_capacity": 4, "mem_total_gb": 64, "mem_free_pct": 90, "lanes_running": 0}


def test_every_placer_refuses_a_worker_under_its_update_lock(macs, monkeypatch, capsys):
    held = lanes.hold_update("w1")
    with lanes.lock():
        assert lanes.updating_hosts() == {"w1"}
        d = place.place(place.Needs(), [VIEW], updating=lanes.updating_hosts())  # exec, run, test shards, detach
        assert d.host is None and d.rejected["w1"] == "being updated" and d.rejected_kinds["w1"] == "capacity"
        assert fairshare.pool_slots([VIEW], place.Needs(), {}, {}, {}) == 0
        with pytest.raises(lanes.LaneError, match="being updated"):
            lanes.reserve({"command": "true"}, "w1", "t", "a")  # --host on exec and run
    with pytest.raises(lanes.LaneError, match="being updated"):
        lanes.dispatch(config.load(), {"command": "true"}, "w1", lane_id="b")
    monkeypatch.setattr(cli, "_views", lambda *a, **k: ([VIEW], time.time()))
    assert cli._decide(config.load(), {"command": "true"}, False, reserve="c").host is None
    monkeypatch.setattr(drain.queue, "all_proposals", lambda s: [
        {"id": "p1", "repo_name": "r", "priority": 1, "approved_ts": 1, "created_ts": 1,
         "job": {"title": "t", "command": "true"}}])
    monkeypatch.setattr(drain.queue, "note", lambda *a: None)
    assert "being updated" in drain.drain(config.load(), views=[VIEW])["skipped"]["p1"]
    assert lanes.all_leases() == []
    os.close(held)
    with lanes.lock():
        assert place.place(place.Needs(), [VIEW], updating=lanes.updating_hosts()).host == "w1"


@pytest.mark.parametrize("how", ["ends", "fails"])
def test_the_lock_is_free_after_the_fix(macs, capsys, how):
    if how == "fails":
        (macs.w1 / "claude.die").write_text("")
    assert doctor_fix() == (1 if how == "fails" else 0)
    assert free()
    if how == "fails":
        out = capsys.readouterr().out
        assert "failed   Claude Code on w1: claude install 2.0.0: No space left on device" in out
        assert claude_version(macs.w1) == "1.0.0"
        (macs.w1 / "claude.die").unlink()
        rows = {r.item: r for r in fix.current_rows(config.load(), {"w1"})}
        assert rows["claude-code"].state == "behind"


def wait_for(cond, seconds=30):
    end = time.time() + seconds
    while not cond():
        assert time.time() < end, "timed out"
        time.sleep(0.05)


def test_the_child_holds_the_lock_after_the_fix_is_killed(macs):
    (macs.w1 / "claude.slow").write_text("")
    fd = lanes.hold_update("w1")
    code = ("import json,os,sys; from fleet_lib import fix; "
            "fix.CHILD=[sys.executable, sys.argv[1]]; "
            "fix.run_child('w1', int(sys.argv[2]), [{'do':'fix','row':dict(mac='w1',item='claude-code',project='',"
            "version='1.0.0',latest='2.0.0',state='behind',reason='',scope='')}])")
    env = {**os.environ, "PYTHONPATH": str(config.ROOT)}
    parent = subprocess.Popen([sys.executable, "-c", code, str(HERE / "fix_child.py"), str(fd)], env=env, pass_fds=[fd])
    os.close(fd)
    wait_for(lambda: (macs.w1 / "claude.waiting").exists())
    parent.send_signal(signal.SIGKILL)
    parent.wait()
    assert not free()  # the Claude Code step is still running
    (macs.w1 / "claude.slow").unlink()
    wait_for(free)
    assert claude_version(macs.w1) == "2.0.0"


def test_a_second_fix_is_refused_and_names_the_first(macs, capsys):
    fd = lanes.hold_update(".fix")
    os.write(fd, b"pid 4242: fleet doctor --fix\n")
    assert doctor_fix() == 1
    assert "pid 4242" in capsys.readouterr().out and changes(macs.w1) == []
    os.close(fd)


def test_a_driver_holds_back_claude_code_and_an_ended_one_does_not(macs, capsys):
    (macs.w1 / "ps.txt").write_text("  77 /x/claude -p build it\n  78 claude\n")
    (macs.w1 / "cwd.77").write_text("/somewhere")
    assert doctor_fix() == 0
    assert "serial-build driver" in capsys.readouterr().out and changes(macs.w1) == []
    (macs.w1 / "ps.txt").write_text("  78 claude\n")
    assert doctor_fix() == 0
    assert claude_version(macs.w1) == "2.0.0"


def test_a_project_plugin_waits_only_for_a_driver_in_its_project(macs):
    proj = macs.root / "proj"
    proj.mkdir()
    row = versions.Row("w1", "serial-build", str(proj), "1", "2", "behind", scope="project")
    (macs.w1 / "ps.txt").write_text(" 9 claude --print x\n")
    (macs.w1 / "cwd.9").write_text(str(macs.root))
    assert fix.driver_in_the_way(row) is None
    (macs.w1 / "cwd.9").write_text(str(proj / "sub"))
    assert "driver" in fix.driver_in_the_way(row)


def test_a_driver_outside_the_stand_in_process_list_is_not_seen(macs):
    planted = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "claude", "-p"])
    try:
        assert fix.drivers("w1") == []
    finally:
        planted.kill()
        planted.wait()


def test_a_lane_copy_cut_off_leaves_the_old_runner(macs, monkeypatch):
    (macs.root / "bin" / "ssh").write_text("#!/bin/sh\nhead -c 10 >/dev/null\necho 'Connection reset' >&2\nexit 255\n")
    (macs.root / "bin" / "ssh").chmod(0o755)
    monkeypatch.delenv("FLEET_TRANSPORT")
    with pytest.raises(fix.Failed, match="Connection reset"):
        fix.lane_install("w1", b"new")
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    lane = macs.w1 / ".fleet" / "bin" / "lane"
    assert lane.read_text() == OLD_LANE
    script = 'cd "$HOME" && ./.fleet/bin/lane features'
    assert remote.run_script("w1", script).stdout.decode().strip() == "scoped-secrets"


def test_a_short_lane_copy_is_refused(macs):
    res = remote.run("w1", ["/bin/sh", "-c", "exit 0"])
    assert res.returncode == 0
    with pytest.raises(fix.Failed):
        real = remote.run
        try:
            remote.run = lambda host, argv, stdin=None, timeout=30: real(host, argv, stdin=stdin[:3], timeout=timeout)
            fix.lane_install("w1", b"a whole runner")
        finally:
            remote.run = real
    assert (macs.w1 / ".fleet" / "bin" / "lane").read_text() == OLD_LANE


def test_an_offline_worker_is_reported_and_placed_again_once_back(macs, monkeypatch, capsys):
    real = remote.run_script

    def down(host, script, **kw):
        raise subprocess.TimeoutExpired("ssh", 1)

    monkeypatch.setattr(remote, "run_script", down)
    assert doctor_fix() == 0
    assert "Left alone: Claude Code on w1: offline" in capsys.readouterr().out
    monkeypatch.setattr(remote, "run_script", real)
    assert free()
    assert doctor_fix() == 0 and claude_version(macs.w1) == "2.0.0"


def test_pin_puts_it_back_and_fix_fleet_up_and_update_leave_it(macs, capsys, monkeypatch):
    assert doctor_fix() == 0
    old = next(h for h in fix.history() if h["item"] == "lane-runner")["from"]
    assert fix.run(args(fix=False, pin=f"lane={old}", only="w1"), up=None) == 0
    assert fix.run(args(fix=False, pin="claude-code=1.0.0", only="w1"), up=None) == 0
    lane = macs.w1 / ".fleet" / "bin" / "lane"
    assert lane.read_text() == OLD_LANE and claude_version(macs.w1) == "1.0.0"
    settings = macs.w1 / ".claude" / "settings.json"
    assert json.loads(settings.read_text())["env"]["DISABLE_AUTOUPDATER"] == "1"
    rows = {r.item: r for r in fix.current_rows(config.load(), {"w1"})}
    assert rows["claude-code"].state == rows["lane-runner"].state == "pinned"
    assert rows["claude-code"].reason == versions.PINNED
    capsys.readouterr()
    assert doctor_fix() == 0
    assert "Left alone: Claude Code on w1 is pinned" in capsys.readouterr().out and lane.read_text() == OLD_LANE
    assert versions.lane_source("w1").read_text() == OLD_LANE  # what `fleet up` (deploy.py) installs
    for item in ("lane", "claude-code"):
        assert fix.run(args(fix=False, unpin=item, only="w1"), up=None) == 0
    assert "env" not in json.loads(settings.read_text()) or not json.loads(settings.read_text())["env"]
    assert versions.held() == {} and versions.lane_source("w1") == config.ROOT / "worker" / "lane"


def test_the_main_mac_refuses_a_pin_that_needs_a_setting(macs, capsys):
    assert fix.run(args(fix=False, pin="claude-code=1.0.0", only="this-mac"), up=None) == 1
    out = capsys.readouterr().out
    assert "pin-changes-claude-settings" in out and versions.held() == {}
    assert claude_version(macs.main) == "2.0.0" and not (macs.main / ".claude" / "settings.json").exists()


def test_fleet_update_leaves_a_pinned_fleet_alone(macs, monkeypatch, capsys):
    fix.save_held({versions.held_key(ME, "fleet-plugin"): {"version": "0.7.0"}})
    monkeypatch.setattr(update, "version_report", lambda root=config.ROOT, fetch=True: {
        "running": "0.7.0", "latest": "0.8.0", "latest_via": "test", "install": "plugin", "behind": True})
    monkeypatch.setattr(doctor, "run", lambda cfg, **kw: {"counts": {s: 0 for s in doctor.SEVERITY}, "hosts": [],
                                                         "findings": []})
    update.run(argparse.Namespace(check=True, only=None, yes=False, no_pull=False), up=None)
    out = capsys.readouterr().out
    assert "pinned by fleet doctor --pin" in out and "doctor --fix" not in out


def test_a_secret_is_never_in_the_fix_output(macs, capsys):
    secret = "sk-ant-oat01-PLANTED-SECRET-abcdefghijklmnop"
    (macs.w1 / ".claude").mkdir()
    (macs.w1 / ".claude" / "settings.json").write_text(json.dumps({"env": {"TOKEN": secret}}))
    (macs.w1 / ".fleet" / "secrets.env").write_text(f"export T={secret}\n")
    assert doctor_fix() == 0
    assert secret not in capsys.readouterr().out + (versions.state_dir() / "history.jsonl").read_text()


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("git", 1), OSError("no git")])
def test_a_pull_that_never_answers_is_one_failed_item(macs, monkeypatch, capsys, error):
    """Both commands that pull fleet's checkout carry on: `doctor --fix` with the workers, `fleet update` with its rollout."""
    monkeypatch.setattr(versions, "checkout_row", lambda: versions.Row(ME, "fleet", "", "1.0.0", "2.0.0", "behind"))
    monkeypatch.setattr(update, "checkout_state", lambda root, fetch=True: {
        "dirty": False, "branch": "main", "path": str(root), "upstream": "origin/main", "behind": 1, "fetched": True})
    real = update._git

    def git(root, *a, **kw):
        if a[0] == "pull":
            raise error
        return real(root, *a, **kw)

    monkeypatch.setattr(update, "_git", git)
    assert doctor_fix() == 1
    assert claude_version(macs.w1) == "2.0.0" and "failed   fleet on this Mac" in capsys.readouterr().out
    monkeypatch.setattr(update, "version_report", lambda root=config.ROOT, fetch=True: {
        "running": "1", "latest": "2", "latest_via": "test", "install": "checkout", "behind": True,
        "checkout": update.checkout_state(root)})
    monkeypatch.setattr(doctor, "run", lambda cfg, **kw: {"counts": {s: 0 for s in doctor.SEVERITY}, "hosts": [],
                                                         "findings": []})
    ups = []
    update.run(argparse.Namespace(check=False, only=None, yes=True, no_pull=False), up=lambda a: ups.append(a) or 0)
    assert len(ups) == 1


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("ssh", 1), OSError("no route"), ValueError("garbled")])
def test_one_workers_trouble_does_not_stop_the_next(macs, monkeypatch, error):
    make_mac(macs.w1.parent / "w2")
    monkeypatch.setattr(mesh, "load_known", lambda: {n: {"hostname": n, "ip": None, "user": "x"} for n in ("w1", "w2")})
    real = fix.lock_worker

    def lock(cfg, host, fresh=False):
        if host == "w1":
            raise error
        return real(cfg, host)

    monkeypatch.setattr(fix, "lock_worker", lock)
    assert doctor_fix() == 1
    assert claude_version(macs.w1) == "1.0.0" and claude_version(macs.w1.parent / "w2") == "2.0.0"


@pytest.mark.parametrize("changed,item", [("fleet", "fleet-plugin"), ("fleet", "claude-code"), ("fleet", "lane-runner"),
                                          ("fleet-plugin", "claude-code"), ("fleet-plugin", "lane-runner")])
@pytest.mark.parametrize("then", ["behind", "current", "unknown", "gone"])
def test_everything_planned_before_the_restart_has_a_result(macs, monkeypatch, capsys, changed, item, then):
    """`changed` is what restarts the fix; `item` was planned with it and reads `then` in the new process."""
    mac = "w1" if item == "lane-runner" else ME
    rows = {i: versions.Row(m, i, "", "1.0.0", "2.0.0", "behind") for i, m in ((changed, ME), (item, mac))}
    monkeypatch.setattr(fix, "current_rows", lambda cfg, only: list(rows.values()))
    changes = []

    def change(row):
        changes.append(row["item"])
        rows[row["item"]] = versions.Row(row["mac"], row["item"], "", "2.0.0", "2.0.0", "current")
        return {"row": row, "status": "done", "why": ""}

    monkeypatch.setattr(fix, "pull_fleet", lambda r: change(dict(r.__dict__)))
    monkeypatch.setattr(fix, "run_step", lambda step, up: change(step["row"]))
    monkeypatch.setattr(fix, "run_child", lambda host, fd, steps: [change(s["row"]) for s in steps])
    monkeypatch.setattr(fix, "new_plugin_cli", lambda: "/new/fleet")

    class Restarted(Exception):
        pass

    def execv(exe, argv):
        raise Restarted

    monkeypatch.setattr(fix.os, "execv", execv)
    monkeypatch.setenv("FLEET_FIX_LOCK_FD", "")
    monkeypatch.setenv(fix.REEXEC, "")
    with pytest.raises(Restarted):
        doctor_fix()
    planned = [x.strip().partition(":")[0] for x in capsys.readouterr().out.splitlines() if "1.0.0 → 2.0.0" in x]
    if then == "gone":
        del rows[item]
    elif then != "behind":
        rows[item] = versions.Row(mac, item, "", "2.0.0", "", then, "why" if then == "unknown" else "")
    os.environ.pop("FLEET_FIX_LOCK_FD", None)
    doctor_fix()
    result = capsys.readouterr().out.partition("Result:")[2]
    assert len(planned) == 2 and all(label in result for label in planned), result
    assert changes == ([changed, item] if then == "behind" else [changed])


# The background updater moves Claude Code on just before call number `at` of `claude` is answered, unless it is off.
SELF_UPDATE = r"""
n = int(open(home + "/calls").read()) if os.path.exists(home + "/calls") else 0
open(home + "/calls", "w").write(str(n + 1))
try:
    off = json.load(open(home + "/.claude/settings.json"))["env"]["DISABLE_AUTOUPDATER"]
except (OSError, KeyError, ValueError):
    off = ""
if n >= <at> and not off and d["version"] < "<to>" and not os.path.exists(home + "/moved") and a[:1] != ["install"]:
    d["version"] = "<to>"
    save()
    open(home + "/moved", "w").write("")
if a[:1] == ["--version"]:
    print(d["version"] + " (Claude Code)")
    sys.exit(0)
"""


def self_updating(macs, at: int, to: str):
    head, tail = CLAUDE.split('if a[:1] == ["--version"]:', 1)
    text = head + SELF_UPDATE.replace("<at>", str(at)).replace("<to>", to) + 'if a[:1] == ["--version"]:' + tail
    (macs.root / "bin" / "claude").write_text(text)


@pytest.mark.parametrize("to", ["3.0.0", "1.5.0"])
@pytest.mark.parametrize("at", range(9))
def test_fix_never_puts_a_self_updated_claude_code_back(macs, at, to):
    """Wherever the self-update lands, a newer version stays and an older one still gets the latest."""
    self_updating(macs, at, to)
    assert doctor_fix(only="w1") == 0
    moved = (macs.w1 / "moved").exists()
    assert claude_version(macs.w1) == ("3.0.0" if moved and to == "3.0.0" else "2.0.0")


@pytest.mark.parametrize("at", range(9))
def test_a_pin_holds_wherever_a_self_update_lands(macs, at):
    make_mac(macs.w1, version="2.0.0")
    self_updating(macs, at, "3.0.0")
    assert fix.run(args(fix=False, pin="claude-code=1.0.0", only="w1"), up=None) == 0
    assert claude_version(macs.w1) == "1.0.0"
