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
        (config.STATE / "local-jobs" / f"{starter.pid}.json").unlink(missing_ok=True)
