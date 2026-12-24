"""Red lane: tests/proof_detach.sh interrupted while it starts a job must still stop that job.

The shell runs its trap once `fleet exec --detach` has returned, so the job exists and its handle is known;
without a stop it holds a lane on a worker for up to 40 minutes. A stand-in `fleet` records every call.
"""

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import reap

ROOT = Path(__file__).resolve().parent.parent

FAKE = """#!/bin/sh
here=$(cd "$(dirname "$0")" && pwd)
echo "$*" >>"$here/calls"
case "$1" in
  status) echo '{"lanes_for_new_caller": {"free": 9}}' ;;
  exec) : >"$here/starting"
        HOLD
        echo job-1 ;;
esac
exit 0
"""


def test_a_job_being_started_when_the_proof_is_interrupted_is_stopped(tmp_path):
    (tmp_path / "tests").mkdir()
    shutil.copy(ROOT / "tests" / "proof_detach.sh", tmp_path / "tests")
    fake = tmp_path / "fleet"
    fake.write_text(FAKE.replace("HOLD\n", reap.hold(tmp_path / "go", 0.1) + "\n"))
    fake.chmod(0o755)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    proc = subprocess.Popen(["sh", str(tmp_path / "tests" / "proof_detach.sh")], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env={**os.environ, "TMPDIR": str(tmp_path)})
    try:
        end = time.time() + 30
        while not (tmp_path / "starting").exists():
            assert time.time() < end and proc.poll() is None, "the proof never started a job"
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        time.sleep(0.3)
        (tmp_path / "go").touch()
        proc.wait(60)
    finally:
        (tmp_path / "go").touch()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    calls = (tmp_path / "calls").read_text().splitlines()
    assert "stop job-1" in calls, calls
