"""What a test lane sees: the worker's Docker endpoint and write check, its own ports, and test times that
belong to the repository. The lane runner runs from a temp FLEET_DIR with stand-in docker, curl and tmux."""

import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from fleet_lib import config, doctor, place, probe, remote, status, testrun
from fleet_lib.place import Needs
from test_offload import view
from timing import within

ROOT = Path(__file__).resolve().parent.parent

# Behaviour comes from files beside the stand-ins: a scoped lane drops the environment.
DOCKER = """#!/bin/bash
d="$(cd "$(dirname "$0")" && pwd)"
say() { cat "$d/$1" 2>/dev/null || echo "$2"; }
case "$1 $2" in
  "context show") [ -z "${DOCKER_CONTEXT:-}" ] && say context default || echo "$DOCKER_CONTEXT" ;;
  "context inspect")
    name="${!#}"
    if [ "$name" != "$(say context default)" ]; then echo "context $name not found" >&2; exit 1; fi
    say endpoint "unix://$d/engine.sock" ;;
  "volume ls") cat "$d/volumes" 2>/dev/null || true ;;
  "volume create") echo "create $3" >> "$d/calls"; if [ -f "$d/hang" ]; then trap '' ALRM TERM; sleep 30; fi; echo "$3" ;;
  "volume rm") echo "rm $3" >> "$d/calls" ;;
  *) echo "not faked: $*" >&2; exit 99 ;;
esac
"""

CURL = """#!/bin/bash
d="$(cd "$(dirname "$0")" && pwd)"
method=GET url="${!#}"
while [ $# -gt 0 ]; do [ "$1" = -X ] && method="$2"; shift; done
path="${url#http://localhost}"
mode="$(cat "$d/curlmode" 2>/dev/null || echo ok)"
case "$method $path" in
  "GET /volumes") printf '{"Volumes":[%s]}\\n200' "$(sed 's/.*/{"Name":"&"}/' "$d/volumes" 2>/dev/null | paste -sd, -)" ;;
  "POST /volumes/create")
    echo "create" >> "$d/calls"
    sleep "$(cat "$d/createsleep" 2>/dev/null || echo 0)"
    case "$mode" in
      refuse) printf '{"message":"no space left on device"}\\n500' ;;
      hang) printf '\\n000'; exit 28 ;;
      *) printf '{}\\n201' ;;
    esac ;;
  "DELETE /volumes/"*)
    echo "rm ${path#/volumes/}" >> "$d/calls"
    if [ "$mode" = noremove ]; then printf '{"message":"volume is in use"}\\n409'; else printf '\\n204'; fi ;;
esac
"""

TMUX = """#!/bin/bash
d="$(cd "$(dirname "$0")" && pwd)"
case "$1" in has-session) [ -e "$d/alive/${3#lane-}" ] ;; *) exit 0 ;; esac
"""


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def new_repo(path: Path, text: str = "a") -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    (path / "a.txt").write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-qm", text)
    return path


