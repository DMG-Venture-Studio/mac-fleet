"""fleet init, audit, doctor and the local logs they rely on."""

import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from fleet_lib import audit, config, doctor, init, logs, mesh, probe

ROOT = Path(__file__).resolve().parent.parent

CI_YML = """
name: CI
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    services:
      postgres:
        image: postgres:16
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
      - run: pnpm install
      - run: pnpm test
        env:
          TOKEN: ${{ secrets.API_TOKEN }}
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: some/deploy-action@v2
      - run: ./scripts/deploy.sh
"""


@pytest.fixture
def sample_repo(tmp_path):
    r = tmp_path / "app"
    r.mkdir()
    (r / "package.json").write_text(json.dumps({"scripts": {
        "dev": "vite", "build": "vite build", "test": "vitest run", "test:e2e": "playwright test",
        "lint": "eslint .", "deploy": "vercel --prod", "pretest": "echo hi", "storybook": "storybook dev"}}))
    (r / "pnpm-lock.yaml").write_text("")
    (r / "pyproject.toml").write_text('[project]\nname="x"\n[tool.ruff]\n[tool.pytest.ini_options]\n')
    (r / "uv.lock").write_text("")
    (r / "Makefile").write_text("test:\n\tpytest\nbench:\n\tpython bench.py\nclean:\n\trm -rf x\n.PHONY: test\n")
    (r / ".github" / "workflows").mkdir(parents=True)
    (r / ".github" / "workflows" / "ci.yml").write_text(CI_YML)
    (r / "Dockerfile").write_text("FROM python:3.12\n")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(r), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], check=True)
    return r


def test_audit_finds_and_judges(sample_repo, tmp_path):
    r = audit.audit(str(sample_repo), use_gh=False)
    by_title = {c["title"]: c for c in r["candidates"]}
    assert by_title["pnpm run test:e2e"]["verdict"] == "good" and by_title["pnpm run test:e2e"]["kind"] == "e2e"
    assert by_title["pnpm run build"]["tools"] == ["pnpm", "node"]
    assert by_title["pytest"]["command"] == "uv run pytest -q"
    assert by_title["make bench"]["source"] == "Makefile:3"
    assert by_title["docker build"]["docker"] is True
    for never in ("pnpm run dev", "pnpm run deploy", "pnpm run storybook", "CI: CI / deploy"):
        assert by_title[never]["verdict"] == "no", never
    ci = by_title["CI: CI / test"]
    assert ci["verdict"] == "maybe" and ci["docker"] is True and any("secrets" in b for b in ci["blockers"])
    assert "pnpm run pretest" not in by_title and "make clean" not in by_title
    scores = [c["score"] for c in r["candidates"]]
    assert scores == sorted(scores, reverse=True)
    written = audit.write_jobs(r, tmp_path / "jobs")
    assert {p.name for p in written} >= {"npm-test-e2e.toml", "pytest.toml", "docker-build.toml"}
    job = (tmp_path / "jobs" / "docker-build.toml").read_text()
    import tomllib
    parsed = tomllib.loads(job)
    assert parsed["needs"]["docker"] is True and parsed["command"].startswith("docker build")


def test_audit_cli_json(sample_repo):
    out = subprocess.run([sys.executable, "-m", "fleet_lib", "audit", str(sample_repo), "--no-gh", "--json"],
                         cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    data = json.loads(out.stdout)
    assert data["repo"] == "app" and data["summary"]["good"] >= 5 and "capacity" in data


@pytest.fixture
def two_workers(tmp_path, monkeypatch):
    hosts = tmp_path / "hosts"
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(hosts))
    monkeypatch.setenv("FLEET_NOTIFY", "0")
    monkeypatch.setenv("FLEET_SSH_DIR", str(tmp_path / "ssh"))
    shutil.rmtree(config.LANES, ignore_errors=True)
    shutil.rmtree(config.HOSTS, ignore_errors=True)
    shutil.rmtree(config.LOGS, ignore_errors=True)
    b = hosts / "w1" / ".fleet" / "bin"
    b.mkdir(parents=True)
    shutil.copy(ROOT / "worker" / "lane", b / "lane")
    with (b / "lane").open("a") as f:
        f.write("# older copy\n")
    hosts.mkdir(exist_ok=True)
    (hosts / "w2").write_text("")  # a file where the home should be: unreachable
    before = mesh.load_known()
    mesh.save_known({"w1": {"hostname": "fleet-w1", "ip": "100.64.0.21", "user": "me"},
                     "w2": {"hostname": "fleet-w2", "ip": "100.64.0.22", "user": "me"}})
    config.HOSTS.mkdir(parents=True)
    (config.HOSTS / "w1.json").write_text(json.dumps({"name": "w1", "hostname": "fleet-w1", "specs": {"ram_gb": 64},
        "profile": {"role": "worker", "lanes": 4, "casks": ["orbstack"], "manual": ["Open OrbStack once."]}}))
    yield hosts
    mesh.save_known(before)


