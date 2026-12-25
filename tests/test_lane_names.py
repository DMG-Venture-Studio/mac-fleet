"""A lane is found on its worker by its exact id, whatever an accepted id holds, and never by another's."""

import subprocess

import pytest

from fleet_lib import config, lanes, probe, remote
from test_offload import _wait as wait_lane
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


def _lane(*argv):
    return remote.run("w1", [config.LANE_BIN, *argv])


def _name(lid):
    return f"lane-{lid.replace('.', '+')}"


def _sessions():
    return subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True).stdout.split()


@needs_tmux
@pytest.mark.parametrize("other", ["nam-docs", "nam1", "nam_x", "namnam", "nam.x"])
@pytest.mark.parametrize("verb", ["status", "stop", "clean", "attach"])
def test_an_ended_lane_is_never_taken_for_one_whose_name_begins_the_same(worker, verb, other):  # noqa: F811
    lanes_dir = remote.fake_home("w1") / ".fleet" / "lanes"
    for lid in ("nam", other):
        (lanes_dir / lid).mkdir(parents=True)
        (lanes_dir / lid / "status").write_text("state=running\nstarted=x\n")
    subprocess.run(["tmux", "new-session", "-d", "-s", _name(other), "sleep 60"], check=True)
    res = _lane(verb, "nam")
    if verb == "status":
        assert res.stdout.decode().split("\t")[1] == "dead"
    assert res.returncode == 0, res.stderr
    assert _sessions() == [_name(other)]
    assert _lane("status", other).stdout.decode().split("\t")[1] == "running"


# Every kind of character an id may hold, in each place it may stand, beside the id tmux would have made of it.
@needs_tmux
@pytest.mark.parametrize("lid,like", [("nam", "nam_1"), ("nam.1", "nam_1"), ("nam.1.2", "nam_1_2"), ("nam-1_x", "nam-1.x")])
def test_a_running_lane_is_found_by_every_accepted_id(worker, lid, like):  # noqa: F811
    cfg = config.load()
    for i in (lid, like):
        lanes.dispatch(cfg, {"repo": str(worker), "command": "sleep 60"}, "w1", "", i)
    wait_lane(cfg, lid, {"running"})
    assert probe.probe_host("w1", cfg)["lanes_running"] == 2
    lanes.stop(cfg, lid)
    wait_lane(cfg, lid, {"stopped"})
    wait_lane(cfg, like, {"running"})
    assert probe.probe_host("w1", cfg)["lanes_running"] == 1
    lanes.stop(cfg, like)
    wait_lane(cfg, like, {"stopped"})
    assert _sessions() == []
