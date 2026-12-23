"""Red lane (lane-env-hygiene, delta): a tcp context with no engine behind it is not named in the lane log.

The fix for a stale socket asks the engine before a lane gets a unix socket, but a tcp (or ssh) context is
still trusted as it stands: the lane runner exports DOCKER_HOST=tcp://... at an address where nothing
listens and says nothing, while the write check already reads that worker as Docker down. A Docker test in
that lane then fails on a refused connection, and the lane never names the missing engine (the acceptance:
"a Docker context with no engine behind it ... the lane runner naming the missing engine").

The stand-in docker answers `context` as a context whose endpoint is a closed local tcp port, and fails
`volume` the way the real CLI does when nothing listens there.
"""

import socket

from test_lane_env import Worker

DOCKER = """#!/bin/bash
d="$(cd "$(dirname "$0")" && pwd)"
case "$1 $2" in
  "context show") echo default ;;
  "context inspect")
    case "$*" in
      *SkipTLSVerify*) echo "false $d/no-tls" ;;
      *) cat "$d/endpoint" ;;
    esac ;;
  "volume "*) echo "Cannot connect to the Docker daemon at $(cat "$d/endpoint"). Is the docker daemon running?" >&2; exit 1 ;;
  *) echo "not faked: $*" >&2; exit 99 ;;
esac
"""


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]  # nothing listens here once closed


def test_a_tcp_context_with_no_engine_behind_it_is_named_in_the_lane_log(tmp_path):
    w = Worker(tmp_path / "w1")
    (w.bin / "docker").write_text(DOCKER)
    (w.bin / "curl").unlink()  # the real curl: a fix that asks the engine over tcp gets a refused connection
    ep = f"tcp://127.0.0.1:{closed_port()}"
    w.set("endpoint", ep)
    w.run("docker-check", "--refresh")
    assert w.state()["docker"] == "0"  # the write check already knows there is no engine
    log = w.lane_run("t1", 'echo "ran host=${DOCKER_HOST:-unset}"')
    before = log[:log.index("ran host=")]
    assert any(x.startswith("lane:") and "engine" in x.lower() for x in before.splitlines()), (
        f"the lane names no missing engine before the command (it was handed {ep}); its log:\n{log}")
