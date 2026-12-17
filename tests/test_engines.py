"""Docker Desktop → OrbStack migration, run against fake docker and orb CLIs on this machine."""

import json
import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

from fleet_lib import board, config, doctor, engines, lanes

FAKE_DOCKER = r"""#!/bin/sh
F="$FAKE"
echo "$*" >> "$F/calls"
if [ "$1" = "context" ] && [ "$2" = "show" ]; then cat "$F/context"; exit 0; fi
if [ "$1" = "context" ] && [ "$2" = "use" ]; then echo "$3" > "$F/context"; exit 0; fi
if [ "$1" = "--context" ]; then
  C="$2"; shift 2
  case "$1" in
    info) [ -f "$F/up-$C" ] && exit 0 || exit 1 ;;
    ps) [ -f "$F/ps-$C" ] && cat "$F/ps-$C"; exit 0 ;;
    volume) printf 'v1\nv2\n'; exit 0 ;;
    image) printf 'i1\ni2\ni3\n'; exit 0 ;;
    compose|stop|start) exit 0 ;;
  esac
fi
exit 0
"""

FAKE_ORB = r"""#!/bin/sh
echo "orb $*" >> "$FAKE/calls"
[ "$1 $2 $3" = "docker migrate --help" ] && exit 0
if [ "$1 $2" = "docker migrate" ]; then sed 's/@@ctr desktop-linux/@@ctr orbstack/' "$FAKE/ps-desktop-linux" > "$FAKE/ps-orbstack"; exit 0; fi
exit 0
"""


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


