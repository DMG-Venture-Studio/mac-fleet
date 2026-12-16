"""fleet audit: find work in a repo that could run on another Mac.

This is the deterministic half. It inventories commands the repo already defines
(package.json scripts, Makefile and justfile targets at the root and in subfolders,
pytest, ruff/mypy, GitHub Actions jobs with their matrices expanded, Dockerfiles),
guesses what each needs, flags what would block it from running headless elsewhere,
and adds durations where history exists: the fleet's own finished lanes first, then
per-job GitHub Actions timings, then whole-workflow medians. CI-derived numbers are
marked as guesses. Deciding which
candidates are worth offloading is a judgment call left to the caller (the
fleet-audit skill, or you).
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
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
# Make/just targets named like a project's own gate (`check`, `test`, `ci`, `verify`, `check-all`...).
CHECK_TARGET = re.compile(r"^(check|checks|test|tests|ci|verify|validate)([-_:.].*)?$")
# Subfolders scanned for Makefiles and justfiles. 4 reaches products/<group>/<app>/<part>/Makefile.
MAKE_DEPTH = 4
SKIP_DIRS = {"node_modules", "vendor", "venv", "__pycache__", "site-packages"}
MATRIX_EXPR = re.compile(r"\$\{\{\s*matrix\.([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)\s*\}\}")
UNEXPANDED = re.compile(r"\$\{\{.*?\}\}", re.S)
GITHUB_FILES = re.compile(r"\$\{?(GITHUB_OUTPUT|GITHUB_ENV|GITHUB_PATH|GITHUB_STEP_SUMMARY|GITHUB_STATE)\b")
WORKSPACE_EXPR = re.compile(r"^\$\{\{\s*github\.workspace\s*\}\}/?")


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
    est_guess: bool = False  # True when the estimate comes from CI runners, not from fleet lanes
    blockers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    verdict: str = "good"  # good | maybe | no
    score: float = 0
    ci_workflow: str | None = None  # for CI jobs: workflow name, and the job name as the Actions API reports it
    ci_job: str | None = None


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


def _scan_dirs(root: Path, depth: int = MAKE_DEPTH) -> list[Path]:
    """The repo root and its subfolders down to `depth`, skipping hidden, vendored and git-ignored ones.

    Walks one level at a time and asks `git check-ignore` once per level.
    """
    out, level = [Path(".")], [Path(".")]
    for _ in range(depth):
        children = []
        for d in level:
            try:
                entries = sorted(os.scandir(root / d), key=lambda e: e.name)
            except OSError:
                continue
            for e in entries:
                if e.is_dir(follow_symlinks=False) and not e.name.startswith(".") and e.name not in SKIP_DIRS:
                    children.append(d / e.name)
        if not children:
            break
        ignored = _git_ignored(root, children)
        level = [c for c in children if c.as_posix() not in ignored]
        out += level
    return out


def _git_ignored(root: Path, paths: list[Path]) -> set[str]:
    try:
        res = subprocess.run(["git", "-C", str(root), "check-ignore", "--stdin"], input="\n".join(p.as_posix() for p in paths),
                             capture_output=True, text=True, timeout=20)
    except (subprocess.TimeoutExpired, OSError):
        return set()
    return {line.strip().rstrip("/") for line in res.stdout.splitlines() if line.strip()}


def scan_make(root: Path, depth: int = MAKE_DEPTH) -> list[Candidate]:
    """Makefile and justfile targets at the root and in subfolders.

    At the root every target is listed. In subfolders only targets that look like work
    (check, test, lint, build and so on) are, so a project's dozens of helper targets don't
    drown the list. Subfolder targets run from the root: `make -C <dir> <target>`.
    """
    out = []
    for d in _scan_dirs(root, depth):
        rel = "" if d == Path(".") else d.as_posix()
        for fname, runner, pat in (("Makefile", "make", r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?!=)"),
                                   ("justfile", "just", r"^([a-z0-9][a-z0-9_-]*)(?:\s+[^:=]*)?:(?!=)")):
            p = root / d / fname
            if not p.is_file():
                continue
            try:
                text = p.read_text()
            except (OSError, UnicodeDecodeError):
                continue
            seen = set()
            for i, line in enumerate(text.splitlines(), 1):
                m = re.match(pat, line)
                if not m or m.group(1).startswith(".") or m.group(1) in ("all", "default", "help", "clean", "install"):
                    continue
                name = m.group(1)
                if name in seen:
                    continue
                seen.add(name)
                gate = bool(CHECK_TARGET.match(name))
                kind = "test" if gate else _kind(name, "")
                if rel and kind == "other":
                    continue
                if not rel:
                    cmd = f"{runner} {name}"
                elif runner == "make":
                    cmd = f"make -C {shlex.quote(rel)} {name}"
                else:
                    cmd = f"cd {shlex.quote(rel)} && just {name}"
                c = Candidate(f"{runner}-{_slug(rel) + '-' if rel else ''}{_slug(name)}", cmd if rel else f"{runner} {name}",
                              kind, cmd, f"{rel + '/' if rel else ''}{fname}:{i}", tools=[runner])
                if gate:
                    c.notes.append(f"the {rel or 'repo'} project's own {name} target: a good whole-suite job")
                out.append(_judge(c, name))
    return out


# ---------- GitHub Actions ----------

def _render(v) -> str:
    """A matrix value as GitHub Actions writes it into a command."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def _subst(text: str, combo: dict | None, missing: str | None = None) -> str:
    """Replace `${{ matrix.key }}` (and `${{ matrix.key.sub }}`) with this combination's values.

    A key this combination lacks becomes `missing`, as on GitHub where it reads as an empty
    string; with missing=None (the matrix is unknown) it's left in place.
    """
    def one(m: re.Match) -> str:
        cur = combo or {}
        for part in m.group(1).split("."):
            if not isinstance(cur, dict) or part not in cur:
                return m.group(0) if missing is None else missing
            cur = cur[part]
        return _render(cur)
    return MATRIX_EXPR.sub(one, text)


