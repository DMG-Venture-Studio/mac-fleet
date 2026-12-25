"""A lane is found on its worker by its exact id, and an id its worker could not find again is refused."""

import subprocess

import pytest

from fleet_lib import config, detach, lanes, remote
from test_offload import needs_tmux, worker  # noqa: F401  (fixture)


def _lane(*argv):
    return remote.run("w1", [config.LANE_BIN, *argv])


def _sessions():
    return subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True).stdout.split()


@needs_tmux
@pytest.mark.parametrize("other", ["nam-docs", "nam1", "nam_x", "namnam"])
@pytest.mark.parametrize("verb", ["status", "stop", "clean", "attach"])
def test_an_ended_lane_is_never_taken_for_one_whose_name_begins_the_same(worker, verb, other):  # noqa: F811
    lanes_dir = remote.fake_home("w1") / ".fleet" / "lanes"
    for lid in ("nam", other):
        (lanes_dir / lid).mkdir(parents=True)
        (lanes_dir / lid / "status").write_text("state=running\nstarted=x\n")
    subprocess.run(["tmux", "new-session", "-d", "-s", f"lane-{other}", "sleep 60"], check=True)
    res = _lane(verb, "nam")
    if verb == "status":
        assert res.stdout.decode().split("\t")[1] == "dead"
    assert res.returncode == 0, res.stderr
    assert _sessions() == [f"lane-{other}"]
    assert _lane("status", other).stdout.decode().split("\t")[1] == "running"


BAD = ["v1.2", ".x", "x.", "..", "a:b", "a b", "a*", "=a", "a\n", "é", ""]


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("enter", [
    lambda i: lanes.reserve({"command": "true"}, "w1", "", i),
    lambda i: lanes.dispatch(config.load(), {"command": "true"}, "w1", "", i or "."),
    lambda i: detach.start_waiting(i, {"command": "true"}, False, 1, False, 1),
], ids=["reserve", "dispatch", "wait in the background"])
def test_an_id_a_worker_could_not_find_again_is_refused_before_anything_starts(enter, bad):
    before = lanes.all_leases()
    with pytest.raises(lanes.LaneError):
        enter(bad)
    assert lanes.all_leases() == before and detach.record(bad) is None


@pytest.mark.parametrize("bad", [b for b in BAD if "\n" not in b and b.isascii()])
def test_the_lane_runner_refuses_them_too(worker, bad):  # noqa: F811
    assert _lane("prepare", "repo").returncode == 0
    assert _lane("start", bad, "repo", "x", "y").returncode != 0
    assert not (remote.fake_home("w1") / ".fleet" / "lanes").exists()
