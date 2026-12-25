"""Red: a lane whose session opens while its worker is being probed is counted by nobody.

The probe reads the list of sessions first and the `starting` folders after it. A lane that goes from starting to
running in between is in neither: no session in the list, no `starting` status by then. Its folder was listed, so the
driver takes it as counted, and until the next probe the taken lane is offered again.
"""

import os
import shutil
import time

import reap
from fleet_lib import config, lanes, probe, remote
from test_offload import worker  # noqa: F401  (fixture)

LID = "red4-opening"


def test_a_lane_that_starts_running_during_the_probe_is_counted(worker, tmp_path, monkeypatch):  # noqa: F811
    folder = remote.fake_home("w1") / ".fleet" / "lanes" / LID
    folder.mkdir(parents=True)
    now = int(time.time())
    (folder / "status").write_text(f"state=starting\ncreated_epoch={now}\n")
    opened = tmp_path / "opened"
    shims = tmp_path / "shims"
    shims.mkdir()
    # The worker's tmux: no session the first time it is asked; the lane's session opens right after that answer.
    (shims / "tmux").write_text(f"""#!/bin/sh
case "$1" in
  list-sessions)
    [ ! -e "{opened}" ] || {{ echo "lane-{LID}"; exit 0; }}
    printf 'state=running\\ncreated_epoch={now}\\n' >"{folder}/status"
    : >"{opened}"
    exit 1 ;;
  has-session) [ -e "{opened}" ] ;;
esac
""")
    (shims / "tmux").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    lanes.save({"id": LID, "host": "w1", "state": "starting", "created_ts": time.time() - 2, "title": "t",
                "command": "true", "repo_name": "r", "repo_path": None, "needs": {}, "lease_until": time.time() + 900})
    try:
        view = probe.probe_host("w1", config.load())
        beside = lanes.pending_by_host(time.time(), [view]).get("w1", 0)
        assert view["reachable"] and opened.exists(), view
        assert view["lanes_running"] + beside == 1, \
            f"one lane is taken: the worker counted {view['lanes_running']}, the driver added {beside}"
    finally:
        lanes._path(LID).unlink(missing_ok=True)
        shutil.rmtree(folder, ignore_errors=True)
