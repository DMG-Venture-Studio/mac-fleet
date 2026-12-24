"""Red lane (lane-env-hygiene): a tcp context with TLS loses its TLS in a lane.

The lane runner exports DOCKER_HOST=tcp://... from a context that carries TLS material, and nothing else.
With DOCKER_HOST set, the docker CLI and client libraries stop using the context, so they dial the engine
without TLS: `docker` in a lane, which worked through the context before this gate, now fails, and the
write check (`DOCKER_HOST=$ep docker volume create`) reads a working engine as down.

Uses the real docker CLI against a temp DOCKER_CONFIG only (`context create/use/show/inspect` never reach
an engine); skipped where there is no docker CLI or openssl.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_lane_env import Worker


def real_docker() -> str | None:
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = Path(d) / "docker"
        if "fleet-docker-" in d or not p.exists():
            continue
        try:
            if subprocess.run([str(p), "--version"], capture_output=True, timeout=10).returncode == 0 \
                    and "stand-in" not in p.read_bytes()[:400].decode(errors="replace"):
                return str(p)
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def test_a_tls_tcp_context_keeps_its_tls_in_a_lane(tmp_path):
    docker = real_docker()
    if not docker or not shutil.which("openssl"):
        pytest.skip("needs a docker CLI and openssl")
    w = Worker(tmp_path / "w1")
    pem = tmp_path / "pem"
    pem.mkdir()
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(pem / "key.pem"),
                    "-out", str(pem / "cert.pem"), "-days", "1", "-subj", "/CN=x"], check=True, capture_output=True)
    shutil.copy(pem / "cert.pem", pem / "ca.pem")
    cfg = tmp_path / "dockercfg"
    cfg.mkdir()
    env = {**os.environ, "DOCKER_CONFIG": str(cfg)}
    env.pop("DOCKER_HOST", None)
    env.pop("DOCKER_CONTEXT", None)
    spec = f"host=tcp://127.0.0.1:2376,ca={pem}/ca.pem,cert={pem}/cert.pem,key={pem}/key.pem"
    subprocess.run([docker, "context", "create", "tlsctx", "--docker", spec], env=env, check=True, capture_output=True)
    subprocess.run([docker, "context", "use", "tlsctx"], env=env, check=True, capture_output=True)
    (w.bin / "docker").unlink()
    (w.bin / "docker").symlink_to(docker)

    log = w.lane_run("t1", 'echo "host=${DOCKER_HOST:-unset} verify=${DOCKER_TLS_VERIFY:-unset} '
                           'certs=${DOCKER_CERT_PATH:-unset}"', env={"DOCKER_CONFIG": str(cfg)})
    line = next(x for x in log.splitlines() if x.startswith("host="))
    got = dict(kv.split("=", 1) for kv in line.split())
    if got["host"] == "unset":
        return  # the CLI keeps using the context, TLS included
    assert got["verify"] not in ("unset", "", "0") and Path(got["certs"], "ca.pem").exists(), (
        f"the lane dials {got['host']} without the context's TLS: {line}")
