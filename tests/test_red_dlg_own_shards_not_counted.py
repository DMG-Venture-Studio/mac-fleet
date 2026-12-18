"""Red: held shards that fall back here one by one do not count the shards their own run just started here.

Each shard's load check reads load1 plus the recent local runs of *other* processes only
(`recent_local_threads` skips this process's record), so with the load just under the limit every
held shard is admitted on the same reading: the run puts N shards on a Mac the first shard already
took over its limit. Another caller asking in the same second would be told no.
"""

from fleet_lib import cli, config, local, testrun
from test_fleet_test import RUNNER, suite  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)


def test_second_held_shard_counts_the_first_started_here(suite, monkeypatch, capsys):  # noqa: F811
    def hold_all(self):
        self._pack(self.wanted)
        for s in self.shards:
            s.state = "held"
        return len(self.shards)

    monkeypatch.setattr(testrun.Run, "place", hold_all)
    monkeypatch.setattr(testrun.Run, "_try_place", lambda self, pieces, fresh, first=False: ("here", "none fits", False))
    monkeypatch.setenv("FLEET_TEST_LOAD", "11.5/8")  # limit 12.0 on 8 cores: room for one more thread, not two
    capsys.readouterr()
    cli.main(["test", "--interval", "0.2", "--runner", RUNNER, "--shards", "2", "--wait-max", "0", "--collect-local",
              "--", "-m", "not serial", "tests"])
    _, err = capsys.readouterr()
    assert "held shard(s) run here" in err, err[-600:]
    here = list(config.TEST_RUNS.glob(f"*{config.NOINDEX}/shard-*/payload/files"))
    # What another caller sees once the first shard started: 11.5 + its threads, over 12.0 -> not safe.
    v = local.load_verdict(11.5, 8, config.DEFAULT_LOAD_MAX_PER_CORE, 1)
    assert v["safe"] is False
    assert len(here) <= 1, f"{len(here)} shards started here on a Mac over its limit after the first; {err[-600:]}"