class Worker:
    """A temp home with a lane runner in ~/.fleet/bin and the stand-ins ahead of everything on PATH."""

    def __init__(self, home: Path):
        self.home = home
        self.fleet = home / ".fleet"
        (self.fleet / "bin").mkdir(parents=True)
        shutil.copy(ROOT / "worker" / "lane", self.fleet / "bin" / "lane")
        self.lane = str(self.fleet / "bin" / "lane")
        self.bin = home / "stand-ins"
        (self.bin / "alive").mkdir(parents=True)
        for name, body in (("docker", DOCKER), ("curl", CURL), ("tmux", TMUX)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.listen("engine.sock")
        self.env = {**os.environ, "HOME": str(home), "PATH": f"{self.bin}:{os.environ['PATH']}"}
        self.env.pop("DOCKER_CONFIG", None)
        self.repo = new_repo(home / "repo")

    def listen(self, name: str) -> None:
        short = tempfile.mkdtemp(prefix="s", dir="/tmp")  # AF_UNIX paths stop at 104 bytes
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(f"{short}/s")
        (self.bin / name).unlink(missing_ok=True)
        (self.bin / name).symlink_to(f"{short}/s")

    def set(self, name: str, text: str) -> None:
        (self.bin / name).write_text(text + "\n")

    def calls(self) -> list[str]:
        p = self.bin / "calls"
        return p.read_text().splitlines() if p.exists() else []

    def run(self, *args, env: dict | None = None, **kw) -> subprocess.CompletedProcess:
        return subprocess.run([self.lane, *args], env={**self.env, **(env or {})}, capture_output=True, text=True,
                              timeout=60, **kw)

    def state(self) -> dict:
        return dict(x.split("=", 1) for x in (self.fleet / "docker-state").read_text().splitlines())

    def make_lane(self, lane_id: str, cmd: str, scoped: bool = False) -> Path:
        d = self.fleet / "lanes" / lane_id
        (d / "payload").mkdir(parents=True)
        (d / "payload" / "cmd.sh").write_text(cmd + "\n")
        (d / "payload" / "lane.conf").write_text("cpus=1\nslots=0\n")
        if scoped:
            (d / "payload" / "scoped").write_text("")
            (d / "payload" / "cmd-scoped.sh").write_text(cmd + "\n")
        (d / "status").write_text(f"state=starting\nrepo=repo\nworktree={self.repo}\n")
        (self.bin / "alive" / lane_id).touch()
        return d

    def lane_run(self, lane_id: str, cmd: str, env: dict | None = None, scoped: bool = False) -> str:
        d = self.make_lane(lane_id, cmd, scoped)
        res = self.run("_run", lane_id, env=env)
        assert res.returncode == 0, res.stdout + res.stderr
        return (d / "log").read_text()


@pytest.fixture
def worker(tmp_path):
    return Worker(tmp_path / "w1")


# ---------- the endpoint a lane gets ----------

def test_docker_env_prints_the_contexts_socket(worker):
    res = worker.run("docker-env", env={"DOCKER_HOST": "unix:///stale.sock"})
    assert (res.returncode, res.stdout.strip()) == (0, f"DOCKER_HOST=unix://{worker.bin}/engine.sock")


@pytest.mark.parametrize("endpoint", ["tcp://10.0.0.5:2375", "ssh://build@host"])
def test_docker_env_passes_a_remote_context_through(worker, endpoint):
    worker.set("endpoint", endpoint)
    assert worker.run("docker-env").stdout.strip() == f"DOCKER_HOST={endpoint}"


def test_docker_env_names_the_missing_socket_and_context(worker):
    (worker.bin / "engine.sock").unlink()
    res = worker.run("docker-env")
    assert res.returncode == 3
    assert res.stdout.strip() == f"no Docker engine here (context `default`'s socket `{worker.bin}/engine.sock` missing)"


def test_docker_env_names_a_context_that_does_not_exist(worker):
    res = worker.run("docker-env", env={"DOCKER_CONTEXT": "gone"})
    assert res.returncode == 3 and res.stdout.strip() == "no Docker engine here (context `gone` not found)"


def without_docker(tmp_path: Path, worker: Worker) -> str:
    """A PATH holding what the lane runner uses and no `docker`, wherever this machine keeps its own."""
    d = tmp_path / "nodocker"
    d.mkdir()
    for tool in ("bash", "sh", "env", "git", "sed", "head", "mkdir", "rm", "cat", "date", "tee", "perl", "mktemp",
                 "cp", "mv", "grep", "dirname", "basename", "tr", "cut", "sleep", "hostname", "sort"):
        (d / tool).symlink_to(shutil.which(tool))
    shutil.copy(worker.bin / "tmux", d / "tmux")
    (d / "alive").symlink_to(worker.bin / "alive")
    return str(d)


def test_a_lane_with_no_docker_cli_says_so_before_the_command(worker, tmp_path):
    res = worker.run("docker-env", env={"PATH": without_docker(tmp_path, worker)})
    assert res.returncode == 3 and res.stdout.strip() == "no Docker engine here (no docker CLI)"
    log = worker.lane_run("n1", 'echo "ran host=${DOCKER_HOST:-unset}"', env={"PATH": str(tmp_path / "nodocker")})
    assert log.index("lane: no Docker engine here (no docker CLI)") < log.index("ran host=")


@pytest.mark.parametrize("scoped", [False, True])
def test_a_lane_gets_the_contexts_endpoint_over_a_stale_one(worker, scoped):
    log = worker.lane_run("e1", 'echo "host=$DOCKER_HOST"', env={"DOCKER_HOST": "unix:///stale.sock"}, scoped=scoped)
    assert f"host=unix://{worker.bin}/engine.sock" in log


def test_a_command_setting_its_own_docker_host_sees_its_own(worker):
    log = worker.lane_run("e2", 'export DOCKER_HOST=tcp://mine:1; echo "host=$DOCKER_HOST"')
    assert "host=tcp://mine:1" in log


# ---------- the write check ----------

def test_a_passing_check_writes_and_removes_one_volume(worker):
    assert worker.run("docker-check", "--refresh").returncode == 0
    state = worker.state()
    assert state["docker"] == "1" and state["docker_why"] == ""
    assert state["endpoint"] == f"unix://{worker.bin}/engine.sock"
    create, rm = worker.calls()
    assert create == "create" and rm.startswith("rm fleet-probe-")


@pytest.mark.parametrize("mode,why", [
    ("refuse", 'engine refused a write: {"message":"no space left on device"}'),
    ("hang", "engine did not answer in 10 s"),
    ("noremove", 'engine refused a write: {"message":"volume is in use"}'),
])
def test_an_engine_that_cannot_write_reads_down_with_the_reason(worker, mode, why):
    worker.set("curlmode", mode)
    worker.run("docker-check", "--refresh")
    assert (worker.state()["docker"], worker.state()["docker_why"]) == ("0", why)


def test_a_missing_engine_is_recorded_with_its_reason(worker):
    (worker.bin / "engine.sock").unlink()
    worker.run("docker-check", "--refresh")
    assert worker.state()["docker"] == "0" and "socket" in worker.state()["docker_why"]
    assert worker.calls() == []


def test_a_tcp_engine_that_hangs_is_killed_at_10_s(worker):
    worker.set("endpoint", "tcp://10.0.0.5:2375")
    worker.set("hang", "1")
    t = time.time()
    worker.run("docker-check", "--refresh")
    within(time.time() - t, 10, "a hanging engine is cut at 10 s")
    assert (worker.state()["docker"], worker.state()["docker_why"]) == ("0", "engine did not answer in 10 s")


def test_a_slow_check_never_holds_the_probe_and_still_finishes(worker, monkeypatch):
    worker.set("createsleep", "20")
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(worker.home.parent))
    monkeypatch.setenv("PATH", worker.env["PATH"])
    monkeypatch.delenv("DOCKER_CONFIG")
    t = time.time()
    res = remote.run_script("w1", ".fleet/bin/lane docker-check", timeout=15)
    within(time.time() - t, 1, "the probe doesn't wait for the engine")
    assert res.returncode == 0 and b"docker_why=write check pending" in res.stdout
    end = time.time() + 40
    while not (worker.fleet / "docker-state").exists() and time.time() < end:
        time.sleep(0.2)
    assert worker.state()["docker"] == "1"


