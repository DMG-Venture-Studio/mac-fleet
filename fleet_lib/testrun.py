"""`fleet test -- <pytest args>`: one pytest suite across every free lane, one result back.

1. Collect once: `pytest --collect-only -q <args>` in a lane (or here with --collect-local), with
   fleet_test_plugin.py loaded so the node ids, serial markers and pytest-xdist come back as JSON.
2. Balance by test id, not by file: each id's duration comes from the per-repo store
   (<state>/durations/<hash of repo_identity>.json), fed by every run; unknown ids get the median known duration
   (or 1 s). Longest-processing-time-first packing onto shards x CPUs. Serial-marked tests get a
   shard of their own, run with -n 0.
3. Place: runs started together share the free lanes max-min (fleet_lib/fairshare.py); a run that finds
   every reachable worker busy waits, holding nothing, and never packs the whole suite onto the first lane
   that frees.
   Run: the working tree is snapshotted once and handed to each worker once; every shard is a lane
   (warm slot, the repo's .fleet/lane-pre.sh / lane-post.sh) running pytest on its ids, read from a
   file, with -n $FLEET_CPUS when xdist is there and --junitxml into the lane's directory.
4. Merge: each shard's junit and per-test report come back; one junit, a short summary, exit 0
   (all passed) or 1 (test failures). Fleet failures keep their FLEET-ERROR codes (fleet_lib/wait.py).

Never a hard dependency, never a swamp: with every reachable worker busy the run waits (--wait-max, then exit 120); only with no worker reachable, every one a misfit, or --here does it run here, split across local processes,
and --remote-only turns that into exit 120 (125 for a failed hand-off) with nothing run here.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import io
import json
import math
import os
import posixpath
import re
import secrets
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tarfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import agents, config, events, exec_, fairshare, lanes, loadguard, local, out, probe, remote, wait, waitroom
from .place import Needs

PLUGIN = Path(__file__).with_name("fleet_test_plugin.py")
DEFAULT_SERIAL = ["serial"]
DEFAULT_MAX_SHARDS = 16
DEFAULT_WAIT_MAX = "30m"
REPROBE_S = waitroom.REPROBE_S  # a waiting run asks the workers again at most this often
DEFAULT_MIN_SHARD_S = 10.0
UNKNOWN_S = 1.0  # a test nobody has timed yet, when nothing in the repo has been timed either
EMA = 0.5  # weight of the newest timing in the store
TESTS_FAILED = 1
SUMMARY_LINES = 20
_BAD = ("failed", "error")


class StaleCollection(Exception):
    """A shard of a run that used a cached collection could not find a test id it was given."""


class TestRunError(Exception):
    """The run can't go on; `code` is the exit code, `state` a FLEET_FAILURES state or None."""

    def __init__(self, msg: str, code: int, state: str | None = None):
        super().__init__(msg)
        self.code, self.state = code, state


# ---------- runner and arguments ----------

def split_runner(argv: list[str]) -> tuple[list[str] | None, list[str]]:
    """`-- uv run pytest -x` is a runner plus args; `-- -x tests/` is args only.

    A runner is everything up to the first word that is pytest (or ends in /pytest), when the first
    word is a command: not an option, not a path here, not a node id."""
    argv = list(argv)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv or argv[0].startswith("-") or "::" in argv[0] or os.path.exists(argv[0]) and "/" in argv[0]:
        return None, argv
    for i, a in enumerate(argv[:8]):
        if a.rsplit("/", 1)[-1] in ("pytest", "py.test"):
            return argv[:i + 1], argv[i + 1:]
    return None, argv


def default_runner(cfg: config.Config, repo: str, name: str, policy_runner: str | None = None) -> list[str]:
    """[repos.<name>] test_runner, the repo's policy ([roles.test] runner), [test] runner, else a guess from the
    lock file at the repo root."""
    for raw in ((cfg.repos.get(name) or {}).get("test_runner"), policy_runner, (cfg.test or {}).get("runner")):
        if raw:
            if not isinstance(raw, str):
                raise ValueError("test runner must be a string, e.g. \"uv run pytest\"")
            return shlex.split(raw)
    root = Path(repo)
    if (root / "uv.lock").exists():
        return ["uv", "run", "pytest"]
    if (root / "poetry.lock").exists():
        return ["poetry", "run", "pytest"]
    return ["python3", "-m", "pytest"]


# What [repos.<name>] test_needs may set: the parts of [needs] a test suite has, not cpus (--cpus), image or the
# placement hints a run sets itself.
TEST_NEEDS_KEYS = ("docker", "secrets", "ram_gb", "tools", "arch", "data")
IDS_FILE = "test-ids"  # a shard's ids, sent in the lane payload's files/ (lanes._payload)


def repo_test_needs(cfg: config.Config, name: str, docker: bool = False, secrets: list[str] | None = None,
                    policy_needs: dict | None = None) -> dict:
    """What every lane of a `fleet test` run needs: the repo's agent policy ([roles.test] needs in its
    committed .fleet/agents.toml), [repos.<name>] test_needs in fleet.toml, plus --docker and --secret.

    `test_needs = {docker = true, secrets = ["DATABASE_URL"], ram_gb = 6}` lets a repo whose suite needs a
    Docker engine and a secret run `fleet test` with no flags. Validated like a job's [needs]."""
    raw = (cfg.repos.get(name) or {}).get("test_needs") or {}
    needs: dict = {}
    named: list[str] = []
    for where, part in (("[roles.test] needs in .fleet/agents.toml", policy_needs or {}),
                        (f"[repos.{name}] test_needs", raw)):
        if not isinstance(part, dict):
            raise ValueError(f"{where} must be a table, e.g. {{docker = true, secrets = [\"DATABASE_URL\"]}}")
        unknown = sorted(set(part) - set(TEST_NEEDS_KEYS))
        if unknown:
            raise ValueError(f"{where}: unknown keys {', '.join(unknown)} (it takes {', '.join(TEST_NEEDS_KEYS)})")
        named += list(part.get("secrets") or [])
        needs.update({k: v for k, v in part.items() if k != "secrets"})
    if docker:
        needs["docker"] = True
    named += list(secrets or [])
    if named:
        needs["secrets"] = config.check_secret_names(named, f"[repos.{name}] test_needs.secrets / --secret")
    Needs.from_dict(needs)  # same checks as a job's [needs]: arch, data, ram_gb types
    return needs


_JUNIT_RE = re.compile(r"^--junit-?xml(=(.*))?$")
_N_RE = re.compile(r"^(-n|--numprocesses)(=?.*)$")


def take_junit(args: list[str]) -> tuple[list[str], str | None]:
    """Drop --junitxml from the pytest args (fleet adds its own per shard); return where it pointed."""
    out, path, skip = [], None, False
    for i, a in enumerate(args):
        if skip:
            skip = False
            continue
        m = _JUNIT_RE.match(a)
        if m:
            if m.group(1):
                path = m.group(2)
            elif i + 1 < len(args):
                path, skip = args[i + 1], True
            continue
        out.append(a)
    return out, path


def has_numprocesses(args: list[str]) -> bool:
    return any(_N_RE.match(a) for a in args)


def xdist_disabled(args: list[str]) -> bool:
    return any(a in ("no:xdist", "-pno:xdist") for a in args) or "-p no:xdist" in " ".join(args)


def strip_positionals(args: list[str], positionals: list[str]) -> list[str]:
    """The options without the paths and node ids pytest read as positionals (a shard passes its own)."""
    out = list(args)
    for p in positionals:
        for i in range(len(out) - 1, -1, -1):
            if out[i] == p:
                del out[i]
                break
    return out


# ---------- the collection cache ----------
# Why it is keyed this way, and what it misses on purpose: docs/tech/architecture.md.

# Every file pytest reads its configuration from (pytest 9 adds the three dotted and .toml ones), and
# the lock files that decide which plugins are installed.
CONFIG_NAMES = {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "setup.cfg", "tox.ini",
                "uv.lock", "poetry.lock"}
_REQUIREMENTS = re.compile(r"requirements.*\.txt")


def _named_files(tree: dict[str, str], pyargs: list[str], rel: str) -> dict[str, str]:
    """Files of the snapshot the pytest arguments name (`-c ci.ini`, `-cci.ini`, `-qc=ci.ini`,
    `--config-file=ci.toml`, a test file)."""
    out = {}
    for a in pyargs:
        toks = [a, a.partition("=")[2]]
        if a.startswith("-") and not a.startswith("--"):
            # A short option takes its value attached, after any flags bundled before it (`-qcci.ini`).
            toks += [a[i:] for i in range(2, len(a))]
        for tok in toks:
            if tok and not tok.startswith("-"):
                p = posixpath.normpath(posixpath.join(rel or ".", tok.partition("::")[0]))
                if p in tree:
                    out[p] = tree[p]
    return out


