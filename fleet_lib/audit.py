"""fleet audit: find work in a repo that could run on another Mac.

This is the deterministic half. It inventories commands the repo already defines
(package.json scripts, Makefile and justfile targets, pytest, ruff/mypy, GitHub
Actions jobs, Dockerfiles), guesses what each needs, flags what would block it from
running headless elsewhere, and adds durations where history exists. Deciding which
candidates are worth offloading is a judgment call left to the caller (the
fleet-audit skill, or you).
"""

from __future__ import annotations

import json
import re
import shutil
import statistics
import subprocess
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from . import lanes

KIND_WORDS = [
    ("e2e", ("e2e", "playwright", "cypress", "integration")),
    ("test", ("test", "pytest", "spec", "check:unit")),
    ("typecheck", ("typecheck", "type-check", "tsc", "mypy", "pyright")),
    ("lint", ("lint", "ruff", "eslint", "clippy", "fmt:check", "format:check")),
    ("build", ("build", "compile", "bundle", "package", "dist", "docker build")),
    ("bench", ("bench", "perf", "load")),
    ("data", ("etl", "ingest", "backfill", "scrape", "crawl", "train", "export", "import", "seed")),
]
NEVER = ("dev", "start", "serve", "watch", "preview", "storybook", "open", "repl", "shell", "console", "deploy", "release", "publish")
INTERACTIVE = re.compile(r"(--watch\b|\bwatch\b|--ui\b|--headed\b|\b-i\b|--interactive\b|\bopen\s|\bserve\b|\bdev\b|nodemon|vite(?!\s+build))")
DEPLOYISH = re.compile(r"\b(deploy|publish|release|push|upload|terraform apply|kubectl apply|fly deploy|vercel|netlify)\b")
SAFE_ACTIONS = ("actions/checkout", "actions/setup-", "actions/cache", "astral-sh/setup-uv", "pnpm/action-setup", "oven-sh/setup-bun")
WEIGHT = {"e2e": 9, "test": 8, "build": 7, "data": 7, "typecheck": 6, "bench": 5, "ci-job": 8, "lint": 3, "other": 2}
DEFAULT_RAM = {"e2e": 6, "build": 4, "data": 4, "test": 3, "ci-job": 4, "bench": 4}


@dataclass
class Candidate:
    id: str
    title: str
    kind: str
    command: str
    source: str
    tools: list[str] = field(default_factory=list)
    docker: bool = False
    ram_gb: float = 2
    est_min: float | None = None
    est_source: str | None = None
    blockers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    verdict: str = "good"  # good | maybe | no
    score: float = 0


def _kind(name: str, cmd: str) -> str:
    hay = f"{name} {cmd}".lower()
    for kind, words in KIND_WORDS:
        if any(w in hay for w in words):
            return kind
    return "other"


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:48] or "job"


def _first_tool(cmd: str) -> list[str]:
    word = cmd.strip().split()[0] if cmd.strip() else ""
    return [word] if re.fullmatch(r"[A-Za-z0-9._+-]+", word or "") else []


def _judge(c: Candidate, name: str) -> Candidate:
    base = name.split(":")[0].lower()
    if base in NEVER or INTERACTIVE.search(c.command):
        c.blockers.append("long-running or interactive (watch, serve, dev, UI); not a job that finishes")
    if DEPLOYISH.search(c.command) or base in ("deploy", "release", "publish"):
        c.blockers.append("deploys or publishes; keep it where your credentials and approvals live")
    hard = any(("not a job" in b) or ("deploys" in b) for b in c.blockers)
    c.verdict = "no" if hard else ("maybe" if c.blockers else "good")
    c.ram_gb = DEFAULT_RAM.get(c.kind, 2)
    _score(c)
    return c


def _score(c: Candidate) -> None:
    """Longer, heavier, cleaner jobs rank first. Duration counts up to an hour."""
    penalty = 20 if c.verdict == "no" else 5 if c.verdict == "maybe" else 0
    c.score = round(WEIGHT.get(c.kind, 2) + min(c.est_min or 0, 60) / 6 - penalty, 1)


def _pm(root: Path) -> str:
    for lock, pm in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("bun.lock", "bun")):
        if (root / lock).exists():
            return pm
    return "npm"


def scan_package_json(root: Path) -> list[Candidate]:
    p = root / "package.json"
    if not p.exists():
        return []
    try:
        scripts = json.loads(p.read_text()).get("scripts", {})
    except ValueError:
        return []
    pm = _pm(root)
    out = []
    for name, body in scripts.items():
        hook_of = name[3:] if name.startswith("pre") else name[4:] if name.startswith("post") else None
        if (hook_of and hook_of in scripts) or name in ("prepare", "postinstall"):
            continue
        c = Candidate(f"npm-{_slug(name)}", f"{pm} run {name}", _kind(name, body), f"{pm} run {name}",
                      f"package.json scripts.{name}", tools=[pm, "node"] if pm != "node" else ["node"],
                      docker="docker" in body or "testcontainers" in body)
        c.notes.append(f"runs: {body[:120]}")
        out.append(_judge(c, name))
    return out