def test_two_checks_at_once_make_one_write(worker):
    worker.set("createsleep", "0.5")
    procs = [subprocess.Popen([worker.lane, "docker-check", "--refresh"], env=worker.env) for _ in range(2)]
    assert [p.wait(timeout=30) for p in procs] == [0, 0]
    assert worker.calls().count("create") == 1


def test_a_killed_checks_volume_is_swept_by_the_next(worker):
    old, young = "fleet-probe-w1-1000-77", f"fleet-probe-w1-{int(time.time())}-78"
    worker.set("volumes", f"{old}\n{young}")
    worker.run("docker-check", "--refresh")
    assert f"rm {old}" in worker.calls() and f"rm {young}" not in worker.calls()


def test_a_cached_pass_is_reused_and_a_changed_endpoint_checked_again(worker):
    worker.run("docker-check", "--refresh")
    made = len(worker.calls())
    res = worker.run("docker-check")
    assert "docker=1" in res.stdout
    worker.run("docker-check", "--refresh")
    assert len(worker.calls()) == made
    worker.listen("other.sock")
    worker.set("endpoint", f"unix://{worker.bin}/other.sock")
    worker.run("docker-check", "--refresh")
    assert len(worker.calls()) > made and worker.state()["endpoint"].endswith("other.sock")


def test_an_old_pass_and_an_old_failure_are_checked_again(worker):
    for ok, age, again in ((1, 899 - 30, False), (1, 901, True), (0, 30, False), (0, 61, True)):
        (worker.fleet / "docker-state").write_text(
            f"epoch={int(time.time()) - age}\nendpoint=unix://{worker.bin}/engine.sock\ndocker={ok}\ndocker_why=\n")
        (worker.bin / "calls").unlink(missing_ok=True)
        worker.run("docker-check", "--refresh")
        assert bool(worker.calls()) is again, (ok, age)


def test_the_runner_says_it_can_check_docker(worker):
    assert "docker-check" in worker.run("features").stdout.split()


# ---------- port blocks ----------

