"""Red: `fleet stop` on a waiting detached job can hang its placer forever, holding the driver-wide lane lock.

The placer's SIGTERM handler calls lanes.release(), which takes lanes.lock(). The placer itself takes that lock
on every look at this Mac's load (loadguard.admit) and every placement try. A SIGTERM that lands while the placer
holds the lock runs the handler inside the lock: flock on a second descriptor of the same file blocks against
the first, so the placer never exits. Its handle stays "waiting" for ever, and the lane lock it holds stops every
`fleet exec`, `fleet test` and `fleet lanes` on this Mac.

The window is as long as the load read inside the lock. On a busy Mac (the only time a placer waits on the load)
that read is slow; here it is made 2 s with a slow fake load read in the placer's own process, so the stop lands
inside the lock every time. Nothing in fleet_lib is changed.
"""

import json
import os
import signal
import time

from fleet_lib import cli, config, detach, lanes, wait
from test_detach import nowhere  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)

SITE = '''
import os, time
if os.environ.get("RED_DLG_SLOW_LOAD_S"):
    import fleet_lib.local as _local
    _read = _local.read_load
    def _slow_read():
        time.sleep(float(os.environ["RED_DLG_SLOW_LOAD_S"]))
        return _read()
    _local.read_load = _slow_read
'''


def test_stop_ends_a_placer_waiting_on_the_load(nowhere, monkeypatch, tmp_path, capsys):  # noqa: F811
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITE)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(site), os.environ.get("PYTHONPATH")])))
    monkeypatch.setenv("RED_DLG_SLOW_LOAD_S", "2")
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")  # over the 12.0 limit: the placer waits on the load
    config.PROBE.unlink(missing_ok=True)
    handle = "red-dlg-stop"
    capsys.readouterr()
    rc = cli.main(["exec", "--detach", "-q", "--wait-max", "5m", "--interval", "0.01", "--id", handle, "--", "true"])
    out, err = capsys.readouterr()
    assert (rc, out) == (0, f"{handle}\n"), err
    pid = detach.record(handle)["placer_pid"]
    try:
        end = time.time() + 30  # the placer says why it waits once its first load check found the Mac busy
        while time.time() < end and "busy" not in (detach.record(handle) or {}).get("why", ""):
            time.sleep(0.1)
        assert "busy" in detach.record(handle)["why"]
        time.sleep(0.5)  # now inside the next 2 s load read, under the lane lock
        assert cli.main(["stop", handle]) == 0
        capsys.readouterr()
        rc = cli.main(["wait", "--interval", "0.2", "--timeout", "15s", handle])  # a stop takes ~1 s
        err = capsys.readouterr().err
        assert rc == wait.STOPPED, f"fleet wait after fleet stop: rc={rc}; {err.strip()}"
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