def matrix_combos(strategy) -> list[dict] | None:
    """Every combination a job's `strategy.matrix` runs, following GitHub's include/exclude rules.

    Returns [{}] for a job without a matrix, and None when the matrix is an expression
    (`${{ fromJSON(...) }}`) that can only be known on GitHub.
    """
    m = strategy.get("matrix") if isinstance(strategy, dict) else None
    if m is None:
        return [{}]
    if not isinstance(m, dict):
        return None
    keys = [k for k in m if k not in ("include", "exclude")]
    lists = []
    for k in keys:
        v = m[k]
        if isinstance(v, str) and "${{" in v:
            return None
        lists.append(v if isinstance(v, list) else [v])
    combos = [dict(zip(keys, vals, strict=True)) for vals in itertools.product(*lists)] if keys else []
    excludes = [e for e in (m.get("exclude") or []) if isinstance(e, dict)] if isinstance(m.get("exclude"), list) else []
    combos = [c for c in combos
              if not any(all(k in c and _render(c[k]) == _render(v) for k, v in e.items()) for e in excludes)]
    originals = [dict(c) for c in combos]
    includes = m.get("include") if isinstance(m.get("include"), list) else []
    for inc in includes:
        if not isinstance(inc, dict):
            continue
        matched = False
        # An include extends every original combination it doesn't contradict; otherwise it's a new combination.
        for c, orig in zip(combos, originals, strict=False):
            if all(_render(orig[k]) == _render(v) for k, v in inc.items() if k in orig):
                c.update(inc)
                matched = True
        if not matched:
            combos.append(dict(inc))
    if not keys and not includes:
        return [{}]
    return combos


def _workdir(raw, combo: dict | None) -> str:
    if raw is None:
        return ""
    wd = WORKSPACE_EXPR.sub("", _subst(str(raw).strip(), combo, None if combo is None else "")).strip()
    return "" if wd in ("", ".", "./") else wd.rstrip("/")


def _run_cmd(steps: list[tuple[str, str]]) -> str:
    """Join run steps into one command, each in its working directory.

    Consecutive steps in the same directory share one `cd`. With one directory throughout
    it's `cd <dir> && ...`; otherwise each group that needs a directory is a subshell, so the
    next step starts from the repo root as on GitHub. One-line steps are chained with `&&`.
    A multi-line step (an `if` block, a variable used by the next line) can't be flattened
    that way, so the command becomes a script and that step runs under
    `bash -e -o pipefail`, as GitHub runs it (lanes run commands under zsh).
    """
    groups: list[tuple[str, list[str]]] = []
    for wd, r in steps:
        if groups and groups[-1][0] == wd:
            groups[-1][1].append(r)
        else:
            groups.append((wd, [r]))
    if not any("\n" in r for _, r in steps):
        if len(groups) == 1:
            wd, rs = groups[0]
            body = " && ".join(rs)
            return f"cd {shlex.quote(wd)} && {body}" if wd else body
        return " && ".join(f"(cd {shlex.quote(wd)} && {' && '.join(rs)})" if wd else " && ".join(rs) for wd, rs in groups)
    tag = "FLEET_STEP"
    while any(line.strip() == tag for _, r in steps for line in r.splitlines()):
        tag += "_"
    lines = ["set -e"]
    shared = len(groups) == 1
    for wd, rs in groups:
        sub = bool(wd) and not shared
        if sub:
            lines.append("(")
        if wd:
            lines.append(f"cd {shlex.quote(wd)}")
        for r in rs:
            lines += [f"bash -e -o pipefail <<'{tag}'", r, tag] if "\n" in r else [r]
        if sub:
            lines.append(")")
    return "\n".join(lines)


