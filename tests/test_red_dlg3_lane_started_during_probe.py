"""Red: a lane started while a probe is out is counted by nobody, so `fleet status` offers it again.

A probe asks every worker at once and stamps the result with the time the last one answered. A lane started after
its worker answered but before that stamp is not in the worker's count, and is older than the stamp, so it is not
added on top either. With one worker off (its SSH call takes seconds to give up), that gap is seconds long: the
other worker's last lane is taken, yet the figure says a new caller may take one and placement gives it out.
"""

import json
import subprocess
import threading
import time

from fleet_lib import cli, config, lanes, mesh, probe, remote, status
from test_offload import worker  # noqa: F401  (fixture)


def test_a_lane_started_during_the_probe_is_counted(worker, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # on a worker, `fleet status` would only say it is one
    known = mesh.load_known()
    mesh.save_known({**known, "w2": {"hostname": "fleet-w2", "ip": "100.64.0.22", "user": "me"}})
    for name in ("w1", "w2"):
        (config.HOSTS / f"{name}.json").parent.mkdir(parents=True, exist_ok=True)
        (config.HOSTS / f"{name}.json").write_text(json.dumps({"profile": {"lanes": 1, "role": "worker"}}))
    answered, real = threading.Event(), remote.run_script
    job = {"title": "taken", "command": "true", "repo": str(worker), "needs": {"cpus": 1}}

    def run_script(host, script, timeout=20, connect_timeout=6):
        if host == "w1":
            res = real(host, script, timeout=60)
            answered.set()
            return res
        assert answered.wait(60)  # w2 is off: w1 has long answered when this call gives up
        with lanes.lock():
            lanes.reserve(job, "w1", "test", "red3-during")
        time.sleep(1.5)
        raise subprocess.TimeoutExpired("ssh", timeout)

    monkeypatch.setattr(remote, "run_script", run_script)
    monkeypatch.setenv("FLEET_HOSTNAME_OVERRIDE", "driver")
    try:
        cfg = config.load()
        views = {v["name"]: v for v in probe.probe_all(cfg)}
        assert views["w1"]["reachable"] and views["w1"]["lanes_running"] == 0
        figure = status.summary(str(worker))["lanes_for_new_caller"]
        placed = cli._decide(cfg, {**job, "title": "next"}, False)
        assert (figure["free"], placed.host) == (0, None), \
            f"w1's one lane is taken, yet the figure is {figure} and placement gives {placed.host}"
    finally:
        lanes.release("red3-during")
        config.PROBE.unlink(missing_ok=True)
        for name in ("w1", "w2"):
            (config.HOSTS / f"{name}.json").unlink(missing_ok=True)
