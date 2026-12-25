import atexit
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path

# Point state and the per-user home at throwaway dirs before fleet_lib is imported, so no test
# reads or writes the real ~/.config/fleet, ~/.local/share/fleet or a checkout's state/.
# Start from no FLEET_* at all: inside a fleet lane (fleet test on a worker) the lane's own
# FLEET_LANE, FLEET_STATE and the rest would leak in, and FLEET_LANE makes fleet refuse to start
# lanes, so a test that drains a queue would wait forever. State is always throwaway. (`fleet
# test`'s own plugin has already read its FLEET_TEST_* settings by the time this runs.)
for _k in [k for k in os.environ if k.startswith("FLEET_")]:
    del os.environ[_k]
os.environ["FLEET_STATE"] = tempfile.mkdtemp(prefix="fleet-state-")
# A private tmux server: inside a lane, the default server is the worker's real one, where test
# lanes share the real lanes' id format and stopping one by name could kill a real lane.
os.environ.pop("TMUX", None)
os.environ.pop("TMUX_PANE", None)
# Under /tmp, not TMPDIR: tmux's socket path must fit macOS's 104-byte limit, and a nested TMPDIR (a proof
# runner's own temp folder) pushed it to 119 so no tmux test could start.
os.environ["TMUX_TMPDIR"] = tempfile.mkdtemp(prefix="fleet-tmux-", dir="/tmp" if os.access("/tmp", os.W_OK) else None)
_xdg = tempfile.mkdtemp(prefix="fleet-xdg-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_xdg, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_xdg, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_xdg, "cache")
os.environ.pop("FLEET_HOME", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Docker: no test reads or writes this machine's. A lane (fleet test on a worker) hands its shell a real
# DOCKER_HOST, so clear it, and put a stand-in `docker` first on PATH: it names a stand-in engine's socket
# and exits 99 on anything else. Set up at import too, so a tmux server a test starts inherits it.
for _k in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG"):
    os.environ.pop(_k, None)
FAKE_DOCKER_DIR = tempfile.mkdtemp(prefix="fleet-docker-", dir="/tmp" if os.access("/tmp", os.W_OK) else None)
atexit.register(shutil.rmtree, FAKE_DOCKER_DIR, ignore_errors=True)
os.mkdir(os.path.join(FAKE_DOCKER_DIR, "bin"))


def _stand_in_engine(path: str) -> None:
    """Answers what a lane runner asks on its own (the write check's volume list, create and remove) as a
    working engine; refuses anything else and records it, so a
    test that reaches it fails as one reaching the stand-in `docker` does."""
    import threading

    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen(64)

    def answer(conn: socket.socket) -> None:
        with conn:
            conn.settimeout(5)
            try:
                head = conn.recv(4096).decode(errors="replace").split("\r\n", 1)[0]
            except OSError:
                return
            method, _, rest = head.partition(" ")
            path = rest.split(" ", 1)[0]
            answers = {("GET", "/volumes"): (200, b'{"Volumes":[]}'),
                       ("POST", "/volumes/create"): (201, b"{}")}
            code, body = answers.get((method, path), (204, b"") if method == "DELETE" and
                                     path.startswith("/volumes/fleet-probe-") else (0, b""))
            if code:
                conn.sendall(b"HTTP/1.1 %d OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s"
                             % (code, len(body), body))
                return
            with open(os.path.join(FAKE_DOCKER_DIR, "refused"), "a") as f:
                f.write(f"engine API: {head}\n")
            conn.sendall(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=answer, args=(conn,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()


_stand_in_engine(os.path.join(FAKE_DOCKER_DIR, "docker.sock"))
_stand_in = Path(FAKE_DOCKER_DIR, "bin", "docker")
_stand_in.write_text(f"""#!/bin/sh
case "$1 $2" in
  "context show") echo default ;;
  "context inspect") echo "unix://{FAKE_DOCKER_DIR}/docker.sock" ;;
  *) echo "$*" >> "{FAKE_DOCKER_DIR}/refused"; echo "stand-in docker: not faked: $*" >&2; exit 99 ;;
esac
""")
_stand_in.chmod(0o755)
os.environ["PATH"] = os.path.join(FAKE_DOCKER_DIR, "bin") + os.pathsep + os.environ.get("PATH", os.defpath)
os.environ["DOCKER_CONFIG"] = FAKE_DOCKER_DIR
# `fleet doctor` asks `claude` for its version and plugins and `gh` for the latest ones: neither is this machine's.
for _name in ("claude", "gh"):
    _p = Path(FAKE_DOCKER_DIR, "bin", _name)
    _p.write_text("#!/bin/sh\nexit 1\n")
    _p.chmod(0o755)


import pytest  # noqa: E402 - after the environment above is set


@pytest.fixture(autouse=True)
def _no_real_machine_load(monkeypatch):
    """Every test sees a quiet 8-core Mac and a process that fails if it reads the real load."""
    monkeypatch.setenv("FLEET_TEST_LOAD", "0.0/8")

    def real_load(*_):
        raise AssertionError("a test read the real machine's load: set FLEET_TEST_LOAD instead")

    monkeypatch.setattr(os, "getloadavg", real_load)


@pytest.fixture(autouse=True)
def _no_load_record_carries_over():
    """This process's own local-run record counts in its next load check; one test's runs must not weigh on the next."""
    from fleet_lib import config

    def clear():
        for f in (config.STATE / "local-jobs").glob(f"{os.getpid()}.*json"):
            f.unlink(missing_ok=True)

    clear()
    yield
    clear()


@pytest.fixture(autouse=True)
def _no_real_latest_versions(monkeypatch):
    """The version check never asks the internet what is latest; a test of it puts its own answers in."""
    from fleet_lib import versions

    monkeypatch.setattr(versions, "DIST_TAGS", "http://127.0.0.1:9/none")
    monkeypatch.setattr(versions, "fleet_latest", lambda: (None, "tests read no latest version"))


@pytest.fixture(autouse=True)
def _no_real_docker(monkeypatch):
    """A test that needs another `docker` puts its own ahead of the stand-in; reaching the stand-in with
    anything it doesn't fake fails the test."""
    for k in ("DOCKER_HOST", "DOCKER_CONTEXT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DOCKER_CONFIG", FAKE_DOCKER_DIR)
    monkeypatch.setenv("PATH", os.path.join(FAKE_DOCKER_DIR, "bin") + os.pathsep + os.environ["PATH"])
    refused = Path(FAKE_DOCKER_DIR, "refused")
    refused.unlink(missing_ok=True)
    yield
    assert not refused.exists(), f"a test ran `docker` commands the stand-in doesn't fake: {refused.read_text()}"


@pytest.fixture(autouse=True)
def _no_real_docker_in_probes(monkeypatch):
    """A probe run on this machine (local transport) reports a working Docker without looking for one."""
    from fleet_lib import probe

    lines = [x for x in probe.PROBE_SCRIPT.splitlines() if "docker-check" in x]
    assert len(lines) == 1, "the probe script's Docker line moved: update this fixture"
    monkeypatch.setattr(probe, "PROBE_SCRIPT", probe.PROBE_SCRIPT.replace(lines[0], "echo docker=1"))


FAKE_BOOT_AGE_S = 30 * 86400


@pytest.fixture(autouse=True)
def _no_real_boot_time(request, monkeypatch):
    """A probe run on this machine (local transport) reports a boot a month ago, not the real one.

    A test of the script's own boot line opts out with `@pytest.mark.real_boot_line` and fakes `sysctl`.
    """
    if request.node.get_closest_marker("real_boot_line"):
        return
    import re
    import time

    from fleet_lib import probe

    line = re.search(r'^B=.*boot_ts=\$B"$', probe.PROBE_SCRIPT, re.M)
    assert line, "the probe script's boot line moved: update this fixture"
    fake = f'echo "boot_ts={int(time.time()) - FAKE_BOOT_AGE_S}"'
    monkeypatch.setattr(probe, "PROBE_SCRIPT", probe.PROBE_SCRIPT.replace(line.group(0), fake))


@pytest.fixture(autouse=True)
def _no_real_power_source(monkeypatch):
    """A probe run on this machine (local transport) reports mains power: placement refuses a worker on battery,
    so on an unplugged Mac every test that places a lane on the fake worker would run it here instead."""
    from fleet_lib import probe

    lines = [x for x in probe.PROBE_SCRIPT.splitlines() if x.startswith("if pmset -g ps")]
    assert len(lines) == 1, "the probe script's power line moved: update this fixture"
    monkeypatch.setattr(probe, "PROBE_SCRIPT", probe.PROBE_SCRIPT.replace(lines[0], "echo on_ac=1"))


@pytest.fixture(autouse=True)
def _no_wrapper_outlives_its_test():
    """A detached local job a test started must not outlive it: signal each wrapper, then fail naming any left."""
    import json
    import signal
    import time

    from fleet_lib import config

    def wrappers() -> dict[int, str]:
        found = {}
        for rec in (config.STATE / "detached").glob("*/record.json"):
            try:
                pid = json.loads(rec.read_text()).get("wrapper_pid")
            except (OSError, ValueError):
                continue
            if pid:
                found[int(pid)] = rec.parent.name
        return found

    before = wrappers()
    yield
    mine = {p: h for p, h in wrappers().items() if p not in before}
    for pid in mine:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    end = time.time() + 15
    alive = dict(mine)
    while alive and time.time() < end:
        for pid in list(alive):
            try:  # a wrapper this process spawned stays a zombie, still "there" to kill(0), until it is reaped
                if os.waitpid(pid, os.WNOHANG)[0] == pid:
                    del alive[pid]
                    continue
            except ChildProcessError:
                pass  # not our child (a placer started it): kill(0) tells
            try:
                os.kill(pid, 0)
            except OSError:
                del alive[pid]
        time.sleep(0.1)
    assert not alive, f"detached local jobs still running after the test: {sorted(alive.values())}"


def pytest_sessionfinish(session, exitstatus):
    """Every detached job a test started here is stopped when the suite ends, however the test ended."""
    import reap
    reap.reap()