PORTS = 'echo "base=${FLEET_PORT_BASE:-none} count=${FLEET_PORT_COUNT:-none}"'


def blocks(log: str) -> str:
    return next(x for x in log.splitlines() if x.startswith("base="))


def test_a_lane_gets_100_ports_and_gives_them_back(worker):
    assert blocks(worker.lane_run("p1", PORTS)) == "base=20000 count=100"
    assert not (worker.fleet / "ports" / "0" / "owner").exists()
    assert blocks(worker.lane_run("p2", PORTS)) == "base=20000 count=100"


def two_at_once(worker: Worker, a: str, b: str) -> set[str]:
    """Run two lanes that each hold their block until both have one."""
    meet = worker.home / "meet"
    meet.mkdir()
    cmd = (f'{PORTS}; touch "{meet}/$FLEET_LANE"; i=0; '
           f'while [ "$(ls "{meet}" | wc -l)" -lt 2 ] && [ $i -lt 300 ]; do sleep 0.1; i=$((i+1)); done')
    logs = [worker.make_lane(x, cmd) / "log" for x in (a, b)]
    procs = [subprocess.Popen([worker.lane, "_run", x], env=worker.env, stdout=subprocess.DEVNULL) for x in (a, b)]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    return {blocks(p.read_text()) for p in logs}


def test_two_lanes_at_once_get_different_blocks(worker):
    assert two_at_once(worker, "a1", "a2") == {"base=20000 count=100", "base=20100 count=100"}


def test_a_dead_lanes_block_is_taken_back_by_exactly_one_claimer(worker):
    (worker.fleet / "ports" / "0").mkdir(parents=True)
    (worker.fleet / "ports" / "0" / "owner").write_text("killed\n")
    worker.make_lane("killed", "true")
    (worker.bin / "alive" / "killed").unlink()  # SIGKILL or a reboot: the session is gone, the file stays
    (worker.fleet / "lanes" / "killed" / "status").write_text("state=running\n")
    assert two_at_once(worker, "b1", "b2") == {"base=20000 count=100", "base=20100 count=100"}


def test_with_every_block_held_a_lane_runs_without_one(worker):
    worker.make_lane("holder", "true")
    (worker.fleet / "lanes" / "holder" / "status").write_text("state=running\n")
    for n in range(100):
        (worker.fleet / "ports" / str(n)).mkdir(parents=True)
        (worker.fleet / "ports" / str(n) / "owner").write_text("holder\n")
    log = worker.lane_run("f1", PORTS, env={"FLEET_PORT_BASE": "1", "FLEET_PORT_COUNT": "1"})
    assert blocks(log) == "base=none count=none"
    assert "lane: every block of 100 ports from 20000 is taken" in log


# `mkdir` from uutils (Ubuntu 26.04) can report success to two callers making one folder at once.
LOOSE_MKDIR = '#!/bin/sh\nexec /bin/mkdir -p "$@"\n'


@pytest.mark.parametrize("case", [test_two_checks_at_once_make_one_write, test_two_lanes_at_once_get_different_blocks,
                                  test_a_dead_lanes_block_is_taken_back_by_exactly_one_claimer])
def test_a_lock_holds_when_mkdir_lets_two_callers_in(worker, case):
    (worker.bin / "mkdir").write_text(LOOSE_MKDIR)
    (worker.bin / "mkdir").chmod(0o755)
    case(worker)


# ---------- what a lane holds, and for how long ----------

@pytest.mark.parametrize("state", ["starting", "running", "stopped", "done", "failed"])
@pytest.mark.parametrize("alive", [True, False])
def test_a_lane_holds_its_port_block_exactly_while_its_session_lives(worker, state, alive):
    """A stopped lane's session lives on through its teardown; a lane holds its block until the session ends."""
    worker.make_lane("held", "true")
    (worker.fleet / "lanes" / "held" / "status").write_text(f"state={state}\ncreated_epoch=0\n")
    if not alive:
        (worker.bin / "alive" / "held").unlink()
    (worker.fleet / "ports" / "0").mkdir(parents=True)
    (worker.fleet / "ports" / "0" / "owner").write_text("held\n")
    got = blocks(worker.lane_run("n1", PORTS))
    assert got == ("base=20100 count=100" if alive else "base=20000 count=100")


