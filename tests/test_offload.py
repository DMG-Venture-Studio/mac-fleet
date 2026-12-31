"""Probe parsing, placement, the real lane runner end to end, events, the cmux adapter, the plugin."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from fleet_lib import config, events, lanes, mesh
from fleet_lib.place import Needs, place
from fleet_lib.probe import classify_ping, parse_probe
from fleet_lib import specs as sp

ROOT = Path(__file__).resolve().parent.parent
needs_tmux = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")


def view(name="i9a", **kw):
    v = {
        "name": name, "provisioned": True, "reachable": True, "lane_runner": True, "arch": "x86_64",
        "on_ac": True, "docker": True, "tools": {"claude": True, "git": True}, "lanes_capacity": 14,
        "lanes_running": 2, "mem_total_gb": 64, "mem_free_pct": 60, "load1": 1.0, "cpus": 16,
        "cpu_speed_limit": 100, "repos": [], "link": {"class": "lan", "ms": 1.0},
    }
    v.update(kw)
    return v


# ---------- probe parsing ----------

def test_parse_probe_macos_output():
    text = "ts=1700000000\narch=x86_64\ncpus=16\nmem_bytes=68719476736\nmem_free_pct=54\nload1=2.31\non_ac=1\n" \
           "cpu_speed_limit=72\ndisk_free_kb=262144000\ndocker=1\nlane_runner=1\nlanes_running=3\n" \
           "repos=web-app,data-pipeline\ntool_claude=1\ntool_codex=0\n"
    p = parse_probe(text, ["claude", "codex"])
    assert p["mem_total_gb"] == 64 and p["mem_free_pct"] == 54 and p["cpu_speed_limit"] == 72
    assert p["repos"] == ["web-app", "data-pipeline"] and p["tools"] == {"claude": True, "codex": False}


@pytest.mark.parametrize("out,cls,ms", [
    ("pong from fleet-i9a (100.64.0.11) via 192.168.1.23:41641 in 2ms", "lan", 2.0),
    ("pong from fleet-i9a (100.64.0.11) via 73.12.4.9:41641 in 18ms", "direct", 18.0),
    ("pong from fleet-i9a (100.64.0.11) via DERP(ord) in 41ms", "relay", 41.0),
    ("pong from fleet-i9a (100.64.0.11) via [fd00::5]:41641 in 3ms", "direct", 3.0),
    ("no reply", "unknown", None),
])
def test_classify_ping(out, cls, ms):
    assert classify_ping(out) == {"class": cls, "ms": ms}


# ---------- placement ----------

def test_place_prefers_free_lanes_and_explains():
    d = place(Needs(ram_gb=4, tools=["claude"]), [view("i9a", lanes_running=10), view("i9b", lanes_running=1)])
    assert d.host == "i9b"
    assert "13/14 lanes free" in d.reason
    assert [r["host"] for r in d.ranked] == ["i9b", "i9a"]


def test_place_rejections_say_why():
    views = [
        view("bat", on_ac=False),
        view("arm", arch="arm64"),
        view("nodock", docker=False),
        view("full", lanes_running=14),
        view("tight", mem_free_pct=5),
        view("relay", link={"class": "relay", "ms": 40}),
        view("noclaude", tools={"claude": False}),
        view("down", reachable=False, error="timeout"),
        view("new", provisioned=False),
    ]
    d = place(Needs(ram_gb=8, docker=True, arch="x86_64", tools=["claude"], data="heavy"), views)
    assert d.host is None
    r = d.rejected
    assert r["bat"] == "on battery" and "arch is arm64" in r["arm"] and "Docker" in r["nodock"]
    assert "no free lanes" in r["full"] and "GB free" in r["tight"] and "relayed" in r["relay"]
    assert "missing claude" in r["noclaude"] and "unreachable" in r["down"] and "not provisioned" in r["new"]


def test_place_counts_pending_lanes():
    d = place(Needs(), [view("i9a", lanes_capacity=3, lanes_running=2)], pending={"i9a": 1})
    assert d.host is None and "1 starting" in d.rejected["i9a"]


def test_place_short_and_interactive_stay_local():
    assert place(Needs(est_min=1), [view()]).host == "local"
    assert place(Needs(interactive=True), [view()]).host == "local"
    assert place(Needs(est_min=30), [view()]).host == "i9a"


def test_warm_repo_and_throttle_affect_score():
    d = place(Needs(repo="web-app"), [view("cold"), view("warm", repos=["web-app"])])
    assert d.host == "warm" and "repo warm" in d.reason
    d = place(Needs(), [view("hot", cpu_speed_limit=40), view("cool")])
    assert d.host == "cool"


def test_needs_validation():
    with pytest.raises(ValueError):
        Needs.from_dict({"ram": 4})
    with pytest.raises(ValueError):
        Needs.from_dict({"arch": "ppc"})


def test_image_implies_docker_and_is_validated():
    n = Needs.from_dict({"image": "ghcr.io/acme/ci:3.12@sha256:" + "a" * 64})
    assert n.docker is True
    d = place(Needs.from_dict({"image": "python:3.12-slim"}), [view("nodock", docker=False), view("dock")])
    assert d.host == "dock" and "Docker" in d.rejected["nodock"]
    for bad in ("", "-v /:/host", "img; rm -rf /", 3):
        with pytest.raises(ValueError, match="needs.image"):
            Needs.from_dict({"image": bad})


def test_env_file_matches_bootstrap():
    boot = (ROOT / "bootstrap.sh").read_text()
    heredoc = re.search(r"<<'EOF'\n(.*?)\nEOF\n", boot, re.S).group(1) + "\n"
    assert heredoc == sp.ENV_FILE


# ---------- lanes end to end on the real runner (local transport) ----------

@pytest.fixture
def worker(tmp_path, monkeypatch):
    hosts = tmp_path / "hosts"
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(hosts))
    monkeypatch.setenv("FLEET_NO_WATCH", "1")
    monkeypatch.setenv("FLEET_NOTIFY", "0")
    for d in (config.LANES, config.HOSTS):
        shutil.rmtree(d, ignore_errors=True)
    config.EVENTS.unlink(missing_ok=True)  # earlier tests reuse these lane ids, and their events would be read as ours
    bin_dir = hosts / "w1" / ".fleet" / "bin"
    bin_dir.mkdir(parents=True)
    shutil.copy(ROOT / "worker" / "lane", bin_dir / "lane")
    known_before = mesh.KNOWN.read_bytes() if mesh.KNOWN.exists() else None
    mesh.save_known({"w1": {"hostname": "fleet-w1", "ip": "100.64.0.21", "user": "me"}})
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    (repo / "a.txt").write_text("base\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    yield repo
    subprocess.run(["tmux", "kill-server"], capture_output=True)
    # Don't leak the fake worker into tests that read the known machines (state is shared per session).
    if known_before is None:
        mesh.KNOWN.unlink(missing_ok=True)
    else:
        mesh.KNOWN.write_bytes(known_before)


def _wait(cfg, lane_id, states, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        lanes.reconcile(cfg)
        lease = lanes.get(lane_id)
        if lease["state"] in states:
            return lease
        time.sleep(0.3)
    raise AssertionError(f"lane {lane_id} stuck in {lanes.get(lane_id)['state']}")


@needs_tmux
def test_lane_done_then_collect(worker, tmp_path):
    cfg = config.load()
    brief = tmp_path / "b.md"
    brief.write_text("make out.txt")
    job = {"title": "t", "repo": str(worker), "brief": str(brief),
           "command": 'cp "$FLEET_BRIEF" out.txt && git add out.txt && git commit -qm "lane work" && echo "lane=$FLEET_LANE"'}
    lease = lanes.dispatch(cfg, job, "w1", "test", "e1")
    assert lease["branch"] == "lane/e1" and lease["state"] == "starting"
    done = _wait(cfg, "e1", {"done"})
    assert done["rc"] == "0"
    assert "lane=e1" in lanes.lane_log("e1")
    assert (config.LANE_LOGS / "e1.log").exists()  # pulled locally when the lane ended
    res = lanes.collect(cfg, "e1", clean=True)
    assert len(res["commits"]) == 1 and "lane work" in res["commits"][0]
    shown = subprocess.run(["git", "-C", str(worker), "show", "lane/e1:out.txt"], capture_output=True, text=True).stdout
    assert shown == "make out.txt"
    assert lanes.get("e1")["state"] == "collected" and lanes.get("e1")["outcome"] == "done"
    types = [e["type"] for e in events.tail(10) if e["lane"]["id"] == "e1"]
    assert types[0] == "lane.dispatched" and "lane.done" in types and types[-1] == "lane.collected"


@needs_tmux
def test_failed_lane_keeps_uncommitted_work(worker):
    cfg = config.load()
    lanes.dispatch(cfg, {"repo": str(worker), "command": "echo partial > wip.txt; exit 7"}, "w1", "", "e2")
    lease = _wait(cfg, "e2", {"failed"})
    assert lease["rc"] == "7"
    res = lanes.collect(cfg, "e2")
    assert any("uncommitted changes at exit (rc=7)" in c for c in res["commits"])


@needs_tmux
def test_stop_and_lost(worker):
    cfg = config.load()
    lanes.dispatch(cfg, {"repo": str(worker), "command": "sleep 60"}, "w1", "", "e3")
    _wait(cfg, "e3", {"running"})
    assert lanes.stop(cfg, "e3")["state"] == "stopped"

    lanes.dispatch(cfg, {"repo": str(worker), "command": "sleep 60"}, "w1", "", "e4")
    _wait(cfg, "e4", {"running"})
    subprocess.run(["tmux", "kill-session", "-t", "lane-e4"], check=True)  # simulate a reboot
    assert _wait(cfg, "e4", {"lost"})["state"] == "lost"


@needs_tmux
def test_lanes_cannot_start_lanes(worker, monkeypatch):
    monkeypatch.setenv("FLEET_LANE", "outer")
    with pytest.raises(lanes.LaneError, match="lanes don't start lanes"):
        lanes.dispatch(config.load(), {"repo": str(worker), "command": "true"}, "w1")


def test_unreachable_host_lost_only_after_lease(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEET_NOTIFY", "0")
    shutil.rmtree(config.LANES, ignore_errors=True)
    cfg = config.load()
    base = {"title": "x", "host": "ghost", "repo_path": str(tmp_path), "repo_name": "r", "base_sha": "0",
            "branch": "lane/g", "command": "true", "created": "", "created_ts": time.time()}
    lanes.save({**base, "id": "g1", "state": "running", "lease_until": time.time() + 600})
    lanes.save({**base, "id": "g2", "state": "running", "lease_until": time.time() - 1})
    monkeypatch.setattr(lanes.remote, "run", lambda *a, **k: subprocess.CompletedProcess([], 255, b"", b"no route"))
    lanes.reconcile(cfg)
    assert lanes.get("g1")["state"] == "running" and lanes.get("g2")["state"] == "lost"


# ---------- events and notifiers ----------

def test_failing_notifier_never_breaks_the_core(tmp_path, monkeypatch):
    monkeypatch.delenv("FLEET_NOTIFY", raising=False)
    bad = tmp_path / "bad"
    bad.write_text("#!/bin/sh\necho boom >&2\nexit 9\n")
    bad.chmod(0o755)
    cfg = config.load()
    cfg.notify = [str(bad)]
    ev = events.emit(cfg, "lane.done", {"id": "n1", "host": "h", "title": "t"}, "lane n1 done")
    assert ev["type"] == "lane.done"
    assert "boom" in config.NOTIFY_LOG.read_text()


FAKE_CMUX = r"""#!/bin/sh
echo "$@" >> "$CALLS"
[ -n "$CMUX_QUIET" ] || echo "cmux: added a shell alias for cmux (set CMUX_QUIET=1 to hide this)" >&2
echo "cmux: a newer version is available" >&2
case "$*" in
  *"new-workspace"*"--focus false"*) [ -n "$NO_FOCUS" ] && { echo "unknown flag --focus" >&2; exit 2; }
     echo '{"workspace":{"ref":"workspace:7","id":"11111111-2222-3333-4444-555555555555"}}' ;;
  *new-workspace*) echo '{"workspace":{"ref":"workspace:7","id":"11111111-2222-3333-4444-555555555555"}}' ;;
  *current-workspace*) echo '{"workspace":{"id":"99999999-8888-7777-6666-555555555555"}}' ;;
  *list-workspaces*) if [ -n "$WS" ] && [ -f "$WS" ]; then printf '{"workspaces":%s}' "$(cat "$WS")"; else echo '{"workspaces":[]}'; fi ;;
  *close-workspace*) [ -n "$WS" ] && python3 -c "import json,sys; p=sys.argv[1]; r=sys.argv[2]; w=json.load(open(p)); json.dump([x for x in w if x['ref']!=r], open(p,'w'))" "$WS" "$(echo "$*" | sed 's/.*--workspace //')"; echo OK ;;
  *"workspace.group.list"*) echo '{"groups":[]}' ;;
  *"workspace.group.create"*) echo '{"group":{"id":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee","name":"fleet · i9a"}}' ;;
  *) echo OK ;;
