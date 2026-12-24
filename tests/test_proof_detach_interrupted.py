"""tests/proof_detach.sh interrupted during any of its four starts stops every job it had started.

A stand-in `fleet` plays the whole proof, records every call and holds one start open while the signal lands.
Each signal goes to the whole process group, as from a terminal that closes or takes Ctrl-C, or from a tool that
ends a command with all its children; SIGTERM also to the script alone, as from `kill`."""

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

import reap

ROOT = Path(__file__).resolve().parent.parent

FAKE = r"""#!/bin/sh
here=$(cd "$(dirname "$0")" && pwd)
echo "$*" >>"$here/calls"
case "$*" in
  "status --json") echo '{"lanes_for_new_caller": {"free": 9}}' ;;
  "lanes --json") echo '[{"id":"job-1","host":"w1","state":"done"},{"id":"job-2","host":"w1","state":"failed"}]' ;;
  "exec --detach"*)
    n=$(grep -c '^exec --detach' "$here/calls")
    if [ "$n" = "$HOLD_START" ]; then
      : >"$here/starting"
      HOLD
    fi
    echo 'running here instead' >&2
    echo "job-$n" ;;
  "wait --any --timeout 35m not-a-handle"*) echo 'unknown handle not-a-handle' >&2; echo short ;;
  "wait --any --timeout 35m job-1 job-2") echo medium; exit 7 ;;
  "wait --any --timeout 35m job-1") echo long ;;
  "wait --any --timeout 35m job-3") echo short ;;
  "wait not-a-handle") echo FLEET-ERROR >&2; exit 125 ;;
esac
exit 0
"""


SIGNALS = [signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM]


def _default_signals():  # a suite run in the background ignores some, and a shell can't trap those then
    for sig in SIGNALS:
        signal.signal(sig, signal.SIG_DFL)


@pytest.mark.parametrize("sig,group", [*((s, True) for s in SIGNALS), (signal.SIGTERM, False)],
                         ids=["terminal-closed", "ctrl-c", "ctrl-backslash", "group-term", "term"])
@pytest.mark.parametrize("start", [1, 2, 3, 4], ids=["long", "medium", "short", "here"])
def test_every_job_started_is_stopped(tmp_path, start, sig, group):
    (tmp_path / "tests").mkdir()
    shutil.copy(ROOT / "tests" / "proof_detach.sh", tmp_path / "tests")
    (tmp_path / "fleet").write_text(FAKE.replace("HOLD\n", reap.hold(tmp_path / "go", 0.1) + "\n"))
    (tmp_path / "fleet").chmod(0o755)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with open(tmp_path / "out", "w") as out:
        proc = subprocess.Popen(["sh", str(tmp_path / "tests" / "proof_detach.sh")], stdout=out, stderr=out,
                                start_new_session=True,
                                preexec_fn=_default_signals,
                                env={**os.environ, "TMPDIR": str(tmp_path), "HOLD_START": str(start)})
    try:
        end = time.time() + 60
        while not (tmp_path / "starting").exists():
            assert time.time() < end and proc.poll() is None, (tmp_path / "out").read_text()
            time.sleep(0.05)
        os.killpg(proc.pid, sig) if group else proc.send_signal(sig)
        time.sleep(0.3)
        (tmp_path / "go").touch()
        assert proc.wait(60) == 130, (tmp_path / "out").read_text()
    finally:
        (tmp_path / "go").touch()
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    calls = (tmp_path / "calls").read_text().splitlines()
    assert [f"stop job-{n}" for n in range(1, start + 1) if f"stop job-{n}" not in calls] == [], calls
    assert not [c for c in calls if c.startswith("exec --detach")][start:], "it went on starting jobs"