def scan_python(root: Path) -> list[Candidate]:
    p = root / "pyproject.toml"
    data = {}
    if p.exists():
        try:
            data = tomllib.loads(p.read_text())
        except tomllib.TOMLDecodeError:
            data = {}
    tool = data.get("tool", {})
    uv = (root / "uv.lock").exists()
    run = "uv run " if uv else ""
    tools = ["uv"] if uv else ["python3"]
    out = []
    has_tests = "pytest" in tool or any(root.glob("tests/test_*.py")) or any(root.glob("test_*.py"))
    if has_tests:
        out.append(_judge(Candidate("pytest", "pytest", "test", f"{run}pytest -q", "pyproject.toml / tests/", tools=tools), "test"))
    if "ruff" in tool:
        out.append(_judge(Candidate("ruff", "ruff check", "lint", f"{run}ruff check .", "pyproject.toml [tool.ruff]", tools=tools), "lint"))
    if "mypy" in tool:
        out.append(_judge(Candidate("mypy", "mypy", "typecheck", f"{run}mypy .", "pyproject.toml [tool.mypy]", tools=tools), "typecheck"))
    return out


def scan_make(root: Path) -> list[Candidate]:
    out = []
    for fname, runner, pat in (("Makefile", "make", r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?!=)"),
                               ("justfile", "just", r"^([a-z0-9][a-z0-9_-]*)(?:\s+[^:=]*)?:(?!=)")):
        p = root / fname
        if not p.exists():
            continue
        for i, line in enumerate(p.read_text().splitlines(), 1):
            m = re.match(pat, line)
            if not m or m.group(1).startswith(".") or m.group(1) in ("all", "default", "help", "clean", "install"):
                continue
            name = m.group(1)
            c = Candidate(f"{runner}-{_slug(name)}", f"{runner} {name}", _kind(name, ""), f"{runner} {name}",
                          f"{fname}:{i}", tools=[runner])
            out.append(_judge(c, name))
    return out


def scan_workflows(root: Path) -> list[Candidate]:
    out = []
    for wf in sorted((root / ".github" / "workflows").glob("*.y*ml")) if (root / ".github" / "workflows").exists() else []:
        try:
            doc = yaml.safe_load(wf.read_text()) or {}
        except yaml.YAMLError:
            continue
        wf_name = doc.get("name") or wf.stem
        for job_id, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            runs, foreign, secrets = [], [], False
            for step in job.get("steps") or []:
                if not isinstance(step, dict):
                    continue
                if "run" in step:
                    runs.append(str(step["run"]).strip())
                elif "uses" in step and not str(step["uses"]).startswith(SAFE_ACTIONS):
                    foreign.append(str(step["uses"]).split("@")[0])
                if "secrets." in json.dumps(step):
                    secrets = True
            if not runs:
                continue
            cmd = " && ".join(r.replace("\n", " && ") for r in runs)
            c = Candidate(f"ci-{_slug(wf.stem)}-{_slug(job_id)}", f"CI: {wf_name} / {job.get('name', job_id)}", "ci-job",
                          cmd, f".github/workflows/{wf.name} jobs.{job_id}",
                          tools=sorted({t for r in runs for t in _first_tool(r)}),
                          docker=bool(job.get("services")) or "docker" in cmd or bool(job.get("container")))
            runs_on = str(job.get("runs-on", ""))
            c.notes.append(f"runs-on: {runs_on}")
            if foreign:
                c.blockers.append(f"uses actions with no local equivalent: {', '.join(sorted(set(foreign)))[:120]}")
            if secrets:
                c.blockers.append("reads GitHub secrets; the worker needs the same values in its environment")
            if job.get("services"):
                c.notes.append("uses service containers; run them with Docker on the worker")
            c.notes.append(f"workflow: {wf_name}")
            out.append(_judge(c, job_id))
    return out


def scan_docker(root: Path) -> list[Candidate]:
    if not (root / "Dockerfile").exists():
        return []
    c = Candidate("docker-build", "docker build", "build", f"docker build -t {_slug(root.name)}:lane .", "Dockerfile",
                  tools=["docker"], docker=True)
    c.notes.append("amd64 images build natively on Intel workers; arm64 on Apple Silicon")
    return [_judge(c, "build")]