# pytest's short options that take no value, so another option's letter may follow one in the same token.
_SHORT_FLAGS = set("xvqslhV")
# pytest's short options that take a value: whatever follows one in the same token is that value.
_SHORT_VALUED = set("kmorWn")


def args_cacheable(pyargs: list[str]) -> bool:
    """Whether a collection under these pytest arguments may be read from or written to the cache.

    Only when they name no file of configuration or arguments and no plugin: no `-c` or
    `--config-file`, no `@file` of more arguments, no `-p`. What such a file or module does to the
    test list cannot be seen from the snapshot's names and configuration files, so a run that names
    one always collects afresh. Every token is read as if it could be an option, and a short option
    this does not know is read as a flag, so a doubtful spelling collects afresh rather than hits."""
    for a in pyargs:
        if a.startswith("@"):
            return False
        if a.startswith("--"):
            name = a.partition("=")[0]
            if len(name) >= len("--con") and "--config-file".startswith(name):
                return False  # the option, or an abbreviation an option parser may accept
        elif a.startswith("-"):
            for ch in a[1:]:
                if ch in "cp":
                    return False
                if ch in _SHORT_VALUED or ch == "=":
                    break
                # a flag, known (`_SHORT_FLAGS`) or not: the next letter may be another option
    return True


def collection_key(tree: dict[str, str], runner: list[str], pyargs: list[str], rel: str,
                   serial_markers: list[str], plugin_hash: str) -> str:
    """The cache key: what decides which tests exist that a source edit cannot change.

    `tree` maps each path of the snapshot to its blob id. The configuration files and any file the
    arguments name are in it by content. Every path is in it by name, whatever its type: pytest
    collects more than `.py` files (`test*.txt` doctests by default, any `doctest_glob`, a plugin's
    own files), so adding, removing or renaming any file collects afresh. Test modules and conftests
    are not in the key by content (they are in the entry, checked by blob id), so editing one, or a
    source file, does not change the key. Bytecode under `__pycache__`, which pytest never collects
    and a repository may not ignore, is left out, or every run would change the key of the next."""
    configs = {p: b for p, b in tree.items()
               if posixpath.basename(p) in CONFIG_NAMES or _REQUIREMENTS.fullmatch(posixpath.basename(p))}
    configs.update(_named_files(tree, pyargs, rel))
    parts = {"configs": sorted(configs.items()), "paths": sorted(p for p in tree if "__pycache__" not in p.split("/")),
             "runner": runner, "args": pyargs, "rel": rel, "serial": serial_markers, "plugin": plugin_hash}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:32]


def entry_files(tree: dict[str, str], rel: str, data: dict) -> dict[str, str] | None:
    """Blob id of every conftest.py and every collected module, or None when one is not in the snapshot."""
    names = [to_repo(rel, m) for m in data.get("modules") or []]
    names += [p for p in tree if posixpath.basename(p) == "conftest.py"]
    files = {}
    for n in dict.fromkeys(names):
        if n not in tree:
            return None
        files[n] = tree[n]
    return files


def entry_valid(entry, tree: dict[str, str]) -> bool:
    """A stored entry still describes this snapshot: well formed, and every file it recorded unchanged."""
    try:
        data, files = entry["data"], entry["files"]
        return (isinstance(data["items"], list) and bool(data["items"]) and isinstance(files, dict)
                and all(tree.get(p) == b for p, b in files.items())
                and {p for p in tree if posixpath.basename(p) == "conftest.py"} <= set(files))
    except (KeyError, TypeError):
        return False


def snapshot_tree(repo: str, sha: str) -> dict[str, str]:
    res = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-z", sha], capture_output=True)
    if res.returncode != 0:
        raise lanes.LaneError(f"git ls-tree: {res.stderr.decode(errors='replace').strip()}")
    tree = {}
    for row in filter(None, res.stdout.decode(errors="surrogateescape").split("\0")):
        meta, _, path = row.partition("\t")
        tree[path] = meta.split()[2]
    return tree


def cache_file(name: str, key: str) -> Path:
    config.retire_old_name(config.COLLECT_CACHE)  # never read again: the cache lives under its .noindex name
    return config.COLLECT_CACHE / name / f"{key}.json"


def read_entry(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def write_entry(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(entry))
    tmp.replace(path)  # atomic: two runs writing at once leave one whole entry


# ---------- ids ----------

def to_repo(rel: str, typed: str) -> str:
    """A node id typed from <repo>/<rel> -> the same id relative to the repo root (the store's key)."""
    path, sep, rest = typed.partition("::")
    return posixpath.normpath(posixpath.join(rel or ".", path)) + sep + rest


def from_repo(rel: str, rid: str) -> str:
    path, sep, rest = rid.partition("::")
    return posixpath.relpath(path, rel or ".") + sep + rest


# ---------- durations ----------

def _git_lines(root: str, *args: str) -> list[str]:
    res = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True)
    return res.stdout.split() if res.returncode == 0 else []


def normal_url(url: str) -> str:
    """One remote however it is written: https, ssh and `git@host:a/b` all read `host/a/b`."""
    url = url.strip()
    m = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://([^/]*)(.*)$", url)
    if m:
        host, path = m[1].rsplit("@", 1)[-1], m[2]
    else:
        m = re.match(r"^(?:[^/@:]+@)?([^/:]{2,}):(.*)$", url)  # scp-like
        if not m:
            return url.rstrip("/").removesuffix(".git").rstrip("/")  # a path
        host, path = m[1], m[2]
    return f"{host.lower()}/{path.strip('/').removesuffix('.git').rstrip('/')}"


def repo_identity(root: str) -> str:
    """What test times are stored under: the first root commit, so clones, worktrees and forks share them
    whatever their remotes; with no commits, the `origin` URL; with neither, the folder name. A shallow
    clone's oldest commit is only where it was cut, so it goes by its `origin` too."""
    if _git_lines(root, "rev-parse", "--is-shallow-repository") != ["true"]:
        roots = _git_lines(root, "rev-list", "--max-parents=0", "HEAD")
        if roots:
            return sorted(roots)[0]
    url = _git_lines(root, "config", "--get", "remote.origin.url")
    return normal_url(" ".join(url)) if url else os.path.basename(os.path.realpath(root))


def _durations_path(identity: str) -> Path:
    return config.DURATIONS / f"{hashlib.sha256(identity.encode()).hexdigest()[:16]}.json"


def _times(data: object) -> dict[str, float]:
    try:
        return {k: float(v) for k, v in (data.get("tests") or {}).items()}
    except (ValueError, TypeError, AttributeError):
        return {}


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_durations(identity: str) -> dict[str, float]:
    data = _read_json(_durations_path(identity))
    return _times(data) if data.get("identity") == identity else {}


@contextlib.contextmanager
def _durations_lock():
    config.DURATIONS.mkdir(parents=True, exist_ok=True)
    with open(config.DURATIONS / ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def _write_durations(identity: str, tests: dict[str, float]) -> None:
    p = _durations_path(identity)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"v": 1, "identity": identity, "updated": events.now_iso(), "tests": tests},
                              indent=0, sort_keys=True))
    tmp.replace(p)


def plan_durations(identity: str, name: str, ids: list[str]) -> dict[str, float]:
    """The times a run plans with. A repository with no file of its own yet takes over the old per-folder one
    (`<folder name>.json`) if at least half of that file's tests are in this collection; either way the old
    file is renamed and never read again, since another repository of the same folder name may have made it."""
    old = config.DURATIONS / f"{name}.json"
    with _durations_lock():
        if not _durations_path(identity).exists() and old.exists():
            times = _times(_read_json(old))
            if times and 2 * len(set(times) & set(ids)) >= len(times):
                _write_durations(identity, times)
            old.replace(old.with_name(f"{old.name}.migrated"))
        return load_durations(identity)


def save_durations(identity: str, timed: dict[str, float]) -> None:
    """Fold this run's timings into the store, under a lock (two runs of one repo may finish together)."""
    if not timed:
        return
    with _durations_lock():
        store = load_durations(identity)
        for k, v in timed.items():
            old = store.get(k)
            store[k] = round(v if old is None else EMA * v + (1 - EMA) * old, 4)
        _write_durations(identity, store)


