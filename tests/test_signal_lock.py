"""A signal handler that takes the lane lock must never wait on its own process.

The placer of a waiting detached job drops its reservation from its SIGTERM handler, under lanes.lock(), and the
signal can land at any point of the placer's own lock sections. Each case runs in a child process and must end.
"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from fleet_lib import lanes

ROOT = Path(__file__).resolve().parent.parent

CHILD = '''
import os, signal, sys
from fleet_lib import lanes
action, where = sys.argv[1], sys.argv[2]

def handler(*_):
    if action == "release":
        lanes.release("no-such-lane")
    else:
        with lanes.lock():
            pass
    os._exit(7)

signal.signal(signal.SIGTERM, handler)
if where == "outside":
    os.kill(os.getpid(), signal.SIGTERM)
elif where == "inside":
    with lanes.lock():
        os.kill(os.getpid(), signal.SIGTERM)
elif where == "nested":
    with lanes.lock():
        with lanes.lock():
            os.kill(os.getpid(), signal.SIGTERM)
'''


@pytest.mark.parametrize("where", ["outside", "inside", "nested"])
@pytest.mark.parametrize("action", ["release", "lock"])
def test_a_handler_taking_the_lock_ends_wherever_the_signal_lands(tmp_path, action, where):
    env = {**os.environ, "FLEET_STATE": str(tmp_path / "state"), "PYTHONPATH": str(ROOT)}
    try:
        res = subprocess.run([sys.executable, "-c", CHILD, action, where], env=env, capture_output=True, text=True,
                             timeout=20)
    except subprocess.TimeoutExpired:
        pytest.fail(f"the handler ({action}) waited on its own lock, signalled {where} it")
    assert res.returncode == 7, res.stderr


def test_two_threads_still_exclude_each_other():
    inside, overlap = [], []

    def work():
        for _ in range(20):
            with lanes.lock():
                inside.append(1)
                if len(inside) > 1:
                    overlap.append(1)
                time.sleep(0.001)
                inside.pop()

    ts = [threading.Thread(target=work) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert not overlap