def _env_keys(*blocks) -> list[str]:
    return sorted({k for b in blocks if isinstance(b, dict) for k in b})


def scan_workflows(root: Path, skipped: list[dict] | None = None) -> list[Candidate]:
    """One candidate per job, or per matrix combination, with `${{ matrix.* }}` filled in.

    A candidate whose command still holds a `${{ ... }}` after that can't run as written:
    it's left out and recorded in `skipped`.
    """
    out = []
    skipped = skipped if skipped is not None else []
    wf_dir = root / ".github" / "workflows"
    for wf in sorted(wf_dir.glob("*.y*ml")) if wf_dir.exists() else []:
        try:
            doc = yaml.safe_load(wf.read_text()) or {}
        except yaml.YAMLError:
            continue
        if not isinstance(doc, dict):
            continue
        wf_name = doc.get("name") or wf.stem
        wf_wd = ((doc.get("defaults") or {}).get("run") or {}).get("working-directory")
        for job_id, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            job_wd = ((job.get("defaults") or {}).get("run") or {}).get("working-directory")
            steps = [s for s in job.get("steps") or [] if isinstance(s, dict)]
            raw_runs = [(s.get("working-directory", job_wd if job_wd is not None else wf_wd), str(s["run"]).strip())
                        for s in steps if "run" in s]
            if not raw_runs:
                continue
            foreign = sorted({str(s["uses"]).split("@")[0] for s in steps
                              if "uses" in s and "run" not in s and not str(s["uses"]).startswith(SAFE_ACTIONS)})
            secrets = any("secrets." in json.dumps(s) for s in steps)
            env = _env_keys(doc.get("env"), job.get("env"), *(s.get("env") for s in steps))
            combos = matrix_combos(job.get("strategy"))
            dynamic = combos is None
            for combo in combos if combos is not None else [None]:
                miss = None if dynamic else ""
                runs = [(_workdir(wd, combo), _subst(r, combo, miss)) for wd, r in raw_runs]
                combo = combo or {}
                cmd = _run_cmd(runs)
                if "name" in job:
                    api_name = _subst(str(job["name"]), combo, miss)
                elif combo:
                    api_name = f"{job_id} ({', '.join(_render(v) for v in combo.values())})"
                else:
                    api_name = str(job_id)
                title = f"CI: {wf_name} / {api_name}"
                source = f".github/workflows/{wf.name} jobs.{job_id}" + (
                    f" matrix {', '.join(f'{k}={_render(v)}' for k, v in combo.items())}" if combo else "")
                left = UNEXPANDED.findall(cmd)
                if left:
                    skipped.append({"title": title, "source": source, "unexpanded": sorted(set(left))[:5],
                                    "reason": "matrix comes from an expression" if dynamic else "uses values only GitHub knows"})
                    continue
                cid = f"ci-{_slug(wf.stem)}-{_slug(job_id)}" + (f"-{_slug('-'.join(_render(v) for v in combo.values()))}" if combo else "")
                c = Candidate(cid, title, "ci-job", cmd, source,
                              tools=sorted({t for _, r in runs for t in _first_tool(r)}),
                              docker=bool(job.get("services")) or "docker" in cmd or bool(job.get("container")),
                              ci_workflow=wf_name, ci_job=api_name)
                c.notes.append(f"runs-on: {job.get('runs-on', '')}")
                if foreign:
                    c.blockers.append(f"uses actions with no local equivalent: {', '.join(foreign)[:120]}")
                gh_files = sorted(set(GITHUB_FILES.findall(cmd)))
                if gh_files:
                    c.blockers.append(f"writes to {', '.join('$' + f for f in gh_files)}, files only a GitHub runner has; "
                                      "point them at a scratch file in the job's env")
                if secrets:
                    c.blockers.append("reads GitHub secrets; the worker needs the same values in its environment")
                if env:
                    c.notes.append(f"CI sets env {', '.join(env)[:160]}; give the lane the same")
                if job.get("services"):
                    c.notes.append("uses service containers; run them with Docker on the worker")
                if dynamic:
                    c.notes.append("matrix comes from an expression; this is the job without it")
                c.notes.append(f"workflow: {wf_name}")
                out.append(_judge(c, str(job_id)))
    return out