@pytest.mark.parametrize("state", ["running", "stopped", "done"])
@pytest.mark.parametrize("alive", [True, False])
def test_a_lane_holds_its_warm_slot_exactly_while_its_session_lives(worker, state, alive):
    """The slot, the other thing a lane holds, follows the same rule: a teardown still runs in it."""
    bare = worker.fleet / "repos" / "repo.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(worker.repo), str(bare)], check=True)

    def start(lane_id: str) -> str:
        d = worker.home / f"payload-{lane_id}"
        d.mkdir()
        (d / "cmd.sh").write_text("true\n")
        (d / "lane.conf").write_text("cpus=1\nslots=1\n")
        tar = subprocess.run(["tar", "-czf", "-", "-C", str(d), "."], capture_output=True, check=True).stdout
        res = subprocess.run([worker.lane, "start", lane_id, "repo", "HEAD", f"lane/{lane_id}"], input=tar,
                             env=worker.env, capture_output=True, timeout=60)
        assert res.returncode == 0, res.stderr.decode()
        status = (worker.fleet / "lanes" / lane_id / "status").read_text()
        return dict(x.split("=", 1) for x in status.splitlines()).get("slot", "")

    assert start("held") == "1"
    put = (worker.fleet / "lanes" / "held" / "status").read_text().replace("state=starting", f"state={state}")
    (worker.fleet / "lanes" / "held" / "status").write_text(put)
    if alive:
        (worker.bin / "alive" / "held").touch()
    assert start("n1") == ("" if alive else "1")


def real_docker() -> str | None:
    """This machine's docker CLI, skipping the stand-ins; only `context` commands, which never reach an engine."""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = Path(d) / "docker"
        if "fleet-docker-" in d or not p.is_file():
            continue
        try:
            if b"stand-in" in p.read_bytes()[:400]:
                continue
            if subprocess.run([str(p), "--version"], capture_output=True, timeout=10).returncode == 0:
                return str(p)
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


TLS_CASES = {
    # context spec after host=, then what a client must be handed alongside DOCKER_HOST
    "tcp, no TLS": ("tcp://127.0.0.1:2375", "", {}),
    "tcp, TLS verified": ("tcp://127.0.0.1:2376", ",ca={p}/ca.pem,cert={p}/cert.pem,key={p}/key.pem",
                          {"DOCKER_TLS_VERIFY": "1", "DOCKER_CERT_PATH": "certs"}),
    "tcp, TLS with only a CA": ("tcp://127.0.0.1:2376", ",ca={p}/ca.pem", {"DOCKER_TLS_VERIFY": "1", "DOCKER_CERT_PATH": "certs"}),
    "tcp, TLS not verified": ("tcp://127.0.0.1:2376", ",ca={p}/ca.pem,skip-tls-verify=true",
                              {"DOCKER_TLS": "1", "DOCKER_CERT_PATH": "certs"}),
    "ssh": ("ssh://build@127.0.0.1", "", {}),
}
TLS_VARS = ("DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_TLS")


@pytest.mark.parametrize("case", list(TLS_CASES))
@pytest.mark.parametrize("entry", ["lane", "write check"])
def test_a_remote_context_reaches_the_lane_and_the_write_check_with_its_tls(worker, tmp_path, case, entry):
    """Once DOCKER_HOST is set, clients stop reading the context, so its TLS settings travel with it, and none are
    left from the environment the lane started in."""
    docker = real_docker()
    if not docker or not shutil.which("openssl"):
        pytest.skip("needs a docker CLI and openssl")
    host, tls, want = TLS_CASES[case]
    pem = tmp_path / "pem"
    pem.mkdir()
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(pem / "key.pem"),
                    "-out", str(pem / "cert.pem"), "-days", "1", "-subj", "/CN=x"], check=True, capture_output=True)
    shutil.copy(pem / "cert.pem", pem / "ca.pem")
    cfg = tmp_path / "dockercfg"
    cfg.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "DOCKER_CONTEXT")}
    env["DOCKER_CONFIG"] = str(cfg)
    subprocess.run([docker, "context", "create", "lanectx", "--docker", f"host={host}{tls.format(p=pem)}"],
                   env=env, check=True, capture_output=True)
    subprocess.run([docker, "context", "use", "lanectx"], env=env, check=True, capture_output=True)
    seen = worker.home / "seen"
    # The real CLI for contexts; for a volume command, record what the write check hands docker.
    (worker.bin / "docker").write_text(f"""#!/bin/bash
case "$1" in
  context) exec "{docker}" "$@" ;;
  volume) env | grep -E '^DOCKER_(HOST|TLS|TLS_VERIFY|CERT_PATH)=' > "{seen}"; [ "$2" = ls ] || echo ok ;;
  *) exit 99 ;;
esac
""")
    stale = {"DOCKER_CONFIG": str(cfg), "DOCKER_TLS_VERIFY": "stale", "DOCKER_CERT_PATH": "/stale", "DOCKER_TLS": "stale"}
    if entry == "lane":
        log = worker.lane_run("t1", "env | grep -E '^DOCKER_(HOST|TLS|TLS_VERIFY|CERT_PATH)=' | sed 's/^/seen /'",
                              env=stale)
        got = dict(x[5:].split("=", 1) for x in log.splitlines() if x.startswith("seen "))
    else:
        worker.run("docker-check", "--refresh", env=stale)
        assert worker.state()["docker"] == "1", worker.state()
        got = dict(x.split("=", 1) for x in seen.read_text().splitlines())
    assert got.pop("DOCKER_HOST") == host
    if "DOCKER_CERT_PATH" in got:
        certs = Path(got["DOCKER_CERT_PATH"])
        assert all((certs / f).read_bytes() == (pem / f).read_bytes()
                   for f in ("ca.pem", "cert.pem", "key.pem") if (certs / f).exists())
        assert (certs / "ca.pem").exists()
        got["DOCKER_CERT_PATH"] = "certs"
    assert got == want