@pytest.fixture
def fake(tmp_path, monkeypatch):
    shutil.rmtree(config.STATE / "engines", ignore_errors=True)
    monkeypatch.setenv("FLEET_NOTIFY", "0")
    f = tmp_path / "fake"
    (f / "bin").mkdir(parents=True)
    for name, body in (("docker", FAKE_DOCKER), ("orb", FAKE_ORB)):
        (f / "bin" / name).write_text(body)
        (f / "bin" / name).chmod(0o755)
    apps = tmp_path / "Applications"
    (apps / "Docker.app").mkdir(parents=True)
    (apps / "OrbStack.app").mkdir()
    home = tmp_path / "home"
    (home / ".orbstack" / "run").mkdir(parents=True)
    web, api = _repo(tmp_path / "web-app"), _repo(tmp_path / "api")
    (f / "context").write_text("desktop-linux\n")
    (f / "up-desktop-linux").write_text("")
    (f / "up-orbstack").write_text("")
    (f / "ps-desktop-linux").write_text(
        f"@@ctr desktop-linux|~|web-db-1|~|running|~|web|~|{web}\n"
        f"@@ctr desktop-linux|~|web-app-1|~|running|~|web|~|{web}\n"
        f"@@ctr desktop-linux|~|api-redis-1|~|exited|~|api|~|{api}\n"
        "@@ctr desktop-linux|~|old-redis|~|running|~||~|\n")
    monkeypatch.setenv("FAKE", str(f))
    monkeypatch.setenv("PATH", f"{f / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setenv("FLEET_APPS_DIR", str(apps))
    monkeypatch.setenv("HOME", str(home))
    yield f
    shutil.rmtree(config.STATE / "engines", ignore_errors=True)


def _calls(f: Path) -> list[str]:
    return (f / "calls").read_text().splitlines() if (f / "calls").exists() else []


def test_status_maps_stacks_to_repos(fake):
    s = engines.status(config.DRIVER)
    desk = {st["key"]: st for st in s["stacks"] if st["engine"] == "desktop"}
    assert desk["web"]["repo"] == "web-app" and desk["web"]["running"] == 2
    assert desk["api"]["repo"] == "api" and desk["api"]["running"] == 0
    assert desk["old-redis"]["project"] is None
    assert s["desktop"]["volumes"] == 2 and s["desktop"]["images"] == 3 and s["context"] == "desktop-linux"


def test_verdicts():
    def v(di, dr, oi, orr):
        return engines.verdict({"desktop": {"installed": di, "running": dr}, "orbstack": {"installed": oi, "running": orr}})
    assert v(True, True, True, True) == "both engines running"
    assert v(True, True, False, False) == "docker desktop only"
    assert v(False, False, True, True) == "orbstack only"


def test_full_migration_with_sessions_handing_off(fake):
    cfg = config.load()
    state = engines.plan(cfg, config.DRIVER)
    assert state["phase"] == "handoff" and set(state["stacks"]) == {"web", "api", "old-redis"}
    assert not state["stacks"]["api"]["was_running"] and state["stacks"]["web"]["was_running"]

    with pytest.raises(lanes.LaneError, match="still waiting on"):
        engines.migrate(cfg, config.DRIVER)
    with pytest.raises(lanes.LaneError, match="not migrated yet"):
        engines.resume(cfg, config.DRIVER, "web-app")

    assert engines.handoff(cfg, config.DRIVER, "web-app", by="claude:web-app") == ["web"]
    assert "--context desktop-linux compose -p web stop" in _calls(fake)
    engines.handoff(cfg, config.DRIVER, "api")
    engines.handoff(cfg, config.DRIVER, "old-redis")
    assert "--context desktop-linux stop old-redis" in _calls(fake)
    assert engines.load(config.DRIVER)["phase"] == "ready"

    snap_engines = [e for e in board.snapshot(cfg, with_insights=False, reconcile=False)["engines"] if e["host"] == config.DRIVER]
    assert snap_engines and snap_engines[0]["waiting_handoff"] == []

    out = engines.migrate(cfg, config.DRIVER)
    assert out["state"]["phase"] == "migrated"
    assert "orb docker migrate" in _calls(fake) and (fake / "context").read_text().strip() == "orbstack"

    with pytest.raises(lanes.LaneError, match="haven't been resumed"):
        engines.retire(cfg, config.DRIVER)
    assert engines.resume(cfg, config.DRIVER, "web-app") == ["web"]
    assert "--context orbstack compose -p web start" in _calls(fake)
    engines.resume(cfg, config.DRIVER, "old-redis")
    engines.resume(cfg, config.DRIVER, "api")  # wasn't running before; marked resumed without starting
    assert "--context orbstack compose -p api start" not in _calls(fake)

    r = engines.retire(cfg, config.DRIVER)
    assert r["state"]["phase"] == "retired" and r["manual"]
    assert all(e["host"] != config.DRIVER for e in board.snapshot(cfg, with_insights=False, reconcile=False)["engines"])
    types = [json.loads(line)["type"] for line in config.EVENTS.read_text().splitlines()]
    for t in ("engine.planned", "engine.handoff", "engine.ready", "engine.migrated", "engine.resumed", "engine.retired"):
        assert t in types


def test_doctor_flags_context_still_on_docker_desktop(fake, tmp_path):
    sock_path = Path(os.environ["HOME"]) / ".orbstack" / "run" / "docker.sock"
    s = socket.socket(socket.AF_UNIX)
    here = os.getcwd()
    os.chdir(sock_path.parent)  # bind by a short relative name: macOS temp paths exceed AF_UNIX's 104 bytes
    try:
        s.bind(sock_path.name)  # OrbStack "running"
    finally:
        os.chdir(here)
    try:
        found = {f.check: f for f in doctor.check_engines(config.load(), [])}
        assert "docker context" in found and found["docker context"].fix == "docker context use orbstack"
    finally:
        s.close()


def test_unknown_target_explains(fake):
    cfg = config.load()
    engines.plan(cfg, config.DRIVER)
    with pytest.raises(lanes.LaneError, match="no Docker Desktop stack matches"):
        engines.handoff(cfg, config.DRIVER, "nope")
