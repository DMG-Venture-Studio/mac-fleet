"""Red: stopping a lane that has ended stops another, running lane whose name begins the same.

The lane runner looks its tmux session up with `-t lane-<id>`, and tmux falls back to the one session whose name
starts with that text. With `build` ended and `build-docs` still running on the same worker, `lane-build` finds
`lane-build-docs`: `fleet stop build` sends it Ctrl-C and ends its session. By the same lookup `lane_active` holds
the ended lane's slot and ports, while the probe, which compares whole names, does not count it.
"""

import subprocess
import time

from fleet_lib import cli, config, lanes
from test_offload import _wait as wait_lane
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_stopping_an_ended_lane_leaves_the_running_one_alone(worker, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(worker)
    cfg = config.load()
    for handle, command in (("red3build-docs", "sleep 120"), ("red3build", "exit 3")):
        rc = cli.main(["exec", "--detach", "-q", "--host", "w1", "--id", handle, "--", command])
        assert rc == 0, capsys.readouterr().err
    wait_lane(cfg, "red3build", {"failed"}, timeout=60)
    wait_lane(cfg, "red3build-docs", {"running"}, timeout=60)
    end = time.time() + 30  # the ended lane's own session closes just after its result is written
    while time.time() < end:
        names = subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True)
        if "lane-red3build" not in names.stdout.splitlines():
            break
        time.sleep(0.1)
    try:
        cli.main(["stop", "red3build"])  # whatever it answers, it is about the ended lane only
        lanes.reconcile(cfg)
        state = lanes.get("red3build-docs")["state"]
        assert state == "running", f"`fleet stop red3build` left red3build-docs {state}"
    finally:
        cli.main(["stop", "red3build-docs"])