class Engine:
    """A unix socket an engine would listen on: answering every call, answering only errors, accepting and never
    answering, or a file only."""

    def __init__(self, path: Path, mode: str):
        import threading
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(path))
        if mode == "refused":
            self.sock.close()  # the file stays, as after an engine that crashed
            return
        self.sock.listen(8)
        self.held: list[socket.socket] = []
        status = b"200 OK" if mode == "answers" else b"500 Internal Server Error"

        def serve():
            while True:
                try:
                    conn, _ = self.sock.accept()
                except OSError:
                    return
                if mode == "hangs":
                    self.held.append(conn)
                    continue
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 " + status + b"\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
                conn.close()

        threading.Thread(target=serve, daemon=True).start()

    def close(self):
        self.sock.close()


REMOTE_ENGINE = """#!/bin/bash
d="$(cd "$(dirname "$0")" && pwd)"
case "$1 $2" in
  "context show") echo default ;;
  "context inspect") case "$*" in *SkipTLSVerify*) echo "false $d/no-tls" ;; *) cat "$d/endpoint" ;; esac ;;
  "volume "*)
    case "$(cat "$d/engine")" in
      answers) [ "$2" = ls ] || echo "$3" ;;
      hangs) trap '' ALRM TERM HUP; sleep 30 ;;
      errors) [ "$2" = ls ] || { echo "Error response from daemon: read-only file system" >&2; exit 1; } ;;
      *) echo "Cannot connect to the Docker daemon at $DOCKER_HOST. Is the docker daemon running?" >&2; exit 1 ;;
    esac ;;
  *) echo "not faked: $*" >&2; exit 99 ;;
esac
"""


def given(worker: Worker, entry: str, lane_id: str = "g1") -> str:
    """The endpoint a lane gets, "" for none; none must come with a named reason before the command runs."""
    if entry == "docker-env":
        res = worker.run("docker-env")
        if res.returncode == 0:
            return res.stdout.strip().removeprefix("DOCKER_HOST=")
        assert res.returncode == 3 and res.stdout.startswith("no Docker engine here ("), res.stdout + res.stderr
        return ""
    log = worker.lane_run(lane_id, 'echo "ran host=${DOCKER_HOST:-}"')
    before, _, after = log.partition("ran host=")
    host = after.splitlines()[0]
    assert ("lane: no Docker engine here (" in before) is not bool(host), log
    return host


@pytest.mark.parametrize("kind", ["unix", "tcp://127.0.0.1:1", "ssh://build@127.0.0.1"])
@pytest.mark.parametrize("mode", ["answers", "errors", "refused", "hangs", "missing"])
@pytest.mark.parametrize("entry", ["lane", "docker-env"])
def test_a_lane_gets_an_endpoint_exactly_when_the_write_check_passes_there(worker, kind, mode, entry):
    """Every kind of endpoint, every way its engine can be: one check decides, for placement and for the lane."""
    if kind != "unix" and mode == "missing":
        pytest.skip("only a unix endpoint has a socket file to miss")
    short = Path(tempfile.mkdtemp(prefix="e", dir="/tmp"))
    served = None
    if kind == "unix":
        (worker.bin / "curl").unlink()  # the real curl, against a real socket
        endpoint = f"unix://{short / 's'}"
        served = None if mode == "missing" else Engine(short / "s", mode)
    else:
        endpoint = kind
        (worker.bin / "docker").write_text(REMOTE_ENGINE)
        worker.set("engine", mode)
    worker.set("endpoint", endpoint)
    try:
        assert given(worker, entry) == (endpoint if mode == "answers" else "")
        worker.run("docker-check", "--refresh")
        assert worker.state()["docker"] == ("1" if mode == "answers" else "0")
    finally:
        if served:
            served.close()
        shutil.rmtree(short, ignore_errors=True)


