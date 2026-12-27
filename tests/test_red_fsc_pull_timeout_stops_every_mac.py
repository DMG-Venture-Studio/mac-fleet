"""The network goes while fleet's checkout is pulled: that item fails, and the workers are still updated."""

import subprocess

from fleet_lib import update, versions
from test_fix import ME, claude_version, doctor_fix, macs  # noqa: F401 - macs is the fixture


def test_a_pull_that_hangs_does_not_stop_the_other_macs(macs, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(versions, "checkout_row", lambda: versions.Row(ME, "fleet", "", "1.0.0", "2.0.0", "behind"))
    monkeypatch.setattr(update, "checkout_state", lambda root, fetch=True: {"dirty": False, "branch": "main"})
    real = subprocess.run

    def run(argv, *a, **kw):
        if "pull" in argv:
            raise subprocess.TimeoutExpired(argv, 120)
        return real(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    try:
        rc = doctor_fix()
    except subprocess.TimeoutExpired:
        rc = "the whole fix ended"
    assert claude_version(macs.w1) == "2.0.0", f"w1 was never updated: {rc}"
    assert rc == 1 and "failed" in capsys.readouterr().out
