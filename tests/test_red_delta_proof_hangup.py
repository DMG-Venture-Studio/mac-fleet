"""Red lane: closing the terminal while tests/proof_detach.sh starts a job must still stop that job.

A closed terminal (or a dropped SSH session) sends SIGHUP to the whole process group, as Ctrl-C sends SIGINT.
"""

import os
import shutil
import signal
import subprocess
import time

from test_proof_detach_interrupted import FAKE, ROOT
import reap


def test_a_job_being_started_when_the_terminal_closes_is_stopped(tmp_path):
    (tmp_path / "tests").mkdir()
    shutil.copy(ROOT / "tests" / "proof_detach.sh", tmp_path / "tests")
    (tmp_path / "fleet").write_text(FAKE.replace("HOLD\n", reap.hold(tmp_path / "go", 0.1) + "\n"))
    (tmp_path / "fleet").chmod(0o755)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with open(tmp_path / "out", "w") as out:
        proc = subprocess.Popen(["sh", str(tmp_path / "tests" / "proof_detach.sh")], stdout=out, stderr=out,
                                start_new_session=True,
                                preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL),
                                env={**os.environ, "TMPDIR": str(tmp_path), "HOLD_START": "1"})
    try:
        end = time.time() + 60
        while not (tmp_path / "starting").exists():
            assert time.time() < end and proc.poll() is None, (tmp_path / "out").read_text()
            time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGHUP)
        time.sleep(0.3)
        (tmp_path / "go").touch()
        proc.wait(60)
    finally:
        (tmp_path / "go").touch()
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    calls = (tmp_path / "calls").read_text().splitlines()
    assert "stop job-1" in calls, (proc.returncode, calls)
