"""Red: a lane still unpacking its payload when its worker is probed is counted by nobody.

`lane start` makes the lane's folder, unpacks the payload from SSH, and only then writes `state=starting`. A probe in
between lists the folder, so the driver takes the lane as counted, while the worker's own count needs a session or a
`starting` status and has neither. Until the next probe (up to `probe_max_age_s`) the taken lane is offered again.
"""

import os
import shutil
import threading
import time

import reap
from fleet_lib import config, lanes, probe
from test_offload import worker  # noqa: F401  (fixture)

LID = "red4-unpack"


def test_a_lane_unpacking_its_payload_is_counted(worker, tmp_path, monkeypatch):  # noqa: F811
    held, go = tmp_path / "held", tmp_path / "go"
    shims = tmp_path / "shims"
    shims.mkdir()
    (shims / "tar").write_text(f'#!/bin/sh\n: >"{held}"\n{reap.hold(go, 0.05)}\nexec "{shutil.which("tar")}" "$@"\n')
    (shims / "tar").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    cfg = config.load()
    job = {"repo": str(worker), "command": "true"}
    with lanes.lock():
        lanes.reserve(job, "w1", "test", LID)  # as `fleet exec` does before it hands off
    start = threading.Thread(target=lanes.dispatch, args=(cfg, job, "w1", "test", LID))
    start.start()
    try:
        end = time.time() + 30
        while not held.exists():
            assert time.time() < end, "the start never got to its payload"
            time.sleep(0.02)
        view = probe.probe_host("w1", cfg)
        beside = lanes.pending_by_host(time.time(), [view]).get("w1", 0)
        assert view["reachable"], view
        assert view["lanes_running"] + beside == 1, \
            f"one lane is taken: the worker counted {view['lanes_running']}, the driver added {beside}"
    finally:
        go.touch()
        start.join(60)
        lanes._path(LID).unlink(missing_ok=True)