def test_doctor_findings_and_logs(two_workers):
    cfg = config.load()
    report = doctor.run(cfg, engines_check=False)
    found = {(f["check"], f["host"]) for f in report["findings"]}
    assert ("reachable", "w2") in found
    assert ("lane runner", "w1") in found  # hash differs from worker/lane
    assert ("manual step", "w1") in found
    if not Path("/var/run/docker.sock").exists():  # CI runners have Docker running; then there's nothing to flag
        assert ("docker", "w1") in found
    assert ("provisioned", "w2") in found
    sev = [f["severity"] for f in report["findings"]]
    assert sev == sorted(sev, key=lambda s: doctor.SEVERITY[s])
    assert (config.LOGS / "doctor-last.json").exists()
    assert len(logs.read_jsonl(config.PROBE_HISTORY)) >= 1  # probe history recorded

    snaps = doctor.collect_workers()
    assert "## lanes" in Path(snaps["w1"]).read_text() and "unreachable" in Path(snaps["w2"]).read_text()

    config.KEYS.mkdir(parents=True, exist_ok=True)
    (config.KEYS / "admin").write_text("SECRET")
    tb = doctor.bundle()
    with tarfile.open(tb) as tar:
        names = tar.getnames()
    assert any(n.startswith("logs/") for n in names) and not any("keys" in n for n in names)


def test_doctor_reads_auth_failures_from_local_lane_logs(two_workers):
    import time
    from fleet_lib import lanes
    now = time.time()
    lanes.save({"id": "a1", "title": "t", "host": "w1", "state": "failed", "created": "", "created_ts": now,
                "lease_until": now, "repo_path": "/x", "repo_name": "x", "base_sha": "0", "branch": "lane/a1",
                "command": "claude -p hi", "rc": "1", "started": "2026-12-15T10:00:00Z", "ended": "2026-12-15T10:00:04Z"})
    logs.save_lane_log("a1", "Error: Invalid API key · Please run /login\n")
    found = {(f.check, f.host): f for f in doctor.check_lanes(config.load(), 0)}
    assert ("harness auth", "w1") in found and found[("harness auth", "w1")].severity == "error"
    assert ("fast failure", "w1") in found


def test_command_log_written_by_cli(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "FLEET_STATE": str(tmp_path / "s")}
    subprocess.run([sys.executable, "-m", "fleet_lib", "events"], cwd=ROOT, env=env, check=True, capture_output=True)
    rows = [json.loads(line) for line in (tmp_path / "s" / "logs" / "fleet.jsonl").read_text().splitlines()]
    assert rows[-1]["argv"] == ["events"] and rows[-1]["rc"] == 0


def test_init_links_cli_and_reports(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FLEET_TAILSCALE_JSON", str(ROOT / "tests" / "fixtures" / "tailscale_status.json"))
    r = init.init(link=True)
    assert Path(r["linked"]["path"]).resolve() == (ROOT / "fleet").resolve()
    assert r["on_tailnet"] == ["i9a", "i9b"]
    assert any(init.BOOTSTRAP_URL in s for s in r["next"])
    assert any("fleet roles" in s for s in r["next"])
    assert config.ADMIN_KEY.exists()
    assert {c["name"] for c in r["checks"]} >= {"git", "uv", "tailscale", "fleet.toml"}


def test_public_docs_agree_with_code():
    readme = (ROOT / "README.md").read_text()
    assert init.BOOTSTRAP_URL in readme
    assert "/plugin install fleet@mac-fleet" in readme
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert market["name"] == "mac-fleet"
    for skill in ("fleet-init", "fleet-audit", "fleet-board", "fleet-offload", "fleet-doctor", "fleet-orbstack"):
        assert skill in readme
    assert (ROOT / "LICENSE").read_text().startswith("MIT License")


def test_probe_records_history_fields():
    v = [{"name": "a", "reachable": True, "lanes_running": 1, "link": {"class": "lan"}}]
    logs.probe(v)
    last = logs.read_jsonl(config.PROBE_HISTORY)[-1]
    assert last["hosts"][0]["name"] == "a" and last["hosts"][0]["link"] == "lan"
    assert probe is not None