def estimate(ids: list[str], store: dict[str, float]) -> tuple[dict[str, float], int]:
    """Seconds per id: the store's, else the median of what the store knows (else UNKNOWN_S).
    Returns (estimates, how many were guessed)."""
    default = statistics.median(store.values()) if store else UNKNOWN_S
    out, guessed = {}, 0
    for i in ids:
        if i in store:
            out[i] = store[i]
        else:
            out[i], guessed = default, guessed + 1
    return out, guessed


# ---------- packing ----------

def lpt(weights: dict[str, float], bins: int) -> list[list[str]]:
    """Longest processing time first: heaviest item to the lightest bin. Deterministic."""
    bins = max(1, bins)
    loads = [0.0] * bins
    out: list[list[str]] = [[] for _ in range(bins)]
    for k in sorted(weights, key=lambda x: (-weights[x], x)):
        b = min(range(bins), key=lambda i: (loads[i], i))
        out[b].append(k)
        loads[b] += weights[k]
    return out


def shard_time(ids: list[str], est: dict[str, float], cpus: int) -> float:
    """Predicted wall time of one shard: its tests LPT-packed onto `cpus` workers (xdist)."""
    return max((sum(est[i] for i in b) for b in lpt({i: est[i] for i in ids}, cpus)), default=0.0)


def pack(ids: list[str], est: dict[str, float], shards: int, cpus: int = 1, by: str = "id") -> list[list[str]]:
    """Split ids into `shards` lists. by="id": LPT over shards x cpus slots, each shard taking `cpus`
    of them (xdist balances inside a shard). by="file": whole files, LPT by file total (to compare)."""
    shards = max(1, min(shards, len(ids))) if ids else 1
    if by == "file":
        files: dict[str, list[str]] = {}
        for i in ids:
            files.setdefault(i.partition("::")[0], []).append(i)
        groups = lpt({f: sum(est[i] for i in v) for f, v in files.items()}, shards)
        out = [[i for f in g for i in files[f]] for g in groups]
    else:
        slots = lpt({i: est[i] for i in ids}, shards * max(1, cpus))
        out = [[i for s in slots[k::shards] for i in s] for k in range(shards)]
    return [s for s in out if s] or [[]]


def auto_shards(est: dict[str, float], cpus: int, max_shards: int, min_shard_s: float) -> int:
    """Enough shards that the predicted makespan is about the longest single test (never planning a
    shard shorter than min_shard_s, where start-up would cost more than the split saves)."""
    if not est:
        return 1
    total, longest = sum(est.values()), max(est.values())
    target = max(longest, min_shard_s)
    return max(1, min(max_shards, len(est), math.ceil(total / (max(1, cpus) * target))))


# ---------- scripts ----------

def script(rel: str, runner: list[str], args: list[str], mode: str, serial_markers: list[str] | None = None,
           numprocesses: str | None = None) -> str:
    """cmd.sh for a lane (or a run here). mode: collect | shard | whole.

    Files for the driver go to $FLEET_LANE_DIR (the runner sets it; older runners: the lane's
    directory under ~/.fleet/lanes). The plugin is written to a temp dir on PYTHONPATH. A shard's
    ids come from a file in the lane's payload (payload/files/test-ids; any runner unpacks the whole
    payload there), so no argv limit, and the lane's brief stays free for an agent's prompt."""
    q = shlex.quote
    body = PLUGIN.read_text().rstrip("\n")
    if "\nFLEET_TEST_PLUGIN\n" in f"\n{body}\n":
        raise ValueError("plugin source contains its heredoc delimiter")
    lines = [f"# fleet test ({mode})"]
    if rel:
        lines.append(f"cd {q(rel)} || exit 1")
    lines += [
        '_fo="${FLEET_LANE_DIR:-$HOME/.fleet/lanes/$FLEET_LANE}"',
        'mkdir -p "$_fo"',
        '_fp="$(mktemp -d "${TMPDIR:-/tmp}/fleet-test.XXXXXX")" || exit 1',
        "cat > \"$_fp/fleet_test_plugin.py\" <<'FLEET_TEST_PLUGIN'",
        body,
        "FLEET_TEST_PLUGIN",
        'PYTHONPATH="$_fp${PYTHONPATH:+:$PYTHONPATH}"; export PYTHONPATH',
    ]
    cmd = [*runner, "-p", "fleet_test_plugin"]
    if mode == "collect":
        lines.append(f'FLEET_TEST_COLLECT="$_fo/collect.json" FLEET_TEST_SERIAL={q(",".join(serial_markers or []))}; '
                     "export FLEET_TEST_COLLECT FLEET_TEST_SERIAL")
        tail = shlex.join([*cmd, "--collect-only", "-q", *args])
    else:
        if mode == "shard":
            lines.append(f'FLEET_TEST_IDS="$_fo/payload/files/{IDS_FILE}"; export FLEET_TEST_IDS')
        lines.append('FLEET_TEST_REPORT="$_fo/report.json"; export FLEET_TEST_REPORT')
        extra = ["--disable-warnings"] if mode == "shard" else []
        tail = shlex.join([*cmd, *args, *extra]) + ' --junitxml="$_fo/junit.xml"'
        if numprocesses:
            tail += f" -n {numprocesses}"
    lines += [tail, "_rc=$?", 'rm -rf "$_fp"', '(exit "$_rc")']
    return "\n".join(lines) + "\n"


# ---------- junit ----------