def scan_docker(root: Path) -> list[Candidate]:
    if not (root / "Dockerfile").exists():
        return []
    c = Candidate("docker-build", "docker build", "build", f"docker build -t {_slug(root.name)}:lane .", "Dockerfile",
                  tools=["docker"], docker=True)
    c.notes.append("amd64 images build natively on Intel workers; arm64 on Apple Silicon")
    return [_judge(c, "build")]


# ---------- durations ----------

def _gh_json(args: list[str], root: Path):
    """Run `gh ... --json` in the repo; None when gh is missing, fails or times out."""
    if not shutil.which("gh"):
        return None
    try:
        res = subprocess.run(["gh", *args], cwd=root, capture_output=True, text=True, timeout=20)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    try:
        return json.loads(res.stdout or "null")
    except ValueError:
        return None


def _minutes(a: str | None, b: str | None) -> float | None:
    from datetime import datetime
    if not a or not b:
        return None
    try:
        t0 = datetime.fromisoformat(a.replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(b.replace("Z", "+00:00"))
    except ValueError:
        return None
    m = (t1 - t0).total_seconds() / 60
    return m if m >= 0 else None


def _medians(per: dict) -> dict:
    return {k: (round(statistics.median(v), 1), len(v)) for k, v in per.items() if v}


def ci_timings(root: Path, runs_per_workflow: int = 5, max_views: int = 20) -> dict:
    """GitHub Actions timings from recent successful runs.

    Returns {"workflow": {wf: (median_min, n)}, "job": {(wf, job_name): (median_min, n)},
    "job_base": {(wf, job_name_without_matrix_suffix): (median_min, n)}}. Per-job timings
    come from `gh run view <id> --json jobs` on up to `runs_per_workflow` runs per workflow;
    skipped and failed jobs are left out.
    """
    out = {"workflow": {}, "job": {}, "job_base": {}}
    runs = _gh_json(["run", "list", "--limit", "60", "--json", "databaseId,workflowName,createdAt,updatedAt,conclusion"], root)
    if not isinstance(runs, list):
        return out
    whole: dict[str, list[float]] = {}
    picked: dict[str, list[int]] = {}
    for r in runs:
        if r.get("conclusion") != "success":
            continue
        m = _minutes(r.get("createdAt"), r.get("updatedAt"))
        if m is not None:
            whole.setdefault(r["workflowName"], []).append(m)
        ids = picked.setdefault(r["workflowName"], [])
        if len(ids) < runs_per_workflow and r.get("databaseId"):
            ids.append(r["databaseId"])
    out["workflow"] = _medians(whole)
    jobs: dict[tuple, list[float]] = {}
    base: dict[tuple, list[float]] = {}
    views = 0
    for wf, ids in picked.items():
        for rid in ids:
            if views >= max_views:
                break
            views += 1
            data = _gh_json(["run", "view", str(rid), "--json", "jobs"], root)
            for j in (data or {}).get("jobs") or []:
                if j.get("conclusion") != "success":
                    continue
                m = _minutes(j.get("startedAt"), j.get("completedAt"))
                if m is None:
                    continue
                jobs.setdefault((wf, j["name"]), []).append(m)
                base.setdefault((wf, re.sub(r" \(.*\)$", "", j["name"])), []).append(m)
    out["job"], out["job_base"] = _medians(jobs), _medians(base)
    return out


def ci_durations(root: Path) -> dict[str, float]:
    """Median minutes per workflow (whole run). Kept for callers that only want that."""
    return {k: v[0] for k, v in ci_timings(root, runs_per_workflow=0).get("workflow", {}).items()}


def lane_durations(repo: str | None = None) -> dict[str, tuple[float, int]]:
    """Median minutes and count per command, from this fleet's lanes that finished cleanly (in `repo`, if given)."""
    per: dict[str, list[float]] = {}
    from .doctor import _iso_to_ts
    for x in lanes.all_leases():
        if repo and x.get("repo_name") != repo:
            continue
        if (x.get("outcome") or x["state"]) == "done" and x.get("started") and x.get("ended"):
            t0, t1 = _iso_to_ts(x["started"]), _iso_to_ts(x["ended"])
            if t0 and t1 >= t0:
                per.setdefault(x["command"], []).append((t1 - t0) / 60)
    return _medians(per)


def estimate(c: Candidate, past: dict, ci: dict) -> None:
    """Fill est_min/est_source/est_guess, trusting the fleet's own lanes over CI runners."""
    if c.command in past:
        m, n = past[c.command]
        c.est_min, c.est_source, c.est_guess = m, f"fleet lanes: median of {n} finished run(s)", False
        return
    if c.kind != "ci-job" or not c.ci_workflow:
        return
    wf, job = c.ci_workflow, c.ci_job or ""
    base = re.sub(r" \(.*\)$", "", job)
    for table, key, what in (("job", (wf, job), "this job"), ("job_base", (wf, base), "this job across its matrix"),
                             ("workflow", wf, "the whole workflow")):
        hit = ci.get(table, {}).get(key)
        if hit:
            m, n = hit
            c.est_min, c.est_guess = m, True
            c.est_source = f"guess: GitHub Actions median for {what} ({n} run(s)); a CI runner, not a fleet worker"
            return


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
    skipped: list[dict] = []
    cands = (scan_package_json(root) + scan_python(root) + scan_make(root) + scan_workflows(root, skipped)
             + scan_docker(root))
    ci = ci_timings(root) if use_gh and any(c.kind == "ci-job" for c in cands) else {}
    past = lane_durations(name)
    for c in cands:
        estimate(c, past, ci)
        _score(c)
    if issues:
        cands += git_issues(root, issues if isinstance(issues, str) else None)
    seen, unique = set(), []
    for c in sorted(cands, key=lambda c: -c.score):
        if c.command in seen:
            continue
        seen.add(c.command)
        unique.append(c)
    policy = agent_policy(root, name, unique)
    dirty = bool(subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True).stdout.strip())
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    return {"repo": name, "root": str(root), "head": head, "dirty": dirty,
            "candidates": [asdict(c) for c in unique],
            "skipped": skipped,
            "agent_policy": policy,
            "summary": {**{v: sum(c.verdict == v for c in unique) for v in ("good", "maybe", "no")},
                        "skipped_unexpanded": len(skipped)}}


