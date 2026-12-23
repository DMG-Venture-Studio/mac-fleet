"""Red: two `fleet exec --detach` runs started here back to back must count each other against this Mac's load.

The load check adds fleet's own local runs from the last 60 s on top of load1, because load1 has not caught up
with them yet. A detached job's record is written under the pid of the `fleet exec` process that admitted it,
which exits as soon as it prints the handle; the next caller then skips that record as dead, so the job's
threads never count and a second detached job starts on a Mac it would push over the limit.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(state: Path, conf: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("FLEET_")}
    env.update(FLEET_STATE=str(state), FLEET_CONFIG=str(conf), FLEET_TEST_LOAD="5.0/8", FLEET_NO_WATCH="1",
               FLEET_NOTIFY="0", FLEET_TRANSPORT="local", FLEET_FAKE_HOME=str(state.parent / "hosts"),
               PYTHONPATH=str(ROOT))
    return env


def _detach(repo: Path, env: dict, handle: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "fleet_lib", "exec", "--detach", "--wait-max", "0", "--cpus", "8",
                           "--id", handle, "--", "sleep 30"], cwd=repo, env=env, capture_output=True, text=True,
                          timeout=120)


def _stop_all(state: Path) -> None:
    end = time.time() + 10
    for rec in (state / "detached").glob("*/record.json"):
        pid = None
        while time.time() < end:
            try:
                pid = json.loads(rec.read_text()).get("wrapper_pid")
            except (OSError, ValueError):
                pid = None
            if pid:
                break
            time.sleep(0.1)
        if pid:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass


def test_second_detached_run_counts_the_first(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "known.json").write_text("{}\n")  # no workers: both jobs fall back to this Mac
    conf = tmp_path / "fleet.toml"
    conf.write_text("")  # the default limit, 1.5 per core: 12.0 on 8 cores
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    (repo / "a.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    env = _env(state, conf)
    try:
        first = _detach(repo, env, "first")
        assert first.returncode == 0, first.stderr  # load 5.0 + 0 is within 12.0: it starts here
        second = _detach(repo, env, "second")
        # load 5.0 plus the first job's 8 threads is 13.0, over 12.0: the second must be refused, not started
        assert second.returncode == 120, (
            f"second detached job started on a Mac the first already filled (rc={second.returncode}, "
            f"out={second.stdout!r}, err={second.stderr!r})")
        assert "main_mac_busy" in second.stderr
    finally:
        _stop_all(state)