@pytest.mark.parametrize("entry", ["lane", "docker-env"])
@pytest.mark.parametrize("works", [True, False])
@pytest.mark.parametrize("record,believed", [
    (None, False), ((1, 30, "engine"), True), ((1, 901, "engine"), False), ((0, 30, "engine"), True),
    ((0, 61, "engine"), False), ((1, 30, "other"), False), ((0, 30, "other"), False),
])
def test_a_lane_follows_a_current_record_and_has_any_other_made_again(worker, record, believed, works, entry):
    """A current record decides whatever the engine does now; a missing, old or other endpoint's one never does."""
    endpoint = f"unix://{worker.bin}/engine.sock"
    worker.set("curlmode", "ok" if works else "refuse")
    if record:
        ok, age, name = record
        (worker.fleet / "docker-state").write_text(
            f"epoch={int(time.time()) - age}\nendpoint=unix://{worker.bin}/{name}.sock\ndocker={ok}\n"
            f"docker_why={'' if ok else 'recorded reason'}\n")
    passes = bool(record[0]) if believed else works
    assert given(worker, entry) == (endpoint if passes else "")
    assert bool(worker.calls()) is not believed  # a check was made only when the record could not be used
    assert worker.state()["endpoint"] == endpoint and worker.state()["docker"] == str(int(passes))


def test_lanes_starting_during_a_slow_check_wait_for_its_result(worker):
    worker.set("createsleep", "3")
    logs = [worker.make_lane(x, 'echo "host=${DOCKER_HOST:-unset}"') / "log" for x in ("w1", "w2")]
    procs = [subprocess.Popen([worker.lane, "_run", x], env=worker.env, stdout=subprocess.DEVNULL)
             for x in ("w1", "w2")]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    assert all(f"host=unix://{worker.bin}/engine.sock" in p.read_text() for p in logs)
    assert worker.calls().count("create") == 1


@pytest.mark.parametrize("during", ["check", "command"])
@pytest.mark.parametrize("sig,stop_asked,state", [
    (signal.SIGHUP, False, "dead"), (signal.SIGHUP, True, "stopped"), (signal.SIGINT, False, "stopped"),
])
def test_a_lane_cut_short_reads_as_stopped_only_when_someone_stopped_it(worker, during, sig, stop_asked, state):
    """A lane waiting for the write check can lose its session as one running its command can: either way it reads
    as lost, not stopped, unless `lane stop` (which writes the state first) or Ctrl-C ended it."""
    worker.set("createsleep", "3" if during == "check" else "0")
    ran = worker.home / "ran"
    d = worker.make_lane("c1", f'touch "{ran}"; sleep 30')
    p = subprocess.Popen([worker.lane, "_run", "c1"], env=worker.env, stdout=subprocess.DEVNULL,
                         start_new_session=True)
    reached = worker.bin / "calls" if during == "check" else ran
    end = time.time() + 30
    while not reached.exists() and time.time() < end:
        time.sleep(0.05)
    assert reached.exists()
    if stop_asked:
        (d / "status").write_text((d / "status").read_text().replace("state=running", "state=stopped"))
    (worker.bin / "alive" / "c1").unlink()
    os.killpg(p.pid, sig)
    p.wait(timeout=60)
    assert worker.run("status", "c1").stdout.split("\t")[1] == state
    assert ran.exists() is (during == "command")


# ---------- test times belong to the repository ----------

def test_clones_and_worktrees_share_an_identity(tmp_path):
    first = new_repo(tmp_path / "one" / "web")
    subprocess.run(["git", "clone", "-q", str(first), str(tmp_path / "clone")], check=True)
    git(first, "worktree", "add", "-q", str(tmp_path / "tree"), "-b", "x")
    root = git(first, "rev-list", "--max-parents=0", "HEAD")
    assert {testrun.repo_identity(str(p)) for p in (first, tmp_path / "clone", tmp_path / "tree")} == {root}