COMPOSE_FILES = ("compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")


def agent_policy(root: Path, name: str, cands: list[Candidate]) -> dict:
    """Whether the repo has a committed .fleet/agents.toml, and if not, a drafted one to offer.

    The draft is only text: the audit never writes it. tests -> `fleet test` with the detected runner and
    needs, implement -> claude-sonnet-5-5 with a budget, plan and review -> the chair."""
    from . import agents, config, testrun
    out = {"present": False, "path": str(root / agents.POLICY_FILE), "draft": None, "error": None}
    try:
        cfg = config.load()
        known = agents.known_models(cfg)
    except (ValueError, OSError):
        cfg, known = None, list(agents.DEFAULT_MODELS)
    try:
        if agents.load(str(root), "HEAD", known) is not None:
            out["present"] = True
            return out
    except agents.PolicyError as e:
        out["present"], out["error"] = True, str(e)
        return out
    tests = [c for c in cands if c.kind in ("test", "e2e", "ci-job") and c.verdict != "no"]
    pytest = next((c for c in cands if c.id == "pytest"), None)
    runner = None
    if pytest is not None:
        runner = " ".join(testrun.default_runner(cfg, str(root), name)) if cfg else "uv run pytest"
        command = "fleet test -- <pytest args>"
    elif tests:
        command = f"fleet exec -- {tests[0].command.splitlines()[0]}"
    else:
        command = None
    docker = any(c.docker for c in tests) or any((root / f).exists() for f in COMPOSE_FILES)
    env = sorted({n.strip() for c in tests for note in c.notes if note.startswith("CI sets env ")
                  for n in note[len("CI sets env "):].split(";")[0].split(",") if re.fullmatch(r"\s*[A-Z_][A-Z0-9_]*\s*", n)})
    out["draft"] = agents.draft(name, {"command": command, "runner": runner, "needs": {"docker": True} if docker else {},
                                       "env": env}, known)
    return out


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
        lines.insert(1, f"# estimate: {c['est_min']:g} min from {c.get('est_source') or 'unknown'}")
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
