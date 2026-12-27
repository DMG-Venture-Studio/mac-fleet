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
    (config.HOSTS / "w1.json").unlink(missing_ok=True)


def test_doctor_findings_and_logs(two_workers, tmp_path, monkeypatch):
    (tmp_path / "fakebin").mkdir()  # doctor lists compose projects and asks docker's version
    (tmp_path / "fakebin" / "docker").write_text("#!/bin/sh\n")
    (tmp_path / "fakebin" / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'fakebin'}:{os.environ['PATH']}")
    monkeypatch.setattr(probe, "PROBE_SCRIPT", probe.PROBE_SCRIPT.replace("echo docker=1", "echo docker=0"))
    cfg = config.load()
    report = doctor.run(cfg, engines_check=False)
    found = {(f["check"], f["host"]) for f in report["findings"]}
    assert ("reachable", "w2") in found
    row = next(r for r in report["versions"] if r["mac"] == "w1" and r["item"] == "lane-runner")
    assert row["state"] == "behind"  # hash differs from worker/lane
    assert ("manual step", "w1") in found
    assert ("docker", "w1") in found
    assert ("provisioned", "w2") in found
    sev = [f["severity"] for f in report["findings"]]
    assert sev == sorted(sev, key=lambda s: doctor.SEVERITY[s])
    assert (config.LOGS / "doctor-last.json").exists()
    assert len(logs.read_jsonl(config.PROBE_HISTORY)) >= 1  # probe history recorded

    snaps = doctor.collect_workers()
    assert "## lanes" in Path(snaps["w1"]).read_text() and "unreachable" in Path(snaps["w2"]).read_text()

    config.KEYS.mkdir(parents=True, exist_ok=True)
    fake = config.KEYS / "not-for-the-bundle"  # never `admin`: with no admin.pub beside it, a later `fleet up` fails
    fake.write_text("SECRET")
    try:
        tb = doctor.bundle()
    finally:
        fake.unlink()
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


# A layout shaped like a monorepo with several projects: workflow-level working-directory, a sharded
# matrix suite, an include/exclude matrix, a dynamic matrix, and Makefiles in subfolders.
PIPELINE_YML = """
name: pipeline
on: [push]
defaults:
  run:
    working-directory: pipeline
jobs:
  plan:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: python3 ../tools/ci/plan.py plan --base ${{ github.event.before }}
  summary:
    runs-on: ubuntu-latest
    steps:
      - run: make report | tee -a "$GITHUB_STEP_SUMMARY"
  tests:
    strategy:
      fail-fast: false
      matrix:
        list: [1, 2, 3, 4]
    runs-on: ubuntu-latest
    env:
      TEST_DB_URL: postgresql://localhost/test
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v6
        with:
          working-directory: pipeline
      - run: uv sync --frozen
      - run: npm ci --no-fund
        working-directory: ${{ github.workspace }}
      - run: docker compose up -d --wait postgres
      - name: One of four lists
        run: |
          files=$(uv run --locked python tools/shard.py product ${{ matrix.list }}/4)
          uv run --locked pytest -q $files
  tool-tests:
    strategy:
      matrix:
        list: [1, 2]
        py: ["3.12", "3.13"]
        exclude:
          - list: 2
            py: "3.12"
        include:
          - py: "3.13"
            extra: --slow
          - list: 9
            py: "3.14"
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: pipeline/tools
    steps:
      - run: uv run --python ${{ matrix.py }} pytest tests -k part${{ matrix.list }} ${{ matrix.extra }}
  dynamic:
    strategy:
      matrix: ${{ fromJSON(needs.plan.outputs.matrix) }}
    runs-on: ubuntu-latest
    steps:
      - run: make shard N=${{ matrix.n }}
"""


