"""Every way `fleet test` starts work on this Mac on its own asks the load first.

The whole run falling back here, a shard whose hand-off fails, and held shards no worker can take all wait for
the load or exit 120 main_mac_busy; none starts here while the Mac is over its limit. `--here` alone skips it.
"""

import pytest

from fleet_lib import cli, config, testrun
from fleet_lib.place import Decision
from test_fleet_test import RUNNER, suite  # noqa: F401  (fixture)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


def _no_worker_fits(suite, monkeypatch):
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: Decision(None, "no host fits", [], {"w1": "on battery"},
                                                                       {"w1": "misfit"}))
    return [], "main_mac_busy"


def _hand_off_refused(suite, monkeypatch):
    (suite.parent / "hosts" / "w2" / ".fleet" / "bin" / "lane").unlink()
    return ["--collect-local"], "runs here: hand-off to w"


def _held_shards_no_worker_takes(suite, monkeypatch):
    def hold_all(self):
        self._pack(self.wanted)
        for s in self.shards:
            s.state = "held"
        return len(self.shards)
    monkeypatch.setattr(testrun.Run, "place", hold_all)
    monkeypatch.setattr(testrun.Run, "_try_place", lambda self, pieces, fresh, first=False: ("here", "none fits", False))
    return ["--collect-local"], "held shard(s) run here"


@pytest.mark.parametrize("setup", [
    _no_worker_fits,
    pytest.param(_hand_off_refused, marks=needs_tmux),
    _held_shards_no_worker_takes,
], ids=["whole-run", "shard-hand-off-refused", "held-shards"])
def test_a_busy_mac_starts_no_test_work_here(setup, suite, monkeypatch, capsys):  # noqa: F811
    flags, reached = setup(suite, monkeypatch)
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")  # over 1.5 per core on 8 cores
    capsys.readouterr()
    rc = cli.main(["test", "--interval", "0.2", "--runner", RUNNER, "--shards", "2", "--wait-max", "0", *flags,
                   "--", "-m", "not serial", "tests"])
    _, err = capsys.readouterr()
    assert reached in err, err[-600:]  # the run did come to the path that starts work here
    here = list(config.TEST_RUNS.glob(f"*{config.NOINDEX}/shard-*/payload/files"))
    assert (rc, here) == (120, []), err[-600:]
    assert "FLEET-ERROR 120 main_mac_busy" in err