def test_two_repositories_with_one_folder_name_differ(tmp_path):
    a, b = new_repo(tmp_path / "one" / "web", "a"), new_repo(tmp_path / "two" / "web", "b")
    assert testrun.repo_identity(str(a)) != testrun.repo_identity(str(b))


def test_with_no_commits_the_origin_then_the_folder_names_it(tmp_path):
    repo = tmp_path / "empty"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert testrun.repo_identity(str(repo)) == "empty"
    git(repo, "config", "remote.origin.url", "git@Example.invalid:o/r.git")
    assert testrun.repo_identity(str(repo)) == "example.invalid/o/r"


@pytest.mark.parametrize("url", ["https://Example.invalid/o/r.git", "https://me@example.invalid/o/r/",
                                 "ssh://git@example.invalid/o/r", "git@example.invalid:o/r"])
def test_one_remote_however_it_is_written(url):
    assert testrun.normal_url(url) == "example.invalid/o/r"


def old_file(name: str, tests: dict) -> Path:
    config.DURATIONS.mkdir(parents=True, exist_ok=True)
    p = config.DURATIONS / f"{name}.json"
    p.write_text(json.dumps({"v": 1, "tests": tests}))
    return p


def test_an_old_per_folder_file_is_taken_over_once(tmp_path):
    old = old_file("mig", {"t::a": 3.0, "t::b": 5.0})
    assert testrun.plan_durations("id-mig", "mig", ["t::a", "t::c"]) == {"t::a": 3.0, "t::b": 5.0}
    assert not old.exists() and old.with_name("mig.json.migrated").exists()
    old_file("mig", {"t::a": 99.0})
    assert testrun.plan_durations("id-mig", "mig", ["t::a"])["t::a"] == 3.0


def test_another_repositorys_old_file_is_left_unread_and_renamed(tmp_path):
    old = old_file("other", {"x::1": 3.0, "x::2": 5.0, "x::3": 1.0})
    assert testrun.plan_durations("id-other", "other", ["x::1", "y::1"]) == {}
    assert not old.exists() and old.with_name("other.json.migrated").exists()


def test_a_save_never_migrates_and_a_wrong_identity_is_ignored(tmp_path):
    old = old_file("keep", {"t::a": 3.0})
    testrun.save_durations("id-keep", {"t::b": 1.0})
    assert old.exists() and testrun.load_durations("id-keep") == {"t::b": 1.0}
    p = testrun._durations_path("id-keep")
    p.write_text(json.dumps({"identity": "someone else", "tests": {"t::b": 9.0}}))
    assert testrun.load_durations("id-keep") == {}


def test_the_summary_says_how_many_durations_were_known():
    res = {"counts": {"passed": 4}, "wall_s": 1.0, "shards": [], "failures": [], "junit": "/d/j.xml", "dir": "/d",
           "known_durations": 4, "guessed_durations": 0}
    assert "durations: 4 known, 0 guessed" in testrun.render(res).splitlines()[0]


# ---------- the reason, shown ----------

WHY = "engine did not answer in 10 s"


def test_probe_placement_and_doctor_say_why_docker_is_down():
    parsed = probe.parse_probe(f"docker=0\ndocker_why={WHY}\n", [])
    assert parsed["docker"] is False and parsed["docker_why"] == WHY
    down = view("w1", docker=False, docker_why=WHY)
    d = place.place(Needs(docker=True, est_min=30), [down])
    assert d.rejected["w1"] == f"Docker down: {WHY}"
    assert place.place(Needs(est_min=30), [down]).host == "w1"  # a shard that needs no Docker still goes there
    findings = {f.check: f for f in doctor.check_hosts(config.load(), [down], 0)}
    assert findings["docker"].detail == f"Docker down: {WHY}" and "test_needs = {docker = true}" in findings["docker"].fix


def test_before_the_first_check_finishes_there_is_no_reason_to_give():
    d = place.place(Needs(docker=True, est_min=30), [view("w1", docker=False, docker_why="write check pending")])
    assert d.rejected["w1"] == "OrbStack (Docker engine) isn't running"


def test_status_shows_the_reason():
    w = {"online": True, "docker": False, "docker_why": WHY}
    assert status._docker_cell(w) == f"down ({WHY})"
    assert status._docker_cell({"online": True, "docker": True}) == "up"
    assert status._docker_cell({"online": False, "docker": False}) == "-"
