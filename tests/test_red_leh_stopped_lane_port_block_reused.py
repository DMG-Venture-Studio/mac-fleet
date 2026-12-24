"""Red lane (lane-env-hygiene): a stopped lane still in its teardown loses its port block.

`fleet stop` (and a cancelled `fleet test`) writes state=stopped first, then gives the lane's
.fleet/lane-post.sh up to two minutes: a compose stack's teardown, whose containers still hold the lane's
ports. port_acquire counts a lane as holding its block only while `running` or `starting`, so the next lane
on that worker is handed the same block while the stopped lane's session is alive and its containers still
listen there: two lanes share a port block.
"""

from test_lane_env import PORTS, Worker, blocks


def test_a_stopped_lane_still_tearing_down_keeps_its_block(tmp_path):
    w = Worker(tmp_path / "w1")
    w.make_lane("held", "true")
    (w.fleet / "lanes" / "held" / "status").write_text(
        f"state=stopped\nphase=post\nrepo=repo\nworktree={w.repo}\n")
    (w.fleet / "ports" / "0").mkdir(parents=True)
    (w.fleet / "ports" / "0" / "owner").write_text("held\n")
    # its tmux session is still alive (make_lane marked it so): the post hook is running
    assert (w.bin / "alive" / "held").exists()
    got = blocks(w.lane_run("n1", PORTS))
    assert got != "base=20000 count=100", "the new lane was given the block the stopped lane's teardown still holds"
