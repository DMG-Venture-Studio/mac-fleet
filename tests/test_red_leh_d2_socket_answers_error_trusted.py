"""Red lane (lane-env-hygiene, delta 2): a socket that answers every request with an error is trusted as an engine.

The lane runner asks a unix socket `/_ping` before a lane gets it, but takes any HTTP answer as an engine:
curl runs without --fail, so a socket whose server answers 500 (Docker Desktop's backend proxy when its
engine is not running answers this way: "request returned 500 Internal Server Error for API route") passes.
The write check, which does look at the status, already reads that worker as Docker down, yet the lane is
handed the socket and its log names no missing engine; a Docker test there fails on a 500 instead.
The tcp/ssh branch the last fix added checks the engine's answer; the unix branch does not.
"""

import shutil
import socket
import tempfile
import threading
from pathlib import Path

from test_lane_env import Worker


class ErrorEngine:
    """A unix socket whose server answers every request with HTTP 500, as a proxy with no engine behind it."""

    def __init__(self, path: Path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(path))
        self.sock.listen(8)

        def serve():
            while True:
                try:
                    conn, _ = self.sock.accept()
                except OSError:
                    return
                try:
                    conn.recv(65536)
                    body = b'{"message":"Docker Desktop is not running"}'
                    conn.sendall(b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\n"
                                 b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n"
                                 + body)
                finally:
                    conn.close()

        threading.Thread(target=serve, daemon=True).start()

    def close(self):
        self.sock.close()


def test_a_socket_answering_only_errors_is_not_handed_to_a_lane(tmp_path):
    w = Worker(tmp_path / "w1")
    (w.bin / "curl").unlink()  # the real curl, against a real socket
    short = Path(tempfile.mkdtemp(prefix="e", dir="/tmp"))
    sock = short / "s"
    served = ErrorEngine(sock)
    w.set("endpoint", f"unix://{sock}")
    try:
        w.run("docker-check", "--refresh")
        assert w.state()["docker"] == "0"  # the write check already knows no engine answers there
        log = w.lane_run("e1", 'echo "ran host=${DOCKER_HOST:-unset}"')
        before = log[:log.index("ran host=")]
        assert any(x.startswith("lane:") and "engine" in x.lower() for x in before.splitlines()), (
            f"the lane names no missing engine before the command; its log:\n{log}")
        assert "ran host=unset" in log, f"the lane was handed a socket with no engine behind it; its log:\n{log}"
    finally:
        served.close()
        shutil.rmtree(short, ignore_errors=True)