esac
"""


@pytest.mark.parametrize("no_focus", [False, True])
def test_cmux_adapter_groups_lane_workspaces(tmp_path, no_focus):
    fake = tmp_path / "cmux"
    fake.write_text(FAKE_CMUX)
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    env = {**os.environ, "CMUX_BIN": str(fake), "CALLS": str(calls), "FLEET_STATE": str(tmp_path / "state"),
           "FLEET_BIN": "/x/fleet", "NO_FOCUS": "1" if no_focus else ""}
    adapter = ROOT / "adapters" / "cmux" / "fleet-cmux"
    lane = {"id": "1215-ab12", "host": "i9a", "title": "Stream export", "repo_path": str(tmp_path), "rc": ""}
    ws_file = tmp_path / "ws.json"
    env["WS"] = str(ws_file)
    for t in ("lane.dispatched", "lane.running", "lane.done"):
        if t == "lane.done":  # cmux has renumbered: the saved ref workspace:7 is now someone else's
            ws_file.write_text(json.dumps([
                {"ref": "workspace:7", "title": "Fleet", "description": None},
                {"ref": "workspace:9", "title": "⇢ i9a · Stream export", "description": "fleet lane 1215-ab12"}]))
        ev = {"v": 1, "type": t, "host": "i9a", "text": f"{t}", "lane": {**lane, "rc": "0" if t == "lane.done" else ""}}
        subprocess.run([sys.executable, str(adapter)], input=json.dumps(ev).encode(), env=env, check=True)
    log = calls.read_text().splitlines()
    ws = [line for line in log if "new-workspace" in line]
    assert "--command /x/fleet attach 1215-ab12" in ws[-1] and "⇢ i9a · Stream export" in ws[-1]
    assert "--description fleet lane 1215-ab12" in ws[-1]
    assert ("--focus false" in ws[0]) and (len(ws) == (2 if no_focus else 1))
    create = next(i for i, line in enumerate(log) if "workspace.group.create" in line)
    assert "fleet · i9a" in log[create]
    assert any("workspace.group.remove" in line and "99999999" in line for line in log[create:])
    assert any("workspace.group.add" in line and "11111111" in line for line in log)
    pills = [line for line in log if line.startswith("set-status fleet")]
    assert pills[0].startswith("set-status fleet starting on i9a") and "--workspace workspace:7" in pills[0]
    assert pills[1].startswith("set-status fleet running on i9a")
    assert len(pills) == 2  # an ended lane gets no pill: its workspace closes
    done = next(i for i, line in enumerate(log) if line.startswith("notify --title Lane 1215-ab12 done"))
    assert "fleet log 1215-ab12" in log[done]
    closes = [line for line in log if line.startswith("close-workspace")]
    assert closes == ["close-workspace --workspace workspace:9"] and log.index(closes[0]) > done
    assert json.loads((tmp_path / "state" / "cmux.json").read_text())["lanes"] == {}


@pytest.mark.parametrize("event", ["lane.failed", "lane.stopped", "lane.lost", "lane.collected"])
def test_cmux_adapter_closes_the_workspace_whenever_a_lane_ends(tmp_path, event):
    fake = tmp_path / "cmux"
    fake.write_text(FAKE_CMUX)
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    env = {**os.environ, "CMUX_BIN": str(fake), "CALLS": str(calls), "FLEET_STATE": str(tmp_path / "state"),
           "FLEET_BIN": "/x/fleet", "NO_FOCUS": ""}
    adapter = ROOT / "adapters" / "cmux" / "fleet-cmux"
    lane = {"id": "1215-cd34", "host": "i9b", "title": "Suite", "repo_path": str(tmp_path), "rc": "1"}
    ws_file = tmp_path / "ws.json"
    ws_file.write_text(json.dumps([{"ref": "workspace:3", "title": "⇢ i9b · Suite", "description": "fleet lane 1215-cd34"}]))
    env["WS"] = str(ws_file)
    for t in ("lane.dispatched", event, event):  # a repeated end event closes nothing twice
        ev = {"v": 1, "type": t, "host": "i9b", "text": t, "lane": lane}
        subprocess.run([sys.executable, str(adapter)], input=json.dumps(ev).encode(), env=env, check=True)
    closes = [line for line in calls.read_text().splitlines() if line.startswith("close-workspace")]
    assert len(closes) == 1


def test_cmux_cleanup_closes_only_ended_lanes(tmp_path):
    fake = tmp_path / "cmux"
    fake.write_text(FAKE_CMUX)
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    state = tmp_path / "state"
    (state / "lanes").mkdir(parents=True)
    lanes = {"a": ("collected", "A"), "b": ("running", "B"), "c": ("failed", "C"), "e": ("running", "E")}
    for lid, (st, title) in lanes.items():
        (state / "lanes" / f"{lid}.json").write_text(json.dumps({"id": lid, "state": st, "host": "i9a", "title": title}))
    ws = [
        {"ref": "workspace:1", "title": "⇢ i9a · A", "description": "fleet lane a"},  # ended: close
        {"ref": "workspace:2", "title": "⇢ i9a · B", "description": "fleet lane b"},  # running: keep
        {"ref": "workspace:3", "title": "⇢ i9a · C", "description": "fleet lane c"},  # ended: close
        {"ref": "workspace:4", "title": "⇢ i9a · gone", "description": "fleet lane d"},  # record gone: close
        {"ref": "workspace:5", "title": "⇢ i9a · E", "description": None},  # untagged, a live lane's name: keep
        {"ref": "workspace:6", "title": "⇢ i9a · old", "description": None},  # untagged, no live lane: close
        {"ref": "workspace:7", "title": "Fleet", "description": None},  # not fleet's: never touched
    ]
    ws_file = tmp_path / "ws.json"
    ws_file.write_text(json.dumps(ws))
    env = {**os.environ, "CMUX_BIN": str(fake), "CALLS": str(calls), "FLEET_STATE": str(state), "WS": str(ws_file)}
    res = subprocess.run([sys.executable, str(ROOT / "adapters" / "cmux" / "fleet-cmux"), "cleanup"],
                         env=env, capture_output=True, text=True, check=True)
    closed = [line.split()[-1] for line in calls.read_text().splitlines() if line.startswith("close-workspace")]
    assert sorted(closed) == ["workspace:1", "workspace:3", "workspace:4", "workspace:6"]
    assert "closed 4" in res.stdout and "kept 2" in res.stdout


def test_cmux_adapter_sweeps_missed_workspaces_when_a_lane_ends_at_most_every_10_minutes(tmp_path):
    """A workspace whose end event was missed (cmux was down) closes the next time any lane ends, and the event
    returns before the sweep does: fleet waits for the adapter, so a slow sweep would hold up the run."""
    fake = tmp_path / "cmux"
    go = tmp_path / "go"
    head, body = FAKE_CMUX.split("\n", 1)
    fake.write_text(f'{head}\nif [ "$1" = close-workspace ]; then until [ -e "{go}" ]; do sleep 0.1; done; fi\n{body}')
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    state = tmp_path / "state"
    (state / "lanes").mkdir(parents=True)
    for lid, st in {"old": "collected", "live": "running", "late": "done"}.items():
        (state / "lanes" / f"{lid}.json").write_text(json.dumps({"id": lid, "state": st, "host": "i9a", "title": lid}))
    ws_file = tmp_path / "ws.json"
    ws_file.write_text(json.dumps([
        {"ref": "workspace:1", "title": "⇢ i9a · old", "description": "fleet lane old"},  # missed: close
        {"ref": "workspace:2", "title": "⇢ i9a · live", "description": "fleet lane live"},  # running: keep
        {"ref": "workspace:3", "title": "Notes", "description": None},  # not fleet's: never touched
    ]))
    env = {**os.environ, "CMUX_BIN": str(fake), "CALLS": str(calls), "FLEET_STATE": str(state), "WS": str(ws_file)}
    adapter = ROOT / "adapters" / "cmux" / "fleet-cmux"

    def end(lane_id):
        ev = {"v": 1, "type": "lane.done", "host": "i9a", "text": "", "lane": {"id": lane_id, "host": "i9a", "title": lane_id}}
        subprocess.run([sys.executable, str(adapter)], input=json.dumps(ev).encode(), env=env, check=True, timeout=60)

    def closed():
        return [line.split()[-1] for line in calls.read_text().splitlines() if line.startswith("close-workspace")]

    def swept(times):
        end_by = time.time() + 30
        while (state / "logs" / "cmux.log").read_text().count("sweep closed") < times:
            assert time.time() < end_by, "the sweep never finished"
            time.sleep(0.1)

    end("x")  # returns while cmux is still holding the sweep's first close
    assert closed() == []
    go.touch()
    swept(1)
    assert closed() == ["workspace:1"]
    ws = json.loads(ws_file.read_text())
    ws.append({"ref": "workspace:4", "title": "⇢ i9a · late", "description": "fleet lane late"})
    ws_file.write_text(json.dumps(ws))
    end("y")  # inside 10 minutes: no second sweep
    assert closed() == ["workspace:1"]
    m = json.loads((state / "cmux.json").read_text())
    m["swept_at"] -= 601
    (state / "cmux.json").write_text(json.dumps(m))
    end("z")
    swept(2)
    assert closed() == ["workspace:1", "workspace:4"]


def test_cmux_adapter_is_silent_without_cmux(tmp_path):
    adapter = ROOT / "adapters" / "cmux" / "fleet-cmux"
    env = {**os.environ, "CMUX_BIN": "/nonexistent", "PATH": "/usr/bin:/bin", "FLEET_STATE": str(tmp_path)}
    res = subprocess.run([sys.executable, str(adapter)], input=b"{}", env=env, capture_output=True)
    assert res.returncode == 0 and not res.stdout


# ---------- plugin ----------

def test_plugin_layout():
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    entry = market["plugins"][0]
    plugin = ROOT / entry["source"]
    manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == entry["name"] == "fleet"
    assert os.access(plugin / "bin" / "fleet", os.X_OK)
    skills = ["fleet-audit", "fleet-board", "fleet-capacity", "fleet-doctor", "fleet-init", "fleet-offload", "fleet-orbstack"]
    assert sorted(d.name for d in (plugin / "skills").iterdir()) == skills
    for skill in skills:
        text = (plugin / "skills" / skill / "SKILL.md").read_text()
        # files a skill points to exist, and its scripts can run
        for rel in re.findall(r"\]\(((?:reference|scripts)/[^)]+)\)", text) + re.findall(r"CLAUDE_SKILL_DIR}/([^\"` ]+)", text):
            assert (plugin / "skills" / skill / rel).exists(), (skill, rel)
        for rel in re.findall(r"CLAUDE_PLUGIN_ROOT}/([^\"` ]+)", text):
            assert (plugin / rel).exists(), (skill, rel)
        for script in (plugin / "skills" / skill).glob("scripts/*"):
            assert os.access(script, os.X_OK), script
        front = re.match(r"---\n(.*?)\n---\n", text, re.S).group(1)
        assert f"name: {skill}" in front and "description: " in front
        # every fleet subcommand a skill mentions must exist
        verdicts = {"ready", "busy", "stale", "offline"}  # `fleet ready: ...` is what fleet status says, not a command
        for cmd in set(re.findall(r"`fleet ([a-z]+)", text)) - verdicts:
            assert cmd in {"init", "audit", "doctor", "ls", "probe", "events", "up", "rm", "place", "run", "lanes", "logs",
                           "collect", "stop", "attach", "board", "top", "propose", "queue", "approve", "reject", "drain",
                           "insights", "engines", "roles", "exec", "migrate", "update", "status", "preflight", "test", "wait", "gc"}, cmd


def test_cli_help_lists_every_skill_command():
    out = subprocess.run([sys.executable, "-m", "fleet_lib", "--help"], cwd=ROOT, capture_output=True, text=True).stdout
    for cmd in ("init", "audit", "doctor", "up", "ls", "rm", "probe", "place", "run", "lanes", "watch", "collect", "stop",
                "attach", "logs", "events", "board", "top", "propose", "queue", "approve", "reject", "drain", "insights", "engines", "roles", "exec",
                "migrate-home", "update", "status", "preflight", "test", "wait", "usage"):
        assert cmd in out


@needs_tmux
def test_hand_off_runs_no_push_hooks_and_any_ref(worker):
    """A hand-off is a bundle, not a push: a pre-push hook that refuses everything doesn't block it,
    and a ref other than HEAD can be sent. Nothing is written into the user's repo."""
    hook = worker / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\necho 'pre-push ran' >&2\nexit 1\n")
    hook.chmod(0o755)
    base = subprocess.run(["git", "-C", str(worker), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    (worker / "b.txt").write_text("later\n")
    subprocess.run(["git", "-C", str(worker), "add", "."], check=True)
    subprocess.run(["git", "-C", str(worker), "commit", "-qm", "later"], check=True)
    refs_before = subprocess.run(["git", "-C", str(worker), "for-each-ref"], capture_output=True, text=True).stdout
    cfg = config.load()
    lanes.dispatch(cfg, {"repo": str(worker), "ref": base, "command": "test ! -e b.txt && cat a.txt"}, "w1", "", "h1")
    done = _wait(cfg, "h1", {"done", "failed"})
    assert done["rc"] == "0", lanes.lane_log("h1")
    assert "base" in lanes.lane_log("h1")
    # A second hand-off of a newer commit only sends what the worker lacks, and still works.
    lanes.dispatch(cfg, {"repo": str(worker), "command": "cat b.txt"}, "w1", "", "h2")
    assert _wait(cfg, "h2", {"done", "failed"})["rc"] == "0"
    # The same commit again (empty incremental bundle) is fine too.
    lanes.dispatch(cfg, {"repo": str(worker), "command": "cat b.txt"}, "w1", "", "h3")
    assert _wait(cfg, "h3", {"done", "failed"})["rc"] == "0"
    refs_after = subprocess.run(["git", "-C", str(worker), "for-each-ref"], capture_output=True, text=True).stdout
    assert refs_after == refs_before



@pytest.mark.parametrize("hostname,lane_bin,expect", [
    ("fleet-i9a", False, "this Mac is fleet worker i9a. Workers don't drive the fleet; run fleet from the driver Mac."),
    ("studio", True, "this Mac is fleet worker studio."),
])
def test_plugin_shim_on_a_worker(tmp_path, hostname, lane_bin, expect):
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("scutil", "hostname"):
        (bin_dir / tool).write_text(f"#!/bin/sh\necho {hostname}\n")
        (bin_dir / tool).chmod(0o755)
    if lane_bin:
        (home / ".fleet" / "bin").mkdir(parents=True)
        (home / ".fleet" / "bin" / "lane").write_text("#!/bin/sh\n")
        (home / ".fleet" / "bin" / "lane").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    res = subprocess.run([str(ROOT / "plugin" / "bin" / "fleet"), "ls"], env=env, capture_output=True, text=True)
    assert res.returncode == 127 and expect in res.stderr


FAKE_DOCKER = """#!/bin/sh
echo "$@" > "$HOME/docker-args"
while [ $# -gt 0 ]; do
  case "$1" in
    run|--rm|--init) shift ;;
    -v) case "$2" in *:/work) W="${2%:/work}" ;; *:/fleet:ro) B="${2%:/fleet:ro}" ;; esac; shift 2 ;;
    -e) case "$2" in *=*) export "$2" ;; esac; shift 2 ;;
    -w) shift 2 ;;
    *) break ;;
  esac
done
echo "image=$1" >> "$HOME/docker-args"; shift
cd "$W" && FLEET_BRIEF="$B/BRIEF.md" exec "$@"
"""


@needs_tmux
def test_container_lane_runs_the_command_in_the_image(worker, tmp_path, monkeypatch):
    home = tmp_path / "hosts" / "w1"
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "docker").write_text(FAKE_DOCKER)
    (fake / "docker").chmod(0o755)
    # Lanes run a login shell: zsh -l on macOS (reads ~/.zprofile after path_helper), bash -l where there's no zsh.
    for profile in (".zprofile", ".bash_profile"):
        (home / profile).write_text(f'export PATH="{fake}:$PATH"\n')
    monkeypatch.delenv("ZDOTDIR", raising=False)
    brief = tmp_path / "b.md"
    brief.write_text("from the brief")
    cfg = config.load()
    job = {"title": "c", "repo": str(worker), "brief": str(brief), "needs": {"image": "python:3.12-slim"},
           "command": "cp \"$FLEET_BRIEF\" out.txt && echo \"it's in $FLEET_WORKTREE\""}
    lanes.dispatch(cfg, job, "w1", "test", "c1")
    done = _wait(cfg, "c1", {"done", "failed"})
    log = lanes.lane_log("c1")
    assert done["state"] == "done", log
    args = (home / "docker-args").read_text()
    assert args.startswith("run --rm --init -v ") and ":/work -w /work -e FLEET_LANE -e FLEET_CPUS -e FLEET_WORKTREE=/work" in args
    assert ":/fleet:ro -e FLEET_BRIEF=/fleet/BRIEF.md python:3.12-slim sh -c" in args and "image=python:3.12-slim" in args
    assert "it's in /work" in log
    lanes.collect(cfg, "c1", clean=True)  # the runner committed what the container left in the mounted worktree
    shown = subprocess.run(["git", "-C", str(worker), "show", "lane/c1:out.txt"], capture_output=True, text=True).stdout
    assert shown == "from the brief"
    assert lanes.get("c1")["command"] == job["command"]  # the lease keeps what you asked for


def test_container_lane_wraps_the_agent_command_and_skips_worker_tools(tmp_path):
    brief = tmp_path / "b.md"
    brief.write_text("do it")
    job_file = tmp_path / "job.toml"
    job_file.write_text('brief = "b.md"\n[agent]\npermission_mode = "acceptEdits"\nallowed_tools = ["Edit"]\n'
                        '[needs]\nimage = "ghcr.io/acme/agent:1"\n')
    job = lanes.load_job(job_file)
    cmd = lanes.lane_command(job)
    assert job["command"].startswith("claude -p ")
    assert cmd.splitlines()[-1].startswith("\"$@\" ghcr.io/acme/agent:1 sh -c ") and "claude -p" in cmd.splitlines()[-1]
    needs = Needs.from_dict(job["needs"])
    assert "claude" in needs.tools and needs.docker
    d = place(needs, [view("noclaude", tools={"claude": False})])
    assert d.host == "noclaude"  # the CLI is in the image, not on the worker