@pytest.fixture
def mono_repo(tmp_path):
    r = tmp_path / "land"
    (r / ".github" / "workflows").mkdir(parents=True)
    (r / ".github" / "workflows" / "pipeline.yml").write_text(PIPELINE_YML)
    (r / "Makefile").write_text("setup:\n\tnpm ci\n")
    (r / "pipeline" / "tools").mkdir(parents=True)
    (r / "pipeline" / "Makefile").write_text(
        "setup:  # tools\n\tuv sync\ncheck:  # --locked\n\tuv run --locked python tools/check.py\n"
        "dev:\n\tuv run dagster dev\nsheet-harvest:\n\tpython x.py\ncheck-fast:\n\tpytest -x\n")
    backend = r / "products" / "shops" / "store" / "backend"
    backend.mkdir(parents=True)
    (backend / "Makefile").write_text("check:\n\tuv run pytest\nlint:\n\truff check .\n")
    (r / "products" / "middleware").mkdir(parents=True)
    (r / "products" / "middleware" / "justfile").write_text("test:\n    pytest\nfmt-docs:\n    echo\n")
    for hidden in ("node_modules/pkg", ".venv/lib", "vendor/x", "build/out", ".cache"):
        (r / hidden).mkdir(parents=True)
        (r / hidden / "Makefile").write_text("check:\n\ttrue\n")
    (r / ".gitignore").write_text("build/\n")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(r), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], check=True)
    return r


def test_matrix_combos_follow_github_rules():
    assert audit.matrix_combos(None) == [{}]
    assert audit.matrix_combos({"matrix": "${{ fromJSON(x) }}"}) is None
    assert audit.matrix_combos({"matrix": {"list": [1, 2]}}) == [{"list": 1}, {"list": 2}]
    assert audit.matrix_combos({"matrix": {"os": "ubuntu"}}) == [{"os": "ubuntu"}]  # a scalar is one value
    combos = audit.matrix_combos({"matrix": {
        "list": [1, 2], "py": ["3.12", "3.13"], "exclude": [{"list": 2, "py": "3.12"}],
        "include": [{"py": "3.13", "extra": "--slow"}, {"list": 9, "py": "3.14"}, {"list": 1, "py": "3.12", "pin": True}]}})
    assert combos == [{"list": 1, "py": "3.12", "pin": True}, {"list": 1, "py": "3.13", "extra": "--slow"},
                      {"list": 2, "py": "3.13", "extra": "--slow"}, {"list": 9, "py": "3.14"}]
    assert audit.matrix_combos({"matrix": {"include": [{"a": 1}, {"a": 2}]}}) == [{"a": 1}, {"a": 2}]
    assert audit._subst("x ${{ matrix.os.name }} ${{matrix.v}} ${{ matrix.nope }}", {"os": {"name": "mac"}, "v": True}) \
        == "x mac true ${{ matrix.nope }}"


def test_audit_expands_matrices_and_scans_subfolders(mono_repo):
    r = audit.audit(str(mono_repo), use_gh=False)
    by_cmd = {c["command"]: c for c in r["candidates"]}
    by_title = {c["title"]: c for c in r["candidates"]}

    # One candidate per shard, run from the workflow's working directory, with the npm step back at the root.
    shards = [c for c in r["candidates"] if c["ci_job"] and c["ci_job"].startswith("tests (")]
    assert sorted(c["ci_job"] for c in shards) == ["tests (1)", "tests (2)", "tests (3)", "tests (4)"]
    one = by_title["CI: pipeline / tests (3)"]
    assert "tools/shard.py product 3/4" in one["command"] and "${{" not in one["command"]
    # A multi-line step makes it a script; consecutive steps in one directory share a subshell.
    assert one["command"].splitlines()[:7] == [
        "set -e", "(", "cd pipeline", "uv sync --frozen", ")", "npm ci --no-fund", "("]
    assert "bash -e -o pipefail <<'FLEET_STEP'\nfiles=$(uv run --locked python tools/shard.py product 3/4)" in one["command"]
    assert one["docker"] is True and one["id"] == "ci-pipeline-tests-3"
    assert any("TEST_DB_URL" in n for n in one["notes"]) and not any("postgresql://" in n for n in one["notes"])
    assert "matrix list=3" in one["source"]

    # include/exclude, and a job-level working directory that overrides the workflow's.
    tool_cmds = sorted(c["command"] for c in r["candidates"] if (c["ci_job"] or "").startswith("tool-tests"))
    assert tool_cmds == [
        "cd pipeline/tools && uv run --python 3.12 pytest tests -k part1 ",
        "cd pipeline/tools && uv run --python 3.13 pytest tests -k part1 --slow",
        "cd pipeline/tools && uv run --python 3.13 pytest tests -k part2 --slow",
        "cd pipeline/tools && uv run --python 3.14 pytest tests -k part9 ",
    ]

    # Leftover ${{ }} (github context, dynamic matrix) can't run as written: left out and counted.
    assert r["summary"]["skipped_unexpanded"] == 2
    assert {s["title"] for s in r["skipped"]} == {"CI: pipeline / plan", "CI: pipeline / dynamic"}
    assert not any("${{" in c["command"] for c in r["candidates"])
    summary = by_title["CI: pipeline / summary"]
    assert summary["verdict"] == "maybe" and any("$GITHUB_STEP_SUMMARY" in b for b in summary["blockers"])

    # Subfolder Makefiles and justfiles, as `make -C <dir>`; helper targets only at the root.
    assert by_cmd["make -C pipeline check"]["kind"] == "test" and by_cmd["make -C pipeline check"]["verdict"] == "good"
    assert by_cmd["make -C pipeline check"]["source"] == "pipeline/Makefile:3"
    assert by_cmd["make -C pipeline check"]["id"] == "make-pipeline-check"
    assert "make -C pipeline check-fast" in by_cmd
    assert "make -C products/shops/store/backend check" in by_cmd  # four folders down
    assert "make -C products/shops/store/backend lint" in by_cmd
    assert by_cmd["cd products/middleware && just test"]["source"] == "products/middleware/justfile:1"
    for absent in ("make -C pipeline setup", "make -C pipeline dev", "make -C pipeline sheet-harvest",
                   "cd products/middleware && just fmt-docs"):
        assert absent not in by_cmd, absent
    assert "make setup" in by_cmd  # the root keeps every target
    assert not any(x in c["command"] for c in r["candidates"] for x in ("node_modules", ".venv", "vendor", "build", ".cache"))
    make_check = next(c for c in r["candidates"] if c["command"] == "make -C pipeline check")
    assert make_check["score"] > by_title["CI: pipeline / tests (1)"]["score"] - 1  # a whole-suite gate ranks near the top


