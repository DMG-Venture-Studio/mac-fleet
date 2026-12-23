"""A run fleet starts here keeps counting against this Mac's load while it runs, whichever process started it.

The load check adds the CPU threads of fleet's own recent local runs, which load1 does not show yet. A detached
job outlives the process that admitted it (`fleet exec`, or the placer of a waiting job), so its record must
follow the job. Each entry point is run, its starter has exited, and the next caller must count the job.
"""

import json
import os
import time

import pytest

from fleet_lib import cli, config, detach, local
from test_detach import nowhere  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)
from test_fleet_test import suite  # noqa: F401  (fixture)

SITE = '''
import os
if os.environ.get("TEST_LOAD_FILE"):
    import fleet_lib.local as _local
    def _from_file():
        a, b = open(os.environ["TEST_LOAD_FILE"]).read().split("/")
        return float(a), int(b)
    _local.read_load = _from_file
'''


def _pid_alive(pid) -> bool:
    try:  # the placer, or the wrapper this process started, is a child here: reap it so it is not a zombie
        if os.waitpid(int(pid), os.WNOHANG)[0]:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def _until(cond, what: str, timeout: float = 30) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.1)
    pytest.fail(f"timed out waiting for {what}")


def _start_falling_back(handle: str, tmp_path, monkeypatch) -> None:
    rc = cli.main(["exec", "--detach", "-q", "--wait-max", "0", "--cpus", "4", "--id", handle, "--", "sleep 30"])
    assert rc == 0


def _start_through_the_placer(handle: str, tmp_path, monkeypatch) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITE)
    load = tmp_path / "load"
    load.write_text("14.0/8")  # over 12.0: the job waits in its placer
    monkeypatch.setenv("TEST_LOAD_FILE", str(load))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(site), os.environ.get("PYTHONPATH")])))
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    config.PROBE.unlink(missing_ok=True)
    rc = cli.main(["exec", "--detach", "-q", "--wait-max", "1m", "--interval", "0.1", "--cpus", "4", "--id", handle,
                   "--", "sleep 30"])
    assert rc == 0
    placer = detach.record(handle)["placer_pid"]
    load.write_text("1.0/8")
    _until(lambda: (detach.record(handle) or {}).get("kind") == "local" and not _pid_alive(placer),
           "the placer to start the job here and exit")


@pytest.mark.parametrize("start", [_start_falling_back, _start_through_the_placer],
                         ids=["exec-detach-falls-back-here", "placer-starts-here"])
def test_a_detached_local_job_counts_after_its_starter_exits(start, nowhere, tmp_path, monkeypatch,  # noqa: F811
                                                              capsys):
    for f in (config.STATE / "local-jobs").glob("*.json"):
        f.unlink()
    handle = f"rec-{start.__name__.strip('_')}"
    start(handle, tmp_path, monkeypatch)
    _until(lambda: (detach.record(handle) or {}).get("wrapper_pid"), "the wrapper to start")
    wrapper = detach.record(handle)["wrapper_pid"]
    # Every record left belongs to a live process other than this one (the caller counting from here)
    recs = [json.loads(f.read_text()) for f in (config.STATE / "local-jobs").glob("*.json")]
    assert [r["pid"] for r in recs] == [wrapper]
    assert local.recent_local_threads() == 4
    assert cli.main(["stop", handle]) == 0
    _until(lambda: not _pid_alive(wrapper), "the job to stop")
    assert local.recent_local_threads() == 0


def test_shards_started_here_by_one_process_add_up():
    import subprocess
    from fleet_lib import lanes
    for f in (config.STATE / "local-jobs").glob("*.json"):
        f.unlink()
    starter = subprocess.Popen(["sleep", "60"])  # another live process: this one's own record is not counted
    try:
        with lanes.lock():
            local.record_local_run(3, pid=starter.pid)
            local.record_local_run(2, pid=starter.pid)
        assert local.recent_local_threads() == 5
    finally:
        starter.kill()
        starter.wait()
        for f in (config.STATE / "local-jobs").glob(f"{starter.pid}.*.json"):
            f.unlink()


def _admit_direct(cpus: int) -> None:
    from fleet_lib import loadguard
    loadguard.admit(cpus, 0, lambda _: None, interval=0.05)


def _admit_as_test_shard(cpus: int) -> None:
    """A `fleet test` shard falling back here: held, or its worker refused the hand-off; both go through _admit_here."""
    from types import SimpleNamespace

    from fleet_lib import testrun
    run = SimpleNamespace(wait_max=0, waited_s=0, note=lambda _: None, args=SimpleNamespace(interval=0.05), cfg=None)
    testrun.Run._admit_here(run, cpus)


