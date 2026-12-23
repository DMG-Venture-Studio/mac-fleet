"""Red: a `fleet test` shard whose hand-off fails runs here without asking this Mac's load.

Every run fleet starts here on its own checks the load first and waits or exits 120 main_mac_busy. A shard
whose worker refuses the hand-off falls back to this Mac in Run.start() and starts at once, however busy the
Mac is: with the load at 14.0 on 8 cores (over the 12.0 limit) and --wait-max 0 the suite still runs a shard here.
"""

from fleet_lib import cli, config
from test_fleet_test import RUNNER, suite  # noqa: F401  (fixture)
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


@needs_tmux
def test_shard_falling_back_here_waits_for_the_load(suite, monkeypatch, capsys):  # noqa: F811
    (suite.parent / "hosts" / "w2" / ".fleet" / "bin" / "lane").unlink()  # w2 can't take the hand-off
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")  # over 1.5 per core on 8 cores
    capsys.readouterr()
    rc = cli.main(["test", "--interval", "0.2", "--runner", RUNNER, "--json", "--collect-local", "--shards", "2",
                   "--wait-max", "0", "--", "-m", "not serial", "tests"])
    out, err = capsys.readouterr()
    # A shard started here gets its test ids copied to shard-<n>/payload/files, as in a lane; a worker's does not
    here = sorted(p.parent.parent.name for p in config.TEST_RUNS.glob(f"*{config.NOINDEX}/shard-*/payload/files"))
    assert here == [], f"shards ran on a busy main Mac (rc={rc}): {here}; stderr: {err[-600:]}"
