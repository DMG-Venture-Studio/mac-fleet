"""Cross-repo board: main-Mac probe, shared queue, fair drain, auto-drain, insights, fleet top."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from fleet_lib import board, config, drain, insights, lanes, local, logs, mesh, queue, top

ROOT = Path(__file__).resolve().parent.parent
needs_tmux = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    return path


@pytest.fixture
def clean_state(monkeypatch):
    monkeypatch.setattr(local, "_ps", lambda: "")  # not the real agent sessions running on this Mac
    monkeypatch.setenv("FLEET_NOTIFY", "0")
    monkeypatch.setenv("FLEET_NO_WATCH", "1")
    for d in (config.LANES, config.HOSTS, config.QUEUE, config.LOGS):
        shutil.rmtree(d, ignore_errors=True)
    for f in (config.PROBE, config.EVENTS):
        f.unlink(missing_ok=True)
    yield


# ---------- main-Mac probe ----------

PS = """\
  101 /usr/local/bin/claude --resume
  102 node /Users/a/.npm-global/bin/claude
  103 codex exec "fix it"
  104 vim notes.md
  105 python -m fleet_lib top
  106 /opt/homebrew/bin/aider --model x
"""


def test_agent_processes_found():
    found = local.agent_processes(PS, ["claude", "codex", "aider"])
    assert [a for _, a in found] == ["claude", "claude", "codex", "aider"]


def test_driver_sessions_map_to_repos(tmp_path, monkeypatch):
    a, b = _git_repo(tmp_path / "web-app"), _git_repo(tmp_path / "api")
    (a / "src").mkdir()
    cwd = {101: str(a / "src"), 102: str(a), 103: str(b), 106: "/tmp"}
    monkeypatch.setattr(local, "_ps", lambda: PS)
    monkeypatch.setattr(local, "_cwd", lambda pid: cwd.get(pid))
    d = local.probe_driver(config.load())
    assert d["sessions_by_repo"] == {"web-app": 2, "api": 1, "(no repo)": 1}
    assert d["name"] == "local" and d["load_ratio"] >= 0


# ---------- queue ----------

def _job(repo: Path, title: str, cmd: str = "true", **extra) -> dict:
    return {"title": title, "command": cmd, "repo": str(repo), "needs": {"ram_gb": 1}, **extra}


def test_queue_lifecycle(tmp_path, clean_state):
    cfg = config.load()
    r = _git_repo(tmp_path / "web-app")
    brief = tmp_path / "b.md"
    brief.write_text("do it")
    p1, new1 = queue.propose(cfg, _job(r, "one", brief=str(brief)), proposed_by="s1")
    p1b, new1b = queue.propose(cfg, _job(r, "one"))
    p2, new2 = queue.propose(cfg, _job(r, "two"))
    assert new1 and not new1b and new2 and p1b["id"] == p1["id"]
    assert Path(p1["job"]["brief"]).read_text() == "do it" and Path(p1["job"]["brief"]).parent == config.QUEUE
    assert [p["id"] for p in queue.approve_ids(cfg, repo="web-app")] == [p1["id"], p2["id"]]
    queue.reject(cfg, p2["id"], "not now")
    assert queue.get(p2["id"])["state"] == "rejected"
    assert queue.waiting_by_repo() == {"web-app": 1}
    types = [e["type"] for e in json.loads("[" + ",".join(config.EVENTS.read_text().splitlines()) + "]")]
    assert types.count("queue.proposed") == 2 and "queue.approved" in types and "queue.rejected" in types


# ---------- fair drain ----------

def _prop(pid, repo, priority=1, ts=0.0, touches=None):
    return {"id": pid, "repo_name": repo, "priority": priority, "approved_ts": ts, "created_ts": ts,
            "job": {"title": pid, "command": "true", "touches": touches or []}}


def _lease(repo, touches=None, state="running"):
    return {"id": f"l-{repo}-{len(touches or [])}", "repo_name": repo, "state": state, "touches": touches or []}


def test_pick_next_fair_share_priority_caps_and_overlap():
    cfg = config.load()
    pick, _ = drain.pick_next(cfg, [_prop("a1", "a", ts=1), _prop("b1", "b", ts=2)], [_lease("a"), _lease("a")], set())
    assert pick["id"] == "b1"  # b has no lanes yet
    pick, _ = drain.pick_next(cfg, [_prop("a1", "a", ts=1), _prop("c1", "c", priority=3, ts=2)],
                              [_lease("a"), _lease("c"), _lease("c")], set())
    assert pick["id"] == "c1"  # 2 lanes / priority 3 beats 1 lane / priority 1
    cfg.repos = {"a": {"max_lanes": 1}}
    pick, held = drain.pick_next(cfg, [_prop("a1", "a")], [_lease("a")], set())
    assert pick is None and "max_lanes" in held["a1"]
    cfg.repos = {}
    pick, held = drain.pick_next(cfg, [_prop("a2", "a", touches=["src/billing/x.py"])], [_lease("a", ["src/billing/**"])], set())
    assert pick is None and "overlaps" in held["a2"]


def test_overlaps():
    assert drain.overlaps(["src/billing/**"], ["src/**"])
    assert not drain.overlaps(["src/a/*"], ["src/b/*"])
    assert not drain.overlaps([], ["src/**"])


@pytest.fixture
def workers(tmp_path, monkeypatch, clean_state):
    hosts = tmp_path / "hosts"
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(hosts))
    before = mesh.load_known()
    known = {}
    config.HOSTS.mkdir(parents=True, exist_ok=True)
    for w in ("w1", "w2"):
        b = hosts / w / ".fleet" / "bin"
        b.mkdir(parents=True)
        shutil.copy(ROOT / "worker" / "lane", b / "lane")
        known[w] = {"hostname": f"fleet-{w}", "ip": "100.64.0.1", "user": "me"}
        (config.HOSTS / f"{w}.json").write_text(json.dumps({"name": w, "hostname": f"fleet-{w}", "specs": {"ram_gb": 64},
                                                            "profile": {"role": "worker", "lanes": 1, "casks": []}}))
    mesh.save_known(known)
    yield tmp_path
    subprocess.run(["tmux", "kill-server"], capture_output=True)
    mesh.save_known(before)  # other test files share this state dir
    for w in known:
        (config.HOSTS / f"{w}.json").unlink(missing_ok=True)


def _wait_idle(cfg, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        lanes.reconcile(cfg)
        if not any(x["state"] in lanes.ACTIVE for x in lanes.all_leases()):
            return
        time.sleep(0.3)
    raise AssertionError("lanes still active")


@needs_tmux
def test_drain_spreads_repos_then_continues(workers):
    cfg = config.load()
    a, b = _git_repo(workers / "web-app"), _git_repo(workers / "api")
    for i in range(2):
        queue.propose(cfg, _job(a, f"web {i}", "sleep 1"), approve=True)
    queue.propose(cfg, _job(b, "api 0", "sleep 1"), approve=True)
    rep = drain.drain(cfg)
    assert sorted(d["repo"] for d in rep["dispatched"]) == ["api", "web-app"]  # one lane each, not two web lanes
    assert len(queue.all_proposals(("approved",))) == 1
    _wait_idle(cfg)
    rep = drain.drain(cfg)
    assert [d["repo"] for d in rep["dispatched"]] == ["web-app"]
    assert queue.all_proposals(("approved",)) == []
    decisions = logs.read_jsonl(config.PLACEMENTS)
    assert any(d.get("source") == "drain" and d.get("host") for d in decisions)
    assert all(lanes.get(p["lane_id"])["proposal_id"] == p["id"] for p in queue.all_proposals(("dispatched",)))


@needs_tmux
def test_watcher_auto_drains(workers):
    cfg = config.load()
    cfg.auto_drain = True
    a = _git_repo(workers / "web-app")
    for i in range(3):
        queue.propose(cfg, _job(a, f"w{i}", "sleep 1"), approve=True)
    lanes.watch(cfg, interval=0.5, out=lambda s: None)  # returns once the queue is empty and nothing runs
    assert queue.all_proposals(("approved",)) == []
    assert sum(x["state"] == "done" for x in lanes.all_leases()) == 3


@needs_tmux
def test_board_counts_lanes_started_since_probe(workers):
    cfg = config.load()
    a = _git_repo(workers / "web-app")
    queue.propose(cfg, _job(a, "w", "sleep 5"), approve=True)
    drain.drain(cfg)
    snap = board.snapshot(cfg, with_insights=False, reconcile=False)
    assert snap["totals"]["running"] == 1 and snap["totals"]["free"] == 1
    assert snap["repos"][0]["repo"] == "web-app" and snap["repos"][0]["lanes_running"] == 1
    frame = top.render(snap)
    from rich.console import Console
    console = Console(width=120, record=True)
    console.print(frame)
    text = console.export_text()
    for section in ("This Mac", "Workers", "Repos", "Lanes and queue", "web-app"):
        assert section in text


# ---------- insights ----------

def _sample(ts, running, cap=4, waiting=0, load=0.2, mem=60, sessions=None, worker_mem=70):
    hosts = [{"name": "w1", "reachable": True, "lanes_running": running, "lanes_capacity": cap, "mem_free_pct": worker_mem}]
    return {"ts": ts, "hosts": hosts, "driver": {"load_ratio": load, "mem_free_pct": mem, "sessions_by_repo": sessions or {}},
            "queue": {"web-app": waiting} if waiting else {}}


def test_insights_from_synthetic_logs(clean_state):
    cfg = config.load()
    now = time.time()
    rows = []
    for i in range(6):  # main Mac saturated, workers idle, sessions in api
        rows.append(_sample(now - 3000 + i * 60, 0, load=0.95, sessions={"api": 2}))
    for i in range(4):  # approved work waiting with free lanes, persisting
        rows.append(_sample(now - 2000 + i * 60, 1, waiting=2))
    for i in range(5):  # capacity-bound with lots of free memory
        rows.append(_sample(now - 1000 + i * 60, 4, waiting=3, worker_mem=70))
    config.LOGS.mkdir(parents=True, exist_ok=True)
    config.PROBE_HISTORY.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    for i in range(4):  # tiny lanes from one repo
        lanes.save({"id": f"t{i}", "title": "lint", "host": "w1", "state": "done", "repo_name": "web-app", "created": "",
                    "created_ts": now - 500, "lease_until": now, "repo_path": "/x", "base_sha": "0", "branch": "b",
                    "command": "lint", "started": "2026-12-15T10:00:00Z", "ended": "2026-12-15T10:01:00Z"})
    for i in range(3):
        logs.placement({"source": "drain", "proposal": f"p{i}", "host": None, "rejected": {"w2": "missing claude"}})
        logs.placement({"source": "drain", "proposal": f"h{i}", "held": "overlaps lane x (src/** ~ src/a/**)"})
    found = {i["id"]: i for i in insights.analyze(cfg, hours=2)}
    assert "main-mac-saturated" in found and "api" in found["main-mac-saturated"]["suggestion"]
    assert "queue-not-draining" in found
    assert "capacity-bound" in found and "per_lane_gb" in found["capacity-bound"]["suggestion"]
    assert "tiny-lanes" in found
    assert "local-only-repos" in found and "api" in found["local-only-repos"]["evidence"]
    assert any(k.startswith("rejected-w2-missing") for k in found)
    assert "overlap-holds" in found
    assert list(found.values())[0]["severity"] == "warn"


def test_no_history_means_no_insights(clean_state):
    assert insights.analyze(config.load()) == []


# ---------- fleet top keys ----------

def test_top_key_actions():
    lane = {"kind": "lane", "state": "running"}
    done = {"kind": "lane", "state": "done"}
    prop = {"kind": "proposal", "state": "proposed"}
    assert top.action_for("ENTER", lane) == "attach"
    assert top.action_for("ENTER", prop) == "approve"
    assert top.action_for("x", lane) == "confirm_stop" and top.action_for("x", done) is None
    assert top.action_for("c", done) == "collect" and top.action_for("c", lane) is None
    assert top.action_for("X", prop) == "confirm_reject"
    assert top.action_for("A", None) == "toggle_auto" and top.action_for("q", None) == "quit"
    assert top.action_for("DOWN", None) == "down"


def test_audit_propose_cli(tmp_path, clean_state):
    r = _git_repo(tmp_path / "svc")
    (r / "Makefile").write_text("test:\n\tpytest\nlint:\n\truff .\n")
    subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(r), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "m"], check=True)
    out = subprocess.run([sys.executable, "-m", "fleet_lib", "audit", str(r), "--no-gh", "--propose", "--approve", "--by", "s9", "--json"],
                         cwd=ROOT, capture_output=True, text=True, env={**__import__("os").environ, "PYTHONPATH": str(ROOT)})
    data = json.loads(out.stdout)
    assert {p["title"] for p in data["proposed"]} == {"make test", "make lint"}
    ps = queue.all_proposals(("approved",))
    assert {p["source"] for p in ps} == {"audit:make-test", "audit:make-lint"} and all(p["proposed_by"] == "s9" for p in ps)
