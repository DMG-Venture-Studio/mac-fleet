"""`--fix` updates fleet's checkout, restarts on the new code, and must still update the fleet plugin on the main Mac."""

import json
import os

import pytest

from fleet_lib import fix, versions
from test_fix import ME, doctor_fix, macs, make_mac  # noqa: F401 - macs is the fixture


def test_the_plugin_here_is_still_updated_after_the_restart(macs, monkeypatch, capsys):  # noqa: F811
    make_mac(macs.main, version="2.0.0", plugin="1.0.0", lane=False)
    fleet = versions.Row(ME, "fleet", "", "1.0.0", "2.0.0", "behind")

    def pull(row):
        fleet.version, fleet.state = "2.0.0", "current"
        return {"row": {**row.__dict__, "version": "1.0.0", "state": "behind"}, "status": "done", "why": ""}

    class Restarted(Exception):
        pass

    def execv(exe, argv):
        raise Restarted

    monkeypatch.setattr(versions, "checkout_row", lambda: fleet)
    monkeypatch.setattr(fix, "pull_fleet", pull)
    monkeypatch.setattr(fix.os, "execv", execv)
    with pytest.raises(Restarted):
        doctor_fix()
    # What the new process does: the same command, with the results so far in its environment.
    os.environ.pop("FLEET_FIX_LOCK_FD", None)  # the first process's lock went with it here
    doctor_fix()
    out = capsys.readouterr().out
    plugin = json.loads((macs.main / "claude.json").read_text())["plugins"][0]["version"]
    assert plugin == "2.0.0", f"the fleet plugin here is still behind and the result does not say so:\n{out}"
