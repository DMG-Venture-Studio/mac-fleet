"""Red: `fleet stop` on a detached job that is over kills whatever process now has its old number.

A job's record keeps the id of its background process for good, and `fleet stop` signals that id without asking
whether the job is still running. macOS hands ids out again (at the latest after a restart), so stopping an old
handle can end an unrelated program of the user's. The job's lock file, free here, already says it is over.
"""

import json
import shutil
import subprocess
import time

import pytest

from fleet_lib import cli, config, events


@pytest.mark.parametrize("kind,pid_key", [("local", "wrapper_pid"), ("waiting", "placer_pid")])
def test_stopping_a_job_that_is_over_signals_nothing(kind, pid_key):
    handle = f"red3-over-{kind}"
    d = config.STATE / "detached" / handle
    d.mkdir(parents=True)
    other = subprocess.Popen(["sleep", "120"])  # the user's own program, now under the ended job's old id
    try:
        (d / "record.json").write_text(json.dumps({
            "handle": handle, "kind": kind, "command": "true", "run": "true", "snapshot": "0" * 40, "host": "local",
            "keep": False, "cpus": 1, "created": events.now_iso(), "started_ts": time.time() - 3600, "why": "",
            pid_key: other.pid}))
        (d / "lock").write_text("")
        (d / "rc").write_text(json.dumps({"rc": 0 if kind == "local" else 120, "state": "nothing_fits", "error": "",
                                          "ended": events.now_iso(), "ended_at": time.time() - 3000}))
        cli.main(["stop", handle])
        try:
            ended = other.wait(3)
        except subprocess.TimeoutExpired:
            ended = None
        assert ended is None, f"`fleet stop` on an ended job killed an unrelated process (exit {ended})"
    finally:
        other.kill()
        other.wait()
        shutil.rmtree(d)
