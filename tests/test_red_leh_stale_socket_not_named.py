"""Red lane (lane-env-hygiene): a context whose socket file is there but no engine listens.

An engine that crashed, or quit without removing its socket, leaves the socket file behind. The write check
reads that worker as Docker down, but the lane runner judges the engine by the socket file alone: it exports
DOCKER_HOST at the dead socket and says nothing, so a Docker test in that lane fails on a connection to a
socket path instead of the lane log naming the missing engine (the acceptance: "a Docker context with no
engine behind it ... the lane runner naming the missing engine").

Real curl here (the stand-in curl answers every call), against a socket nobody listens on.
"""

from test_lane_env import Worker


def test_a_socket_with_no_engine_behind_it_is_named_in_the_lane_log(tmp_path):
    w = Worker(tmp_path / "w1")
    (w.bin / "curl").unlink()  # the real curl: the engine.sock the fixture made has nothing listening
    w.run("docker-check", "--refresh")
    assert w.state()["docker"] == "0"  # the write check already knows there is no engine
    log = w.lane_run("s1", 'echo "ran host=${DOCKER_HOST:-unset}"')
    before = log[:log.index("ran host=")]
    assert any(x.startswith("lane:") and "engine" in x.lower() for x in before.splitlines()), (
        f"the lane names no missing engine before the command; its log:\n{log}")