def test_audit_durations_prefer_fleet_lanes_then_ci_jobs(mono_repo, monkeypatch):
    shutil.rmtree(config.LANES, ignore_errors=True)
    from fleet_lib import lanes
    base = {"title": "t", "host": "w1", "created": "", "created_ts": 0, "lease_until": 0, "repo_path": str(mono_repo),
            "base_sha": "0", "branch": "lane/x", "rc": "0"}
    lanes.save({**base, "id": "l1", "repo_name": "land", "state": "done", "command": "make -C pipeline check",
                "started": "2026-12-15T10:00:00Z", "ended": "2026-12-15T10:22:00Z"})
    lanes.save({**base, "id": "l2", "repo_name": "other", "state": "done", "command": "make -C pipeline check",
                "started": "2026-12-15T10:00:00Z", "ended": "2026-12-15T10:01:00Z"})
    lanes.save({**base, "id": "l3", "repo_name": "land", "state": "failed", "command": "make -C pipeline check",
                "started": "2026-12-15T10:00:00Z", "ended": "2026-12-15T10:00:10Z"})

    calls = []

    def fake_gh(args, root):  # stands in for `gh`; no network
        calls.append(args)
        if args[:2] == ["run", "list"]:
            return [{"databaseId": 11, "workflowName": "pipeline", "conclusion": "success",
                     "createdAt": "2026-12-14T10:00:00Z", "updatedAt": "2026-12-14T10:00:30Z"},
                    {"databaseId": 12, "workflowName": "pipeline", "conclusion": "failure",
                     "createdAt": "2026-12-14T09:00:00Z", "updatedAt": "2026-12-14T09:40:00Z"}]
        if args[:3] == ["run", "view", "11"]:
            return {"jobs": [
                {"name": "plan", "conclusion": "success", "startedAt": "2026-12-14T10:00:00Z", "completedAt": "2026-12-14T10:00:20Z"},
                {"name": "tests (1)", "conclusion": "success", "startedAt": "2026-12-14T10:01:00Z", "completedAt": "2026-12-14T10:23:00Z"},
                {"name": "tests (2)", "conclusion": "success", "startedAt": "2026-12-14T10:01:00Z", "completedAt": "2026-12-14T10:19:00Z"},
                {"name": "tool-tests (1, 3.12, true)", "conclusion": "skipped", "startedAt": None, "completedAt": None}]}
        raise AssertionError(f"unexpected gh call {args}")

    monkeypatch.setattr(audit, "_gh_json", fake_gh)
    r = audit.audit(str(mono_repo))
    by_title = {c["title"]: c for c in r["candidates"]}
    check = next(c for c in r["candidates"] if c["command"] == "make -C pipeline check")
    assert check["est_min"] == 22 and check["est_guess"] is False and check["est_source"].startswith("fleet lanes")

    t1 = by_title["CI: pipeline / tests (1)"]
    assert t1["est_min"] == 22 and t1["est_guess"] is True and "this job (1 run" in t1["est_source"]
    assert t1["est_source"].startswith("guess:")
    t3 = by_title["CI: pipeline / tests (3)"]  # no timing for this leg: the median of the legs that ran
    assert t3["est_min"] == 20 and "across its matrix" in t3["est_source"]
    tool = next(c for c in r["candidates"] if (c["ci_job"] or "").startswith("tool-tests"))
    assert tool["est_min"] == 0.5 and "whole workflow" in tool["est_source"] and tool["est_guess"] is True
    assert [a[:3] for a in calls if a[1] == "view"] == [["run", "view", "11"]]  # only successful runs are opened

    job = audit.job_toml(t1)
    assert "# estimate: 22 min from guess: GitHub Actions" in job
    import tomllib
    assert tomllib.loads(job)["needs"]["est_min"] == 22
    shutil.rmtree(config.LANES, ignore_errors=True)