def _refused(start, cpus: int) -> bool:
    from fleet_lib import loadguard, testrun
    try:
        start(cpus)
    except (loadguard.MainMacBusy, testrun.TestRunError):
        return True
    return False


ENTRIES = {"admit": _admit_direct, "test-shard": _admit_as_test_shard}


@pytest.mark.parametrize("second", ENTRIES, ids=lambda k: f"then-{k}")
@pytest.mark.parametrize("first", ENTRIES, ids=lambda k: f"first-{k}")
@pytest.mark.parametrize("load, cpus, refused", [
    ("11.5/8", 1, True),   # limit 12.0: the second check reads 11.5 + the first's 1 = 12.5, over: it must not start
    ("10.0/8", 1, False),  # the second reads 10.0 + 1 = 11.0, within the limit: both start
    ("10.5/8", 2, True),   # the second reads 10.5 + 2 = 12.5, over: it must not start
])
def test_a_process_counts_its_own_runs_just_started_here(first, second, load, cpus, refused, monkeypatch):
    """Every pair of entry points by which one process starts two runs here in a row: the second check counts the first."""
    for f in (config.STATE / "local-jobs").glob("*.json"):
        f.unlink()
    monkeypatch.setenv("FLEET_TEST_LOAD", load)
    assert not _refused(ENTRIES[first], cpus)
    assert local.recent_local_threads() == cpus
    assert _refused(ENTRIES[second], cpus) is refused
    assert local.recent_local_threads() == (cpus if refused else 2 * cpus)


# ---------- a run that stops leaves no record behind ----------

def _exec_here(rc: int):
    def go(capsys) -> None:
        assert cli.main(["exec", "--wait-max", "0", "--", f"exit {rc}"]) == rc
    return go


def _exec_detached_here(how: str):
    def go(capsys) -> None:
        handle = f"end-{how}"
        assert cli.main(["exec", "--detach", "-q", "--wait-max", "0", "--id", handle, "--",
                         "sleep 30" if how == "stopped" else "exit 3"]) == 0
        _until(lambda: (detach.record(handle) or {}).get("wrapper_pid"), "the wrapper to start")
        wrapper = detach.record(handle)["wrapper_pid"]
        if how == "stopped":
            assert cli.main(["stop", handle]) == 0
        _until(lambda: not _pid_alive(wrapper), "the job to end")
        cli.main(["wait", handle])
    return go


def _test_run_here(capsys) -> None:
    from test_fleet_test import RUNNER
    assert cli.main(["test", "--interval", "0.2", "--runner", RUNNER, "--shards", "1", "--wait-max", "0", "--",
                     "-m", "not serial", "tests"]) == 1  # the suite's one failing test


def _test_shards_held_here(capsys) -> None:
    from fleet_lib import testrun
    from test_fleet_test import RUNNER

    def hold_all(self):
        self._pack(self.wanted)
        for s in self.shards:
            s.state = "held"
        return len(self.shards)

    mp = pytest.MonkeyPatch()
    mp.setattr(testrun.Run, "place", hold_all)
    mp.setattr(testrun.Run, "_try_place", lambda self, pieces, fresh, first=False: ("here", "none fits", False))
    try:
        assert cli.main(["test", "--interval", "0.2", "--runner", RUNNER, "--shards", "2", "--wait-max", "0",
                         "--collect-local", "--", "-m", "not serial", "tests"]) == 1
    finally:
        mp.undo()


STOPS = {
    "exec-here-succeeds": (_exec_here(0), "nowhere"),
    "exec-here-fails": (_exec_here(3), "nowhere"),
    "exec-detach-here-ends": (_exec_detached_here("ended"), "nowhere"),
    "exec-detach-here-stopped": (_exec_detached_here("stopped"), "nowhere"),
    "test-run-here": (_test_run_here, "suite"),
    "test-shards-held-here": (_test_shards_held_here, "suite"),
}


@pytest.mark.parametrize("entry", STOPS)
def test_a_run_that_stopped_here_leaves_no_load_record(entry, request, monkeypatch, capsys):
    """Every way a run fleet admits here starts and stops: once it has stopped, nothing of it counts in the next check."""
    import shutil

    if entry.startswith("test-") and not shutil.which("tmux"):
        pytest.skip("needs tmux")
    start, fixture = STOPS[entry]
    request.getfixturevalue(fixture)
    if fixture == "suite":
        from fleet_lib import probe
        monkeypatch.setattr(probe, "cached", lambda *a, **k: [])  # no workers: the run is admitted here
    for f in (config.STATE / "local-jobs").glob("*.json"):
        f.unlink()
    monkeypatch.setenv("FLEET_TEST_LOAD", "1.0/8")
    start(capsys)
    assert sorted(p.name for p in (config.STATE / "local-jobs").glob("*.json")) == []
    assert local.recent_local_threads() == 0