def ci_durations(root: Path) -> dict[str, float]:
    """Median minutes per workflow from recent successful GitHub Actions runs, if `gh` works here."""
    if not shutil.which("gh"):
        return {}
    try:
        res = subprocess.run(["gh", "run", "list", "--limit", "60", "--json", "workflowName,createdAt,updatedAt,conclusion"],
                             cwd=root, capture_output=True, text=True, timeout=20)
    except (subprocess.TimeoutExpired, OSError):
        return {}
    if res.returncode != 0:
        return {}
    from datetime import datetime
    per: dict[str, list[float]] = {}
    for r in json.loads(res.stdout or "[]"):
        if r.get("conclusion") != "success":
            continue
        a = datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00"))
        b = datetime.fromisoformat(r["updatedAt"].replace("Z", "+00:00"))
        per.setdefault(r["workflowName"], []).append((b - a).total_seconds() / 60)
    return {k: round(statistics.median(v), 1) for k, v in per.items() if v}


def lane_durations() -> dict[str, float]:
    """Median minutes per command from lanes that finished before."""
    per: dict[str, list[float]] = {}
    from .doctor import _iso_to_ts
    for x in lanes.all_leases():
        if (x.get("outcome") or x["state"]) == "done" and x.get("started") and x.get("ended"):
            per.setdefault(x["command"], []).append((_iso_to_ts(x["ended"]) - _iso_to_ts(x["started"])) / 60)
    return {k: round(statistics.median(v), 1) for k, v in per.items() if v}


def git_issues(root: Path, label: str | None, limit: int = 30) -> list[Candidate]:
    if not shutil.which("gh"):
        return []
    args = ["gh", "issue", "list", "--state", "open", "--limit", str(limit), "--json", "number,title,labels"]
    if label:
        args += ["--label", label]
    try:
        res = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=20)
    except (subprocess.TimeoutExpired, OSError):
        return []
    if res.returncode != 0:
        return []
    out = []
    for issue in json.loads(res.stdout or "[]"):
        c = Candidate(f"issue-{issue['number']}", f"#{issue['number']} {issue['title']}", "agent-task",
                      'claude -p "$(cat "$FLEET_BRIEF")"', f"GitHub issue #{issue['number']}", tools=["claude"])
        c.notes.append("agent task: needs a brief written from the issue; judge scope before offloading")
        c.notes.append("labels: " + ", ".join(lbl["name"] for lbl in issue.get("labels", [])))
        c.verdict, c.score, c.ram_gb = "maybe", 6, 3
        out.append(c)
    return out


def audit(path: str | None = None, issues: str | bool | None = None, use_gh: bool = True) -> dict:
    root_s, name = lanes.repo_info(path)
    root = Path(root_s)
    cands = scan_package_json(root) + scan_python(root) + scan_make(root) + scan_workflows(root) + scan_docker(root)
    ci = ci_durations(root) if use_gh else {}
    past = lane_durations()
    for c in cands:
        if c.command in past:
            c.est_min, c.est_source = past[c.command], "previous lanes"
        elif c.kind == "ci-job":
            wf = next((n.split(": ", 1)[1] for n in c.notes if n.startswith("workflow: ")), None)
            if wf in ci:
                c.est_min, c.est_source = ci[wf], "GitHub Actions median (whole workflow)"
        _score(c)
    if issues:
        cands += git_issues(root, issues if isinstance(issues, str) else None)
    seen, unique = set(), []
    for c in sorted(cands, key=lambda c: -c.score):
        if c.command in seen:
            continue
        seen.add(c.command)
        unique.append(c)
    dirty = bool(subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True).stdout.strip())
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    return {"repo": name, "root": str(root), "head": head, "dirty": dirty,
            "candidates": [asdict(c) for c in unique],
            "summary": {v: sum(c.verdict == v for c in unique) for v in ("good", "maybe", "no")}}


def job_toml(c: dict) -> str:
    """A job file for one candidate. The caller still reviews it before running."""
    lines = [f"# From `fleet audit`: {c['source']}"]
    for b in c["blockers"]:
        lines.append(f"# BLOCKER: {b}")
    for n in c["notes"]:
        lines.append(f"# note: {n}")
    lines += [f"title = {json.dumps(c['title'])}", f"command = {json.dumps(c['command'])}", "", "[needs]",
              f"ram_gb = {c['ram_gb']:g}", f"tools = {json.dumps(c['tools'])}", f"docker = {str(c['docker']).lower()}"]
    if c.get("est_min") is not None:
        lines.append(f"est_min = {c['est_min']:g}")
    return "\n".join(lines) + "\n"


def write_jobs(report: dict, out_dir: Path, verdicts: tuple[str, ...] = ("good",)) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for c in report["candidates"]:
        if c["verdict"] in verdicts and c["kind"] != "agent-task":
            p = out_dir / f"{c['id']}.toml"
            p.write_text(job_toml(c))
            paths.append(p)
    return paths