def test_audit_cli_marks_guesses_and_skips(mono_repo):
    out = subprocess.run([sys.executable, "-m", "fleet_lib", "audit", str(mono_repo), "--no-gh"],
                         cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert out.returncode == 0, out.stderr
    assert "Left out 2 CI job(s)" in out.stdout and "${{ ... }}" in out.stdout
    assert "make -C pipeline check" in out.stdout


def test_ci_commands_run_as_github_would(tmp_path):
    """The joined command really runs: directories, an if block, and word splitting as in bash."""
    sh = "/bin/zsh" if Path("/bin/zsh").exists() else "/bin/bash"
    (tmp_path / "sub").mkdir()
    cmd = audit._run_cmd([("", "echo root > out"),
                          ("sub", 'files="a b"\nif [ -n "$files" ]; then\n  for f in $files; do echo "$f" >> ../out; done\nfi'),
                          ("", "echo back >> out")])
    (tmp_path / "cmd.sh").write_text(cmd + "\n")
    res = subprocess.run([sh, "-c", f'cd "{tmp_path}" && . ./cmd.sh'], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "out").read_text().split() == ["root", "a", "b", "back"]
    fail = audit._run_cmd([("sub", "false\necho never > x")])
    (tmp_path / "fail.sh").write_text(fail + "\n")
    assert subprocess.run([sh, "-c", f'cd "{tmp_path}" && . ./fail.sh'], capture_output=True).returncode != 0
    assert not (tmp_path / "sub" / "x").exists()
    assert audit._run_cmd([("a", "x"), ("a", "y")]) == "cd a && x && y"
    assert audit._run_cmd([("a", "x"), ("", "y"), ("b", "z")]) == "(cd a && x) && y && (cd b && z)"


def test_audit_job_files_load_under_the_job_parser(mono_repo, tmp_path):
    """Job files the audit writes, multi-line CI scripts included, load as real jobs and can be placed."""
    from fleet_lib import lanes
    r = audit.audit(str(mono_repo), use_gh=False)
    written = audit.write_jobs(r, tmp_path / "jobs")
    by_cmd = {c["command"]: c for c in r["candidates"]}
    assert {p.name for p in written} >= {"make-pipeline-check.toml", "ci-pipeline-tests-3.toml"}
    for p in written:
        job = lanes.load_job(p)
        assert job["command"] in by_cmd, p.name
        assert "agent" not in job
    shard = lanes.load_job(tmp_path / "jobs" / "ci-pipeline-tests-3.toml")
    assert shard["command"] == by_cmd[shard["command"]]["command"] and "\n" in shard["command"]
    out = subprocess.run([sys.executable, "-m", "fleet_lib", "place", str(tmp_path / "jobs" / "make-pipeline-check.toml"), "--json"],
                         cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert out.stdout.strip(), out.stderr
    json.loads(out.stdout)  # placement may find no Mac in tests; it must still parse the job and answer in JSON