def merge_junit(paths: list[Path], out: Path, wall_s: float) -> dict:
    """One <testsuite> with every shard's test cases; counts summed."""
    cases, counts = [], {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for p in paths:
        try:
            root = ET.parse(p).getroot()
        except (OSError, ET.ParseError):
            continue
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        for s in suites:
            for k in counts:
                try:
                    counts[k] += int(s.get(k, 0))
                except ValueError:
                    pass
            cases += s.findall("testcase")
    suite = ET.Element("testsuite", name="fleet test", time=f"{wall_s:.3f}",
                       timestamp=datetime.now().isoformat(timespec="seconds"), hostname="fleet",
                       **{k: str(v) for k, v in counts.items()})
    suite.extend(cases)
    top = ET.Element("testsuites")
    top.append(suite)
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(top).write(out, encoding="utf-8", xml_declaration=True)
    return counts


# ---------- running here ----------

def run_here(repo: str, text: str, out_dir: Path, env: dict | None = None) -> subprocess.Popen:
    """Run a script() here the way a lane would: login shell, from the repo root, files to out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "cmd.sh").write_text(text)
    log = (out_dir / "log").open("wb")
    full = {**os.environ, "FLEET_LOCAL": "1", "FLEET_WORKTREE": repo, "FLEET_LANE_DIR": str(out_dir), **(env or {})}
    line = f"{wait.SHELL_PRELUDE}cd {shlex.quote(repo)} && . {shlex.quote(str(out_dir / 'cmd.sh'))}"
    try:
        return subprocess.Popen([wait.login_shell(), "-lc", line], env=full, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL)
    finally:
        log.close()


def _tail(path: Path | None, n: int) -> list[str]:
    try:
        return path.read_text(errors="replace").rstrip("\n").splitlines()[-n:] if path else []
    except OSError:
        return []


# ---------- one run ----------

@dataclass
class Shard:
    index: int
    ids: list[str]  # repo-relative node ids
    serial: bool = False
    cpus: int = 1
    predicted_s: float = 0.0
    lane: str | None = None
    host: str | None = None  # a worker, or "local"
    reason: str = ""
    state: str = "planned"  # planned, held, reserved, running, done, failed, lost, stopped, dispatch_error, local...
    rc: int | None = None
    report: dict = field(default_factory=dict)
    junit: Path | None = None
    log: Path | None = None
    error: str = ""
    host_was: str = ""
    proc: subprocess.Popen | None = None
    placed_ts: float = 0.0  # when its lane was reserved
    ended_ts: float | None = None  # when its lane ended on the worker
    load_record: Path | None = None  # its load record, when it was admitted here on its own; ended when it stops


class Run:
    def __init__(self, args: argparse.Namespace, note=None):
        self.args = args
        self.note = note or out.note
        self.info = out.info if note is None else note  # progress lines; -q drops them
        self.t0 = time.time()
        self.cfg = config.load()
        cwd = os.getcwd()
        self.repo, self.name = lanes.repo_info(cwd)
        self.rel = exec_.subdir(self.repo, cwd)
        self.identity = repo_identity(self.repo)
        self.cwd = os.path.realpath(cwd)
        tcfg = self.cfg.test or {}
        self.serial_markers = [str(m) for m in tcfg.get("serial_markers", DEFAULT_SERIAL)]
        self.max_shards = int(tcfg.get("max_shards", DEFAULT_MAX_SHARDS))
        self.min_shard_s = float(tcfg.get("min_shard_s", DEFAULT_MIN_SHARD_S))
        try:
            policy = agents.load(self.repo, "HEAD", agents.known_models(self.cfg))
        except agents.PolicyError as e:
            raise ValueError(str(e)) from None
        test_role = policy.roles.get("test") if policy else None
        runner, pyargs = split_runner(args.pytest_args)
        if args.runner:
            runner = shlex.split(args.runner)
        self.runner = runner or default_runner(self.cfg, self.repo, self.name, test_role.runner if test_role else None)
        self.needs = repo_test_needs(self.cfg, self.name, getattr(args, "docker", False), getattr(args, "secret", None),
                                     test_role.needs if test_role else None)
        self.pyargs, junit_arg = take_junit(pyargs)
        dest = args.junitxml or junit_arg
        self.junit_out = Path(os.path.abspath(os.path.expanduser(dest))) if dest else None
        self.id = f"{datetime.now():%m%d-%H%M%S}-{secrets.token_hex(2)}"
        self.dir = config.TEST_RUNS / (self.id + config.NOINDEX)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.deadline = self.t0 + wait.parse_duration(args.timeout) if args.timeout else None
        self.wait_max_text = getattr(args, "wait_max", None)
        if self.wait_max_text is None:
            self.wait_max_text = DEFAULT_WAIT_MAX
        try:
            self.wait_max = wait.parse_duration(self.wait_max_text)
        except ValueError as e:
            raise ValueError(f"--wait-max: {e}") from None
        self.waited_s = float(getattr(args, "carried_waited_s", 0))  # a retry carries what the first try waited
        self.state = "placing"
        self.load_record: Path | None = None  # the whole run's, when it was admitted here at once
        self.local = False  # set once the run is decided to run here: it then takes nothing from the fleet
        self.remote_only = bool(getattr(args, "remote_only", False))
        self.share_shards: int | None = None
        self.patience = waitroom.Patience()  # one for the run: held shards wait for the worker its others run on
        self.sha: str | None = None
        self.base_refs: dict[str, str] = {}  # worker -> ref its copy of the snapshot is under
        self.bad_hosts: dict[str, str] = {}
        self.shards: list[Shard] = []
        self.predicted = 0.0
        self.guessed = 0
        self.fallback: str | None = None
        self.collection = "none"
        self.collect_s: float | None = None
        self.cache_path: Path | None = None

    # ----- helpers -----

    def set_state(self, state: str, **fields) -> None:
        self.state = state
        fairshare.write(self.id, state, **fields)

    def go_local(self, why: str, code: int = wait.NOTHING_FITS, check: bool = True) -> None:
        """From here on the whole run is on this Mac, announced on the first line even under -q. With
        --remote-only the run stops instead, nothing run here: exit `code` (120, or 125 for a failed hand-off).
        Unless the caller asked for it (`check` False), it first waits for this Mac's load to allow it (exit 120)."""
        if self.local:
            return
        if self.remote_only:
            raise TestRunError(f"{why}; not running it here (--remote-only)", code,
                               "nothing_fits" if code == wait.NOTHING_FITS else "dispatch_error")
        if check:
            self.load_record = self._admit_here(loadguard.local_cpus())
        self.local, self.fallback = True, why
        self.note(f"running here: {why}")
        self.set_state("local")

    def _admit_here(self, cpus: int) -> Path:
        """Wait for this Mac's load to allow `cpus` more threads, within what --wait-max has left; else exit 120.
        Returns the load record, which the caller ends when what it admitted stops."""
        try:
            return loadguard.admit(cpus, self.wait_max - self.waited_s, self.note, getattr(self.args, "interval", 3.0),
                            self.cfg)
        except loadguard.MainMacBusy as e:
            raise TestRunError(str(e), wait.NOTHING_FITS, "main_mac_busy") from None

    def _until_room(self, attempt):
        """Call attempt(fresh) until it is not ("wait", why, reprobe_now); a waiting run holds nothing.
        Returns the attempt's last answer, or raises when --wait-max or --timeout passes first. --wait-max
        bounds the run's waiting in all: each wait gets only what earlier waits left (`waited_s`)."""
        def placed() -> None:
            if self.state == "waiting":  # a placing that succeeded has already left the counted states
                self.set_state("placing")

        try:
            res, waited = waitroom.until_room(
                attempt, self.wait_max - self.waited_s, self.args.interval, getattr(self.args, "fresh", False),
                self.note, on_wait=lambda: self.set_state("waiting"), on_placed=placed, left=self._left)
        except waitroom.NoRoom as e:
            self.waited_s += e.waited
            raise TestRunError(f"no lane came free within {self.wait_max_text} ({e.why})", wait.NOTHING_FITS,
                               "nothing_fits") from None
        except waitroom.Overtime as e:
            self.waited_s += e.waited
            raise TestRunError(f"--timeout {self.args.timeout} passed", wait.TIMEOUT, "timeout") from None
        self.waited_s += waited
        return res

    def _job(self, title: str, command: str, text: str, cpus: int, ids: Path | None = None,
             collect: bool = False) -> dict:
        job = {"title": title[:60], "command": command, "script": text, "repo": self.repo,
               "needs": {**self.needs, "cpus": cpus}, "test": {"run": self.id, **({"collect": True} if collect else {})}}
        if ids:
            job["files"] = {IDS_FILE: str(ids)}
        return job

    def _decide(self, job: dict, lid: str, fresh: bool | None = None):
        from . import cli  # cli imports this module lazily; placement lives there
        fresh = getattr(self.args, "fresh", False) if fresh is None else fresh
        return cli._decide(self.cfg, job, fresh, reserve=lid, fast=True)

    def _snapshot(self) -> None:
        if self.sha:
            return
        warning = exec_.big_untracked_warning(self.repo)
        if warning:
            self.note(warning)
        self.sha, changed = exec_.snapshot(self.repo, f"fleet test snapshot {self.id}")
        if changed:
            self.info(f"sending your working tree as {self.sha[:12]} (uncommitted and untracked files included; "
                      "nothing in your repo changes)")

    def _start(self, job: dict, host: str, reason: str, lid: str) -> dict:
        job["ref"] = self.sha  # the snapshot, never HEAD: every lane of the run tests the same tree
        lease = lanes.dispatch(self.cfg, job, host, reason, lid, base_ref=self.base_refs.get(host))
        self.base_refs.setdefault(host, f"refs/fleet/base/{lid}")
        return lease

    def _fetch(self, host: str, lid: str, names: list[str]) -> dict[str, bytes]:
        """Files the lane left in its directory on the worker, in one SSH call."""
        q = " ".join(shlex.quote(n) for n in names)
        text = (f'cd "$HOME/.fleet/lanes/"{shlex.quote(lid)} 2>/dev/null || exit 0\nset --\n'
                f'for f in {q}; do if [ -f "$f" ]; then set -- "$@" "$f"; fi; done\n'
                '[ $# -eq 0 ] || tar -cf - "$@"\n')
        try:
            res = remote.run_script(host, text, timeout=120)
        except (subprocess.TimeoutExpired, OSError):
            return {}
        if res.returncode != 0 or not res.stdout:
            return {}
        out = {}
        try:
            with tarfile.open(fileobj=io.BytesIO(res.stdout)) as tar:
                for m in tar.getmembers():
                    if m.isfile() and m.name in names:
                        out[m.name] = tar.extractfile(m).read()
        except tarfile.TarError:
            return {}
        return out

    def _clean(self, lid: str) -> None:
        if getattr(self.args, "keep", False):
            return
        try:
            exec_.clean(self.cfg, lid)
        except (lanes.LaneError, subprocess.SubprocessError, OSError) as e:
            self.note(f"couldn't clean up lane {lid} on the worker: {e}. Later: fleet collect {lid} --clean")

    def _left(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - time.time())

    # ----- 1. collect -----

    def collect(self) -> dict | None:
        """The collection from the cache when the snapshot still matches it, else a fresh one."""
        t0 = time.time()
        self._snapshot()
        tree = snapshot_tree(self.repo, self.sha)
        key = collection_key(tree, self.runner, self.pyargs, self.rel, self.serial_markers,
                             hashlib.sha256(PLUGIN.read_bytes()).hexdigest())
        path = cache_file(self.name, key)
        cacheable = args_cacheable(self.pyargs)
        if cacheable and not getattr(self.args, "recollect", False):
            entry = read_entry(path)
            if entry_valid(entry, tree):
                self.collection, self.collect_s, self.cache_path = "cached", round(time.time() - t0, 2), path
                return entry["data"]
        data = self._collect_fresh()
        self.collect_s = round(time.time() - t0, 2)
        if data is not None:
            self.collection = "collected"
            files = entry_files(tree, self.rel, data)
            if cacheable and files is not None:
                write_entry(path, {"data": data, "files": files})
        return data

    def _collect_fresh(self) -> dict | None:
        """{"items": [[typed id, pytest node id, serial]], "xdist", "args"}; None = the collection failed
        here as a fallback, so the whole suite runs here."""
        if self.args.collect_local or self.local:
            return self._collect_here()
        text = script(self.rel, self.runner, self.pyargs, "collect", self.serial_markers)
        lid = f"{lanes.new_id()}-c"
        job = self._job(f"fleet test: collect {self.name}", f"fleet test {self.id}: {shlex.join(self.runner)} "
                        f"--collect-only -q {shlex.join(self.pyargs)}".rstrip(), text, 1, collect=True)

        def attempt(fresh: bool):
            try:
                d = self._decide(job, lid, fresh)
            except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as e:
                return "here", f"couldn't check the workers ({e})", False
            if d.host is not None and d.host != "local":
                return "ok", d, False
            lanes.release(lid)
            if d.host == "local":
                return "here", d.reason, False
            how, why = self.patience.judge(d)
            return how, why, "stale_probe" in d.rejected_kinds.values()

        how, d, _ = self._until_room(attempt)
        if how == "here":
            self.go_local(d)
            return self._collect_here()
        out = self.dir / "collect"
        try:
            self._snapshot()
            self._start(job, d.host, d.reason, lid)
        except lanes.HandoffError as e:
            lanes.release(lid)
            if e.started is None:
                raise TestRunError(f"collection lane: {e}", wait.DISPATCH_ERROR, "dispatch_error") from e
            probe.mark_unreachable(d.host, str(e))
            self.patience.forget(d.host)
            self.go_local(f"hand-off to {d.host} failed ({str(e).strip().splitlines()[0][:160] if str(e).strip() else 'no answer'})",
                          wait.DISPATCH_ERROR)
            return self._collect_here()
        except (lanes.LaneError, ValueError, OSError, subprocess.SubprocessError) as e:
            lanes.release(lid)
            raise TestRunError(f"collection lane: {e}", wait.DISPATCH_ERROR, "dispatch_error") from e
        self.info(f"collecting on {d.host} (lane {lid})")
        r = wait.follow(self.cfg, lid, sink=None, note=self.note, timeout=self._left(),
                        interval=self.args.interval)
        if r["state"] in ("timeout", "lost", "stopped", "interrupted"):
            if r["state"] == "timeout":
                try:
                    lanes.stop(self.cfg, lid)
                except (lanes.LaneError, subprocess.SubprocessError):
                    pass
            raise TestRunError(f"collection lane {lid} {r['state']} on {d.host}", r["exit"],
                               None if r["state"] == "interrupted" else r["state"])
        files = self._fetch(d.host, lid, ["collect.json"])
        out.mkdir(parents=True, exist_ok=True)
        if "collect.json" in files:
            (out / "collect.json").write_bytes(files["collect.json"])
        log = Path(r["log"]) if r.get("log") else None
        if log:
            shutil.copyfile(log, out / "log")
        self._clean(lid)
        return self._collected(wait.job_rc(r["lane"]), out / "collect.json", out / "log", d.host)

    def _collect_here(self) -> dict | None:
        """Collect on this Mac. Asked for with --collect-local, a failure is the user's to see; as the way a run
        that is already here collects, a failure runs the whole suite here, where pytest shows it."""
        text = script(self.rel, self.runner, self.pyargs, "collect", self.serial_markers)
        out = self.dir / "collect"
        proc = run_here(self.repo, text, out, {"FLEET_CPUS": "1"})
        try:
            rc = proc.wait(timeout=self._left())
        except subprocess.TimeoutExpired:
            proc.kill()
            raise TestRunError("collection timed out", wait.TIMEOUT, "timeout") from None
        try:
            return self._collected(rc, out / "collect.json", out / "log", "here")
        except TestRunError as e:
            if self.args.collect_local or e.code == 5:
                raise
            self.note(f"collection failed here (pytest exit {e.code}); running the whole suite here instead")
            return None

    def _collected(self, rc: int, path: Path, log: Path, where: str) -> dict:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = None
        if rc == 5 or (data is not None and not data.get("items") and rc in (0, 5)):
            raise TestRunError("no tests collected", 5)
        if rc != 0 or data is None:
            tail = _tail(log, 25)
            msg = f"collection failed on {where} (pytest exit {rc}); last lines of {log}:\n" + "\n".join(tail)
            raise TestRunError(msg, rc or 1)
        return data

    # ----- 2. plan -----

    def plan(self, items: list[list], xdist: bool, options: list[str]) -> None:
        self.items = items
        self.options = options
        self.xdist = xdist and not xdist_disabled(options)
        cpus = self.args.cpus or (exec_.DEFAULT_EXEC_CPUS if self.xdist else 1)
        if isinstance(cpus, bool) or cpus < 1:
            raise ValueError(f"--cpus must be a whole number of at least 1, not {cpus!r}")
        self.cpus = cpus
        rids = [r for r, _, _ in items]
        self.est, self.guessed = estimate(rids, plan_durations(self.identity, self.name, rids))
        serial = [r for r, _, s in items if s]
        par = [r for r, _, s in items if not s]
        par_est = {i: self.est[i] for i in par}
        if self.args.shards in (None, "auto"):
            k = auto_shards(par_est, cpus if self.xdist else 1, self.max_shards, self.min_shard_s)
        else:
            try:
                k = int(self.args.shards)
            except ValueError:
                raise ValueError(f"--shards must be a number or auto, not {self.args.shards!r}") from None
            if k < 1:
                raise ValueError("--shards must be at least 1")
            k = min(k, max(1, len(par)))
        self.wanted = k
        self.serial_ids = serial
        self.par_ids = par
        n = k + (1 if serial else 0)
        fairshare.write(self.id, self.state, shards=k, threads=k * cpus + (1 if serial else 0), lanes=n)

    def _pack(self, k: int) -> None:
        c = self.cpus if self.xdist else 1
        self.shards = []
        if self.par_ids:
            for ids in pack(self.par_ids, self.est, k, c, self.args.by):
                self.shards.append(Shard(len(self.shards), ids, cpus=self.cpus,
                                         predicted_s=shard_time(ids, self.est, c)))
        if self.serial_ids:
            self.shards.append(Shard(len(self.shards), self.serial_ids, serial=True, cpus=1,
                                     predicted_s=sum(self.est[i] for i in self.serial_ids)))
        self.predicted = max((s.predicted_s for s in self.shards), default=0.0)

    def _shard_job(self, s: Shard, total: int) -> dict:
        ids_file = self.dir / f"shard-{s.index + 1}.ids"
        ids_file.write_text("".join(from_repo(self.rel, i) + "\n" for i in s.ids))
        n = None
        if self.xdist:
            if s.serial:
                n = "0"
            elif s.cpus > 1 and not has_numprocesses(self.options):
                n = '"$FLEET_CPUS"'
        text = script(self.rel, self.runner, self.options, "shard", numprocesses=n)
        kind = "serial shard" if s.serial else f"shard {s.index + 1}/{total}"
        return self._job(f"fleet test: {self.name} {kind}", f"fleet test {self.id} {kind}: {len(s.ids)} tests",
                         text, s.cpus, ids_file)

    # ----- 3. place and start -----

    def place(self) -> int:
        """Reserve a worker for as many shards as the run's share allows, waiting when the workers are full. The
        suite is split as it would be with the whole fleet; the shards beyond the share are held back (`held`)
        and start in follow() as the run's own lanes free up, never merged into the placed ones. Returns shards
        placed; 0 means the run goes here (`self.local`)."""
        self._pack(self.wanted)
        order = sorted(self.shards, key=lambda s: (-s.predicted_s, s.serial, s.index))  # longest first
        how, got, _ = self._until_room(lambda fresh: self._try_place(order, fresh, first=True))
        if how == "here":
            self.go_local(got)
            return 0
        held = [s for s in self.shards if s.state == "planned"]
        for s in held:
            s.state = "held"
        if held:
            self.info(f"{got} of {len(self.shards)} shards fit in this run's share now; the other {len(held)} "
                      "start as its lanes free up")
        return got

    def _pending(self, views: list[dict], ts: float) -> dict[str, int]:
        """Lanes placement counts beyond the probe that made `views`: those it missed, less this run's own lanes
        that it saw running and that have ended since, so a lane this run frees is free to it at once."""
        pending = lanes.pending_by_host(ts, views)
        by_name = {v.get("name"): v for v in views}
        for s in self.shards:
            if s.ended_ts is None or not s.host or s.host == "local":
                continue
            view = by_name.get(s.host)
            seen = not lanes.uncounted({"id": s.lane, "created_ts": s.placed_ts}, view, ts)
            if seen and lanes.answered_at(view, ts) < s.ended_ts:
                pending[s.host] = pending.get(s.host, 0) - 1
        return pending

    def _holding(self) -> int:
        return len([s for s in self.shards if s.lane and s.state in ("reserved", "running") and s.host != "local"])

    def _try_place(self, pieces: list[Shard], fresh: bool, first: bool = False):
        """One attempt, as _until_room wants it: ("ok", shards reserved, False), else ("wait" | "here", why,
        reprobe_now) with nothing held. The first placing reserves the smaller of the pieces and the run's share
        or nothing, and leaves the counted states in the same lock hold, so what it holds is all it takes. A
        later one (held pieces) reserves what fits, up to the share less what the run holds, at most its first
        share: a held piece only ever takes a lane the run has given back or that no counted run is owed."""
        from . import cli
        from .place import place as place_job
        total = len([s for s in self.shards if not s.serial])
        jobs = {s.index: self._shard_job(s, total) for s in pieces}
        widest = max(pieces, key=lambda s: s.cpus)
        try:
            views, ts = cli._views(self.cfg, fresh, cli._job_needs(jobs[widest.index]).secrets, True)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as e:
            return "here", f"couldn't check the workers ({e})", False
        placed: list[Shard] = []
        d = None
        with lanes.lock():
            share = fairshare.share_now(self.id, views, cli._job_needs(jobs[widest.index]), ts, self._pending(views, ts))
            if first:
                self.share_shards = share
                target = min(len(pieces), share)
            else:
                target = min(len(pieces), min(share, self.share_shards or share) - self._holding())
            for s in pieces[:max(0, target)]:
                lid = f"{lanes.new_id()}-{'serial' if s.serial else s.index + 1}"
                needs = cli._job_needs(jobs[s.index])
                d = place_job(needs, views, self._pending(views, ts), self.cfg.local_below_min, lanes.cpus_by_host(),
                              lanes.updating_hosts())
                cli._log_placement(needs, jobs[s.index], d)
                if d.host in (None, "local"):
                    break
                lanes.reserve(jobs[s.index], d.host, d.reason, lid)
                s.lane, s.host, s.reason, s.state, s.placed_ts = lid, d.host, d.reason, "reserved", time.time()
                placed.append(s)
                self.patience.saw(d.host)
            if first and len(placed) < target:
                for s in placed:
                    lanes._path(s.lane).unlink(missing_ok=True)  # the lock is ours; release() would take it again
                    s.lane, s.host, s.reason, s.state = None, None, "", "planned"
                placed = []
            elif placed:
                fairshare.write(self.id, "placed", locked=True)
                self.state = "placed"
        if placed:
            return "ok", len(placed), False
        if d is None:
            return "wait", "this run holds its share", False
        how, why = self.patience.judge(d) if d.host is None else ("here", d.reason)
        return how, why, "stale_probe" in d.rejected_kinds.values()

    def _start_held(self, fresh: bool = False, block: bool = False) -> None:
        """Start held shards in lanes the run's share has room for: once a try (`block`: waiting as placing
        does, when nothing of the run is running), on the workers, or here when no worker can take them."""
        held = [s for s in self.shards if s.state == "held"]
        if not held:
            return
        res = (self._until_room(lambda f: self._try_place(held, f)) if block else self._try_place(held, fresh))
        if res[0] == "ok":
            self.start([s for s in held if s.state == "reserved"])
        elif res[0] == "here" and self.remote_only:
            for s in held:
                s.state, s.error = "dispatch_error", f"{res[1]}; not run here (--remote-only)"
        elif res[0] == "here":
            if self.state == "waiting":
                self.set_state("placed")  # it takes nothing more from the fleet
            self.note(f"{len(held)} held shard(s) run here: {res[1]}")
            total = len([s for s in self.shards if not s.serial])
            for s in held:
                s.host, s.reason = "local", res[1]
                self._start_here(s, total, os.cpu_count() or 1)

    def run_local(self) -> None:
        """Split the suite across local processes, no more than this Mac's (or the lane's) threads divided by --cpus."""
        budget = int(os.environ.get("FLEET_CPUS") or 0) or os.cpu_count() or 1
        k = max(1, min(self.wanted, budget // self.cpus))
        if self.serial_ids and k > 1:
            k -= 1  # the serial shard is one more process
        self._pack(k)
        total = len([s for s in self.shards if not s.serial])
        for s in self.shards:
            s.host, s.reason = "local", self.fallback or ""
            self._start_here(s, total, budget)

    def start(self, shards: list[Shard] | None = None) -> None:
        """Hand off the reserved shards (`shards`, else every one) to their workers; those whose hand-off fails
        run here."""
        self._snapshot()
        shards = self.shards if shards is None else shards
        by_host: dict[str, list[Shard]] = {}
        for s in shards:
            if s.host and s.host != "local":
                by_host.setdefault(s.host, []).append(s)
        total = len([s for s in self.shards if not s.serial])

        def go(s: Shard) -> None:
            if s.host in self.bad_hosts:
                lanes.release(s.lane)
                s.host_was = s.host
                s.host, s.reason = "local", f"hand-off to {s.host_was} failed ({self.bad_hosts[s.host_was]})"
                return
            try:
                self._start(self._shard_job(s, total), s.host, s.reason, s.lane)
                s.state = "running"
            except lanes.HandoffError as e:
                lanes.release(s.lane)
                if e.started is None:
                    s.state, s.error = "dispatch_error", str(e)
                    return
                first = str(e).strip().splitlines()[0][:160] if str(e).strip() else "no answer"
                self.bad_hosts[s.host] = first
                probe.mark_unreachable(s.host, str(e))
                self.patience.forget(s.host)
                s.host_was = s.host
                s.host, s.reason = "local", f"hand-off to {s.host_was} failed ({first})"
            except (lanes.LaneError, ValueError, OSError, subprocess.SubprocessError) as e:
                lanes.release(s.lane)
                s.state, s.error = "dispatch_error", str(e)

        # First lane per worker carries the hand-off (in parallel across workers); the rest just start.
        firsts = [v[0] for h, v in by_host.items() if h not in self.base_refs]
        with lanes.hold_interrupts():  # each start finishes, and dispatch ends the job of one that was interrupted
            remote.parallel(go, firsts)
            remote.parallel(go, [s for v in by_host.values() for s in v if s not in firsts])
        lanes.ensure_watcher()
        local = [s for s in shards if s.host == "local" and s.state == "reserved"]
        if self.remote_only:
            for s in local:
                s.state, s.error = "dispatch_error", f"{s.reason}; not run here (--remote-only)"
            local = []
        for s in local:
            self.note(f"shard {s.index + 1} runs here: {s.reason}")
            self._start_here(s, total, os.cpu_count() or 1)
        hosts = sorted({s.host for s in shards if s.state == "running" and s.host != "local"})
        if hosts:
            n = len([s for s in shards if s.state == "running" and s.host != "local"])
            self.info(f"{n} shard(s) on {', '.join(hosts)}; predicted {self.predicted:.1f}s; run {self.id}")

    def _start_here(self, s: Shard, total: int, budget: int) -> None:
        job = self._shard_job(s, total)
        out = self.dir / f"shard-{s.index + 1}"
        cpus = max(1, min(s.cpus, budget))
        if not self.local:  # a run already here was admitted whole; a shard falling back here asks for itself
            s.load_record = self._admit_here(cpus)
        (out / "payload" / "files").mkdir(parents=True, exist_ok=True)  # where the script looks, as in a lane
        shutil.copyfile(job["files"][IDS_FILE], out / "payload" / "files" / IDS_FILE)
        s.proc = run_here(self.repo, job["script"], out, {"FLEET_CPUS": str(cpus)})
        s.state, s.host, s.lane = "running", "local", None

    # ----- follow -----

    def _check_stale(self) -> None:
        """A shard that could not find an id it was given means the cached collection was wrong."""
        if self.collection != "cached":
            return
        for s in self.shards:
            if s.state in ("done", "failed") and s.rc == 4 and any("not found" in t for t in _tail(s.log, 40)):
                if self.cache_path:
                    self.cache_path.unlink(missing_ok=True)
                raise StaleCollection(f"shard {s.index + 1} could not find a test the cached collection listed")

    def follow(self) -> None:
        delay = min(wait.FIRST_POLL, self.args.interval)
        tried = time.time()
        while True:
            active = [s for s in self.shards if s.state == "running"]
            if not active:
                if not any(s.state == "held" for s in self.shards):
                    return
                self._start_held(block=True)  # nothing of the run is running: wait for room as placing does
                continue
            by_host: dict[str, list[Shard]] = {}
            for s in active:
                if s.host == "local":
                    if s.proc.poll() is not None:
                        self._finish_here(s)
                else:
                    by_host.setdefault(s.host, []).append(s)

            def ask(host: str):
                try:
                    return host, remote.run(host, [config.LANE_BIN, "status"], timeout=lanes.STATUS_TIMEOUT_S)
                except (subprocess.TimeoutExpired, OSError):
                    return host, None

            for host, res in remote.parallel(ask, by_host):
                text = res.stdout.decode(errors="replace") if res is not None and res.returncode == 0 else None
                leases = []
                for s in by_host[host]:
                    try:
                        leases.append(lanes.get(s.lane))
                    except lanes.LaneError:
                        s.state, s.error = "lost", "lease vanished"
                lanes.apply_status(self.cfg, host, leases, text)
            ended = []
            for s in [s for s in active if s.host != "local" and s.state == "running"]:
                lease = lanes.get(s.lane)
                state = lease["state"] if lease["state"] != "collected" else lease.get("outcome", "done")
                if state not in lanes.ACTIVE:
                    ended.append((s, lease, state))
            remote.parallel(lambda t: self._finish_remote(*t), ended)
            self._check_stale()
            if any(s.state == "held" for s in self.shards) and (ended or time.time() - tried >= REPROBE_S):
                tried = time.time()
                self._start_held()  # a lane of the run's own came free, or another may have
            if self.deadline and time.time() >= self.deadline and any(s.state == "running" for s in self.shards):
                raise TestRunError(f"--timeout {self.args.timeout} passed", wait.TIMEOUT, "timeout")
            time.sleep(delay)
            delay = min(self.args.interval, delay * 1.6)

    def _finish_remote(self, s: Shard, lease: dict, state: str) -> None:
        s.rc = lease.get("rc")
        try:
            s.rc = int(s.rc)
        except (TypeError, ValueError):
            s.rc = None
        out = self.dir / f"shard-{s.index + 1}"
        out.mkdir(parents=True, exist_ok=True)
        if state in ("done", "failed"):
            files = self._fetch(s.host, s.lane, ["junit.xml", "report.json"])
            for name, data in files.items():
                (out / name).write_bytes(data)
        log = None
        try:
            log = lanes.ensure_log(lease)
            if log is None:
                self.note(f"kept lane {s.lane} on {s.host}: could not fetch its output. "
                          f"Later: fleet collect {s.lane} --clean")
        except lanes.LogGone as e:
            self.note(f"{e}; its output is gone")
        if log:
            shutil.copyfile(log, out / "log")
        self._read_outputs(s, out)
        s.state = state
        try:
            s.ended_ts = float(lease.get("ended_at") or time.time())
        except (TypeError, ValueError):
            s.ended_ts = time.time()
        if state in ("done", "failed") and log:
            self._clean(s.lane)

    def _finish_here(self, s: Shard) -> None:
        local.end_local_run(s.load_record)
        s.rc = s.proc.returncode
        self._read_outputs(s, self.dir / f"shard-{s.index + 1}")
        s.state = "done" if s.rc == 0 else "failed"

    def _read_outputs(self, s: Shard, out: Path) -> None:
        if (out / "junit.xml").exists():
            s.junit = out / "junit.xml"
        if (out / "log").exists():
            s.log = out / "log"
        try:
            s.report = json.loads((out / "report.json").read_text())
        except (OSError, ValueError):
            s.report = {}

    def stop_all(self) -> None:
        def stop(s: Shard) -> None:
            if s.host == "local":
                if s.proc and s.proc.poll() is None:
                    s.proc.terminate()
                    try:
                        s.proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        s.proc.kill()
                s.state = "stopped"
                return
            try:
                lanes.stop(self.cfg, s.lane)
                self._clean(s.lane)
            except (lanes.LaneError, subprocess.SubprocessError, OSError) as e:
                self.note(f"could not stop lane {s.lane}: {e}. Run `fleet stop {s.lane}`.")
            s.state = "stopped"

        remote.parallel(stop, [s for s in self.shards if s.state == "running"])
        self.end_load_records()

    def end_load_records(self) -> None:
        """Nothing of this run runs here any more: none of its load records counts in a later check."""
        for record in [self.load_record, *(s.load_record for s in self.shards)]:
            local.end_local_run(record)

    # ----- 4. the whole suite here -----

    def whole_here(self) -> None:
        text = script(self.rel, self.runner, self.pyargs, "whole")
        out = self.dir / "local"
        s = Shard(0, [], host="local", reason=self.fallback or "")
        s.proc = run_here(self.repo, text, out, {"FLEET_CPUS": str(os.cpu_count() or 1)})
        s.state = "running"
        self.shards = [s]
        try:
            s.proc.wait(timeout=self._left())
        except subprocess.TimeoutExpired:
            self.stop_all()
            raise TestRunError(f"--timeout {self.args.timeout} passed", wait.TIMEOUT, "timeout") from None
        s.rc = s.proc.returncode
        self._read_outputs(s, out)
        s.state = "done" if s.rc == 0 else "failed"
        s.ids = [to_repo(self.rel, t) for t in (s.report.get("tests") or {})]
        self.options = self.pyargs

    # ----- 5. results -----

    def results(self) -> dict:
        tests: dict[str, dict] = {}
        for s in self.shards:
            for typed, r in (s.report.get("tests") or {}).items():
                tests[to_repo(self.rel, typed)] = {**r, "shard": s.index + 1}
        counts: dict[str, int] = {}
        for r in tests.values():
            counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
        assigned = [i for s in self.shards for i in s.ids]
        not_run = [i for i in assigned if i not in tests]
        if not_run:
            counts["not run"] = len(not_run)
        failures = [{"id": i, "outcome": r["outcome"], "message": r.get("message", ""), "where": r.get("where", ""),
                     "shard": r["shard"]} for i, r in tests.items() if r["outcome"] in _BAD]
        wall = time.time() - self.t0
        junit = self.junit_out or (self.dir / "junit.xml")
        merge_junit([s.junit for s in self.shards if s.junit], junit, wall)
        save_durations(self.identity, {i: r["duration"] for i, r in tests.items() if r.get("outcome") != "skipped"})
        actual = [s.report.get("session_s") for s in self.shards if s.report.get("session_s") is not None]
        shards = [{"shard": s.index + 1, "host": s.host, "lane": s.lane, "tests": len(s.ids), "serial": s.serial,
                   "cpus": s.cpus, "predicted_s": round(s.predicted_s, 2), "actual_s": s.report.get("session_s"),
                   "state": s.state, "rc": s.rc, "log": str(s.log) if s.log else None,
                   **({"error": s.error} if s.error else {})} for s in self.shards]
        out = {
            "run": self.id, "repo": self.name, "collection": self.collection, "collect_s": self.collect_s,
            "counts": counts, "wall_s": round(wall, 2),
            "predicted_makespan_s": round(self.predicted, 2) if self.predicted else None,
            "actual_makespan_s": round(max(actual), 2) if actual else None,
            "guessed_durations": self.guessed, "known_durations": len(self.items) - self.guessed, "shards": shards, "failures": failures,
            "not_run": not_run[:200], "junit": str(junit), "dir": str(self.dir),
        }
        here = [s for s in self.shards if s.host == "local"]
        remote_ = [s for s in self.shards if s.host and s.host != "local"]
        out["where"] = "workers and here" if here and remote_ else "here" if here else "workers"
        out["waited_s"] = round(self.waited_s, 1)
        out["share_shards"] = self.share_shards
        fallback = self.fallback or (here[0].reason if here else None)
        if fallback and (here or self.local):
            out["fallback"] = fallback
        (self.dir / "summary.json").write_text(json.dumps(out, indent=2) + "\n")
        _save_last(self.name, {
            "run": self.id, "rel": self.rel, "runner": self.runner, "options": self.options,
            "xdist": getattr(self, "xdist", False),
            "failed": [f["id"] for f in failures] + not_run,
            "serial": [i for s in self.shards if s.serial for i in s.ids],
        })
        return out


def _last_path(repo: str) -> Path:
    return config.TEST_RUNS / f"last-{repo}.json"


def _save_last(repo: str, data: dict) -> None:
    config.TEST_RUNS.mkdir(parents=True, exist_ok=True)
    p = _last_path(repo)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.replace(p)


def load_last(repo: str) -> dict | None:
    try:
        return json.loads(_last_path(repo).read_text())
    except (OSError, ValueError):
        return None


# ---------- exit code and summary ----------

FLEET_ORDER = ("dispatch_error", "lost", "stopped")


def exit_code(res: dict) -> tuple[int, str | None, str]:
    """(code, fleet failure state or None, why)."""
    for state in FLEET_ORDER:
        bad = [s for s in res["shards"] if s["state"] == state]
        if bad:
            s = bad[0]
            why = s.get("error") or f"lane {s['lane']} {state} on {s['host']}"
            return wait.EXIT[state], state, why
    c = res["counts"]
    if c.get("failed") or c.get("error"):
        return TESTS_FAILED, None, ""
    odd = [s for s in res["shards"] if s["rc"] not in (None, 0, 1)]
    if odd:
        return odd[0]["rc"], None, ""
    if c.get("not run") or any(s["rc"] == 1 for s in res["shards"]):
        return TESTS_FAILED, None, ""
    return 0, None, ""


def render(res: dict, lines: int = SUMMARY_LINES) -> str:
    c = dict(res["counts"])
    order = ["failed", "error", "passed", "skipped", "xfailed", "xpassed", "not run"]
    parts = [f"{c.pop(k)} {k}" for k in order if c.get(k)] + [f"{v} {k}" for k, v in c.items()]
    hosts = sorted({s["host"] for s in res["shards"] if s["host"]})
    n = len(res["shards"])
    head = (f"fleet test: {', '.join(parts) or 'no tests ran'} in {res['wall_s']:.1f}s · "
            f"{n} shard{'s' if n != 1 else ''} on {', '.join(hosts) or 'nowhere'}")
    p, a = res.get("predicted_makespan_s"), res.get("actual_makespan_s")
    span = ([f"predicted {p:.1f}s"] if p is not None else []) + ([f"actual {a:.1f}s"] if a is not None else [])
    if span:
        head += " · makespan " + ", ".join(span)
    if res.get("known_durations") is not None:
        head += f" · durations: {res['known_durations']} known, {res['guessed_durations']} guessed"
    how = res.get("collection")
    if how:
        head += " · " + {"cached": "collection cached", "collected": f"collected in {res.get('collect_s') or 0:.1f}s",
                         "none": "no collection"}[how]
    why = res.get("fallback") or "no reason recorded"
    where = {"workers": "on the workers", "here": f"here: {why}", "workers and here": f"on the workers and here: {why}"}
    if res.get("where") in where:
        head += " · " + where[res["where"]]
    out = [head]
    budget = max(0, lines)
    shown = 0
    for f in res["failures"]:
        msg = [m for m in (f.get("message") or "").splitlines() if m.strip()]
        block = [f"{f['outcome'].upper()} {f['id']}" + (f" ({f['where']})" if f.get("where") else "")]
        block += [f"  {m[:200]}" for m in msg[:3]]
        if len(block) > budget:
            break
        out += block
        budget -= len(block)
        shown += 1
    if shown < len(res["failures"]):
        out.append(f"... {len(res['failures']) - shown} more in {res['dir']}/summary.json")
    for s in res["shards"]:
        if s["rc"] not in (None, 0, 1) and s["state"] in ("done", "failed"):
            tail = _tail(Path(s["log"]) if s.get("log") else None, 8)
            out.append(f"shard {s['shard']} on {s['host']}: pytest exited {s['rc']}"
                       + (f"; last lines of {s['log']}:" if tail else ""))
            out += [f"  {t[:200]}" for t in tail]
    if res.get("not_run"):
        out.append(f"{len(res['not_run'])} test(s) did not run, e.g. {res['not_run'][0]}")
    if Path(res["junit"]).parent == Path(res["dir"]):  # the default: say the folder once
        out.append(f"junit: {res['junit']} (summary.json and shard logs in the same folder)")
    else:
        out.append(f"junit: {res['junit']} · logs: {res['dir']}")
    if res["failures"]:
        out.append("rerun only the failures: fleet test --rerun-failed")
    return "\n".join(out)


# ---------- entry point ----------

def main(args: argparse.Namespace) -> int:
    """Run the suite; the run's record under test-runs/active/ is there from the start to the end of this call."""
    try:
        run = Run(args)
    except (ValueError, lanes.LaneError, OSError) as e:
        return _finish(args, None, wait.DISPATCH_ERROR, "dispatch_error", str(e))
    old_term = None
    try:
        old_term = signal.signal(signal.SIGTERM, signal.default_int_handler)  # a cancelled wait leaves nothing behind
    except ValueError:
        pass  # not the main thread (in-process callers)
    fairshare.write(run.id, "placing")
    try:
        return _run(run, args)
    finally:
        run.end_load_records()
        fairshare.remove(run.id)
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)


def _finish(args: argparse.Namespace, res: dict | None, code: int, state: str | None, why: str) -> int:
    if state in wait.FLEET_FAILURES:
        first = str(why).strip().splitlines()[0] if str(why).strip() else state
        print(f"fleet: FLEET-ERROR {code} {state}: {first}", file=sys.stderr, flush=True)
    if args.json:
        out.emit_json({**(res or {}), "exit": code, **({"fleet_error": state} if state in wait.FLEET_FAILURES
                                                        else {}), **({"error": why} if why else {})})
    elif res is not None:
        print(render(res, args.summary_lines))
    return code


def _run(run: Run, args: argparse.Namespace) -> int:
    def finish(res: dict | None, code: int, state: str | None, why: str) -> int:
        return _finish(args, res, code, state, why)

    note = run.note
    try:
        if getattr(args, "here", False):
            if run.remote_only:
                raise TestRunError("--here and --remote-only contradict each other; pass one", 2)
            run.go_local("asked to with --here", check=False)
        elif os.environ.get("FLEET_LANE"):
            run.go_local("this is a lane; lanes don't start lanes", check=False)
        if args.rerun_failed:
            last = load_last(run.name)
            if not last or not last.get("failed"):
                print(f"fleet test: the last run of {run.name} had no failures to rerun"
                      if last else f"fleet test: no earlier run of {run.name} to rerun")
                return 0
            if args.runner is None and split_runner(args.pytest_args)[0] is None and last.get("runner"):
                run.runner = last["runner"]
            serial = set(last.get("serial") or [])
            data = {"items": [[from_repo(run.rel, i), i, i in serial] for i in last["failed"]],
                    "xdist": last.get("xdist", False), "args": []}
            options = list(last.get("options") or []) + run.pyargs
            run.info(f"rerunning {len(last['failed'])} test(s) that failed in run {last.get('run')}")
        else:
            data = run.collect()
            options = None
        if data is None:
            run.whole_here()
        else:
            if options is None:
                options = strip_positionals(run.pyargs, data.get("args") or [])
            items = [[to_repo(run.rel, typed), nodeid, bool(serial)] for typed, nodeid, serial in data["items"]]
            run.plan(items, bool(data.get("xdist")), options)
            if not run.local:
                run.place()
            if run.local:
                run.run_local()
            else:
                run.start()
            run.follow()
    except StaleCollection as e:
        run.stop_all()
        note(f"{e}; the cached collection is dropped. Collecting afresh and running once more")
        args.recollect = True
        args.carried_waited_s = run.waited_s
        fairshare.remove(run.id)  # the retry is a new run: it must not count beside this one
        return main(args)
    except TestRunError as e:
        if e.state in ("timeout", "main_mac_busy"):  # the run ends failed: the shards on workers stop with it
            run.stop_all()
        res = run.results() if any(s.state != "planned" for s in run.shards) else None  # planned only: nothing ran
        if e.state is None and e.code != 130:
            print(f"fleet test: {e}", file=sys.stderr)
        return finish(res, e.code, e.state, str(e))
    except (ValueError, lanes.LaneError, OSError, subprocess.SubprocessError) as e:
        for s in run.shards:
            if s.lane and s.state == "reserved":
                lanes.release(s.lane)
        run.stop_all()
        return finish(run.results() if any(s.state != "planned" for s in run.shards) else None,
                      wait.DISPATCH_ERROR, "dispatch_error", str(e))
    except KeyboardInterrupt:
        note("interrupted; stopping the shards")
        with lanes.hold_interrupts(drop=True):
            run.stop_all()
        for s in run.shards:
            if s.lane and s.state == "reserved":
                lanes.release(s.lane)
        res = run.results() if run.shards else None
        return finish(res, wait.INTERRUPTED, None, "")
    res = run.results()
    code, state, why = exit_code(res)
    return finish(res, code, state, why)
