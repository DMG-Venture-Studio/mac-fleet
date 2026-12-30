"""Lanes: hand a job to a worker, track it with a lease, bring the result back as a git branch.

Brief out: the job's committed repo state is pushed to the worker, the command and
optional brief go over as a small payload, and the worker runs it in tmux.
Artifact back: the worker commits into lane/<id>; `fleet collect` fetches that branch.
Waiting is a lease file on disk, never a held connection. If a worker vanishes past
the lease, the lane is marked lost and the caller decides what to do next.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from . import agents, config, events, logs, remote, slots
from .place import AGENT_FLAG_KEYS, BYPASS_RE, Agent
from .specs import parse_kv

# "reserved": placement picked a host and the hand-off is under way; nothing runs on the worker yet.
# It counts against the host like a running lane, so parallel `fleet exec`s spread out.
ACTIVE = {"reserved", "dispatched", "starting", "running"}
TERMINAL = {"done", "failed", "stopped", "lost"}
# How long `lane start` may take: a first checkout of a big repo. A worker that goes silent ends the call sooner (SSH's
# ServerAlive settings, fleet_lib/mesh.py).
START_MAX_S = 300
RESERVE_MAX_S = 1800  # a reservation older than this is a leftover, whatever its process


class LaneError(Exception):
    pass


class HandoffError(LaneError):
    """Dispatch failed. `started` says whether the command may be running on the worker:
    False (it certainly isn't: safe to run it elsewhere) or None (unknown: never run it twice)."""

    def __init__(self, msg: str, started: bool | None = False, token: str | None = None):
        super().__init__(msg)
        self.started = started
        self.token = token  # the start's, when one was sent: it may still arrive, and only a stop naming it refuses it


class ClaudeLimitError(HandoffError):
    """The worker answers, but its share of the Claude account is used up: other work can still go there."""


# ---------- job spec ----------

def agent_command(agent: Agent) -> str:
    """The headless command for an [agent] table: the brief as the prompt, permissions as flags.

    The brief is expanded on the worker ("$(cat "$FLEET_BRIEF")"); every flag value is shell-quoted.
    """
    flags = ["--permission-mode", agent.permission_mode]
    if agent.allowed_tools:
        flags += ["--allowedTools", *agent.allowed_tools]
    if agent.disallowed_tools:
        flags += ["--disallowedTools", *agent.disallowed_tools]
    if agent.max_turns is not None:
        flags += ["--max-turns", str(agent.max_turns)]
    if agent.max_budget_usd is not None:
        flags += ["--max-budget-usd", f"{agent.max_budget_usd:g}"]
    if agent.model:
        flags += ["--model", agent.model]
    return f'{shlex.quote(agent.cli)} -p "$(cat "$FLEET_BRIEF")" {shlex.join(flags)}'


# What an old lane runner runs for a lane with scoped secrets (cmd.sh): it doesn't know `scoped`, so it
# would hand the lane every secret. The current runner runs cmd-scoped.sh instead.
SCOPED_STUB = ("echo \"lane: this agent lane may see only the secrets its job names, and this worker's lane runner "
               "predates that; run \\`fleet up\\` from the driver\" >&2\nexit 78")
# A plain command that starts a headless Claude session: in a repo with a policy, that goes through [agent].
HEADLESS_RE = re.compile(r"(^|[\s;&|(`])claude\s+(\S+\s+)*?(-p|--print)\b")

# Any `claude` started as a command, wider than HEADLESS_RE: for a worker's usage limit a miss costs more than a false hit.
CLAUDE_RE = re.compile(r"""(^|[\s;&|(`/'"])claude(\s|$)""")


def uses_claude(job: dict) -> bool:
    """Does this job start Claude? Seen in its [agent] table, tools and command, not inside a script it calls."""
    if (job.get("agent") or {}).get("cli") == "claude" or "claude" in ((job.get("needs") or {}).get("tools") or []):
        return True
    return bool(CLAUDE_RE.search(job.get("command") or ""))


def check_claude_limit(cfg: config.Config, job: dict, host: str) -> None:
    """Just before a Claude job starts, ask a worker with a claude_max_pct for its usage now: a job sent with
    --host skipped placement, and a probe may be minutes old."""
    cap = cfg.machines.get(host, {}).get("claude_max_pct")
    if cap is None or not uses_claude(job):
        return
    from . import place, probe
    try:
        res = remote.run(host, [config.LANE_BIN, "claude-check", "--wait"], timeout=90)
    except (subprocess.TimeoutExpired, OSError):
        raise HandoffError(f"{host}: no answer", started=False) from None
    usage = probe.parse_claude(parse_kv(res.stdout.decode(errors="replace")))
    no = place.claude_reason({"claude_max_pct": cap, "claude_usage": usage})
    if no:
        raise ClaudeLimitError(f"{host}: {no[0]}", started=False)


def _policy(repo: str | None, ref: str, cfg: config.Config, where: str):
    """The repo's committed agent policy at `ref` (None when it has none or there is no repo)."""
    if not repo:
        return None
    try:
        return agents.load(repo, ref, agents.known_models(cfg))
    except agents.PolicyError as e:
        raise LaneError(f"{where}: {e}") from None


def _job_repo(job: dict) -> str | None:
    """The repo a job's policy comes from: the one it will run in, its `repo` or else the cwd (as dispatch)."""
    for cand in (job.get("repo"), os.getcwd()):
        if not cand:
            continue
        res = subprocess.run(["git", "-C", cand, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        if res.returncode == 0:
            return res.stdout.strip()
    return None


def check_bypass(job: dict, where: str = "job", cfg: config.Config | None = None, policy=None) -> None:
    """Refuse a command that skips Claude Code's permission checks unless the job ([agent] allow_bypass = true)
    or the driver ([agent] allow_bypass = true in fleet.toml) says so, and the repo's policy doesn't forbid it."""
    cmd = job.get("command") or ""
    if not BYPASS_RE.search(cmd):
        return
    cfg = cfg or config.load()
    ok, why = agents.command_bypass_ok(cmd, policy, (job.get("agent") or {}).get("allow_bypass") is True,
                                       cfg.agent_allow_bypass)
    if not ok:
        raise LaneError(f"{where}: the command skips every permission check (bypassPermissions / "
                        f"--dangerously-skip-permissions); {why}")


def _agent_of(eff: dict) -> Agent:
    return Agent.from_dict({k: v for k, v in eff.items() if k in Agent.__dataclass_fields__ and v is not None})


def resolve_agent(job: dict, where: str = "job", cfg: config.Config | None = None, policy=None) -> dict:
    """Validate [agent] against the repo's agent policy, build `command` from it when there is none, and
    make needs.tools include its CLI."""
    if "agent" not in job:
        return job
    cfg = cfg or config.load()
    raw = job["agent"]
    try:
        Agent.from_dict(raw)
    except ValueError as e:
        raise LaneError(f"{where}: {e}") from None
    if not job.get("brief"):
        raise LaneError(f"{where}: an [agent] job needs a brief; it is the agent's prompt")
    needs = job.setdefault("needs", {})
    try:
        brief_text = Path(job["brief"]).read_text(errors="replace")
    except OSError:
        brief_text = None
    try:
        eff = agents.apply(raw, policy, brief_text, list(needs.get("secrets") or []), agents.known_models(cfg),
                           cfg.agent_allow_bypass, has_command=bool(job.get("command")))
        agent = _agent_of(eff)
    except ValueError as e:
        raise LaneError(f"{where}: {e}") from None
    if job.get("command"):
        flagged = [k for k in AGENT_FLAG_KEYS if k in raw]
        if flagged:
            raise LaneError(f"{where}: set either `command` or [agent] {', '.join(flagged)}, not both "
                            "(with no `command`, fleet builds it from [agent])")
    else:
        job["command"] = agent_command(agent)
    job["agent"] = {**eff, "cli": agent.cli}
    tools = list(needs.get("tools") or [])
    if agent.cli not in tools:
        needs["tools"] = tools + [agent.cli]
    return job


def check_policy(cfg: config.Config, job: dict, repo: str, ref: str, where: str = "job"):
    """At dispatch: the job against the policy committed at the commit the lane starts from.

    Catches queued jobs and jobs built elsewhere: an [agent] outside its role's limits, a command that isn't
    the one its [agent] table builds, and a plain `claude -p` command in a repo with a policy."""
    policy = _policy(repo, ref, cfg, where)
    agent = job.get("agent")
    if agent:
        try:
            eff = agents.apply({k: v for k, v in agent.items() if k != "policy"}, policy, None,
                               list((job.get("needs") or {}).get("secrets") or []), agents.known_models(cfg),
                               cfg.agent_allow_bypass)
        except ValueError as e:
            raise LaneError(f"{where}: {e}") from None
        if eff.get("role") and job.get("command") != agent_command(_agent_of(eff)):
            raise LaneError(f"{where}: the command doesn't match its [agent] table under {policy.source if policy else 'the policy'}; "
                            "load the job file again (fleet builds the command)")
    elif policy is not None and HEADLESS_RE.search(job.get("command") or ""):
        raise LaneError(f"{where}: this repo has an agent policy ({policy.source}); a headless Claude session must "
                        "use an [agent] table with a role, not a plain `claude -p` command")
    check_bypass(job, where, cfg, policy)
    return policy


def load_job(path: str | Path, cfg: config.Config | None = None) -> dict:
    p = Path(path).expanduser().resolve()
    job = tomllib.loads(p.read_text())
    cfg = cfg or config.load()
    if job.get("brief"):
        brief = (p.parent / job["brief"]).expanduser()
        if not brief.exists():
            raise LaneError(f"{p}: brief file {brief} not found")
        job["brief"] = str(brief.resolve())
    if job.get("repo"):
        job["repo"] = str((p.parent / job["repo"]).expanduser().resolve())
    policy = _policy(_job_repo(job), job.get("ref", "HEAD"), cfg, str(p))
    resolve_agent(job, str(p), cfg, policy)
    if not job.get("command"):
        raise LaneError(f"{p}: `command` is required (or an [agent] table, which builds it)")
    check_bypass(job, str(p), cfg, policy)
    return job


def scoped(job: dict) -> bool:
    """Lanes that get only the secrets their job names: agent lanes, and any lane that bypasses permissions."""
    return bool(job.get("agent")) or bool(BYPASS_RE.search(job.get("command") or ""))


# ---------- leases ----------

def new_id() -> str:
    """A lane id no lease or detached job here uses: a day's leases pile up, so a bare 4-digit draw repeats."""
    while True:
        lane_id = f"{datetime.now():%m%d}-{secrets.token_hex(2)}"
        # The id plus any suffix: a test run names its lanes `<id>-1`, `<id>-c`.
        if not any(config.LANES.glob(f"{lane_id}*.json")) and not (config.STATE / "detached" / lane_id).exists():
            return lane_id


def new_token() -> str:
    """Names one start of a lane on its worker, and never another: an id can be given again. A stop names the start
    it ends, so it never answers for, or refuses, a later job with the same id."""
    return secrets.token_hex(8)


def _path(lane_id: str) -> Path:
    return config.LANES / f"{lane_id}.json"


def get(lane_id: str) -> dict:
    p = _path(lane_id)
    if not p.exists():
        raise LaneError(f"no lane {lane_id}")
    return json.loads(p.read_text())


def save(lease: dict) -> None:
    config.LANES.mkdir(parents=True, exist_ok=True)
    lease["updated"] = events.now_iso()
    tmp = _path(lease["id"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(lease, indent=2) + "\n")
    tmp.replace(_path(lease["id"]))


_held = threading.local()  # how deep this thread is in lock(): a signal handler runs on the thread it interrupts


@contextlib.contextmanager
def lock():
    """One driver-wide lock for read-decide-write on leases: placement + reservation, and state changes.

    Held only for local file work, never across an SSH call. Re-entrant on one thread, so a signal handler
    that takes it while the code it interrupted holds it goes on instead of waiting on itself for ever."""
    depth = getattr(_held, "depth", 0)
    if depth:
        _held.depth = depth + 1
        try:
            yield
        finally:
            _held.depth -= 1
        return
    config.LANES.mkdir(parents=True, exist_ok=True)
    with open(config.LANES / ".lock", "a") as f:
        # Counted before the flock and uncounted after the unlock: a handler landing in between then goes on
        # without the lock (its process is ending) rather than blocking on this thread's own descriptor.
        _held.depth = 1
        try:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
        finally:
            _held.depth = 0


def updating_dir() -> Path:
    return config.STATE / "updating"


def updating_hosts() -> set[str]:
    """Workers a `fleet doctor --fix` is changing right now: their update lock is held. Call under lock()."""
    out = set()
    for p in updating_dir().glob("*"):
        if p.name.startswith("."):
            continue
        try:
            with open(p) as f:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            out.add(p.name)
        except OSError:
            continue
    return out


def hold_update(name: str) -> int | None:
    """Take an update lock (a worker's, or `.fix`): its descriptor, which holds it until every copy is
    closed, or None when another process holds it. A worker's: call under lock(), after reading its leases."""
    updating_dir().mkdir(parents=True, exist_ok=True)
    fd = os.open(updating_dir() / name, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _refuse_updating(host: str) -> None:
    if host in updating_hosts():
        raise LaneError(f"{host} is being updated by `fleet doctor --fix`; try again when it ends")


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False


def _stale_reservation(lease: dict) -> bool:
    return lease.get("state") == "reserved" and (
        not _pid_alive(lease.get("pid")) or time.time() - lease.get("created_ts", 0) > RESERVE_MAX_S)


_lease_text: dict[str, tuple[tuple, str]] = {}  # path -> (stat, text) of the leases last read; see all_leases


def all_leases() -> list[dict]:
    """Every lease, oldest first. Placement asks many times under lock(), and thousands of ended leases pile up,
    so a file whose stat has not changed is not read again (save() replaces the file: a new inode each time)."""
    if not config.LANES.exists():
        return []
    out, seen = [], {}
    for p in config.LANES.glob("*.json"):
        try:
            st = p.stat()
            stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
            old = _lease_text.get(str(p))
            text = old[1] if old and old[0] == stamp else p.read_text()
            lease = json.loads(text)
        except (OSError, ValueError):
            continue  # removed or being replaced under us
        seen[str(p)] = (stamp, text)
        if _stale_reservation(lease):
            p.unlink(missing_ok=True)  # its `fleet exec` died before the hand-off finished
            continue
        out.append(lease)
    _lease_text.clear()
    _lease_text.update(seen)
    return sorted(out, key=lambda x: x["created_ts"])


def answered_at(view: dict | None, since_ts: float) -> float:
    """When the worker had answered the probe that made `view`; `since_ts`, the whole probe's end, if it doesn't say."""
    asked = (view or {}).get("driver_ts")
    return since_ts if asked is None else asked + (view.get("rtt_s") or 0)


def uncounted(lease: dict, view: dict | None, since_ts: float) -> bool:
    """Whether the probe that made `view` of the lease's worker missed this active lane: the worker did not list
    its folder, or listed it as too new to judge (its payload was still arriving), or the lane began after the
    worker had answered (its id may be an earlier lane's).

    Judged per worker, by what it listed: one worker answers seconds before the slowest does, and a hand-off can
    take minutes. With no listing, by time: when the worker was asked, else `since_ts`, the whole probe's end."""
    view = view or {}
    created, asked = lease.get("created_ts") or 0, view.get("driver_ts")
    if asked is None:
        return created > since_ts
    if not view.get("lane_ids_ok") or "lane_ids" not in view:
        return created > asked
    return (lease["id"] not in view["lane_ids"] or lease["id"] in (view.get("lane_ids_new") or [])
            or created > answered_at(view, since_ts))


def pending_by_host(since_ts: float, views: list[dict] | None = None) -> dict[str, int]:
    """Lanes started (or reserved) that the probe behind `views` didn't count."""
    by_name = {v.get("name"): v for v in views or []}
    out: dict[str, int] = {}
    for lease in all_leases():
        if lease["state"] in ACTIVE and uncounted(lease, by_name.get(lease["host"]), since_ts):
            out[lease["host"]] = out.get(lease["host"], 0) + 1
    return out


def lease_cpus(lease: dict) -> int:
    try:
        return max(1, int((lease.get("needs") or {}).get("cpus") or 1))
    except (TypeError, ValueError):
        return 1


def cpus_by_host() -> dict[str, int]:
    """CPU threads this driver's active (and reserved) lanes asked for, per host."""
    out: dict[str, int] = {}
    for lease in all_leases():
        if lease["state"] in ACTIVE:
            out[lease["host"]] = out.get(lease["host"], 0) + lease_cpus(lease)
    return out


def reserve(job: dict, host: str, reason: str, lane_id: str) -> dict:
    """Hold a slot on `host` for this process's coming hand-off. Call under lock(), right after place()."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", lane_id):
        raise LaneError(f"bad lane id {lane_id!r}")
    if _path(lane_id).exists():
        raise LaneError(f"lane {lane_id} already exists")
    _refuse_updating(host)
    now = time.time()
    lease = {
        "id": lane_id, "title": job.get("title") or job["command"][:60], "host": host, "state": "reserved",
        "created": events.now_iso(), "created_ts": now, "lease_until": now + RESERVE_MAX_S, "pid": os.getpid(),
        "repo_path": job.get("repo"), "repo_name": None, "base_sha": None, "branch": job.get("branch") or f"lane/{lane_id}",
        "command": job["command"], "brief": bool(job.get("brief")), "agent": job.get("agent"),
        "needs": job.get("needs", {}), "placement": reason, "dirty_at_dispatch": False,
        "start_token": new_token(),
        "touches": job.get("touches") or [], "proposal_id": job.get("proposal_id"),
        **({"test": job["test"]} if job.get("test") else {}),
    }
    save(lease)
    return lease


def release(lane_id: str) -> None:
    """Drop this process's reservation if the hand-off never turned it into a lane."""
    with lock():
        try:
            lease = get(lane_id)
        except LaneError:
            return
        if lease.get("state") == "reserved" and lease.get("pid") == os.getpid():
            _path(lane_id).unlink(missing_ok=True)


# ---------- git helpers (driver side) ----------

def _git(repo: str, *args: str, check: bool = True) -> str:
    res = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if check and res.returncode != 0:
        raise LaneError(f"git {' '.join(args)}: {res.stderr.strip()}")
    return res.stdout.strip()


def repo_info(path: str | None) -> tuple[str, str]:
    root = _git(path or os.getcwd(), "rev-parse", "--show-toplevel")
    name = re.sub(r"[^A-Za-z0-9._-]", "-", Path(root).name)
    return root, name


def _bundle(repo: str, sha: str, ref: str, exclude: list[str]) -> bytes:
    """A git bundle of `sha` under `ref`, leaving out what the worker already has.

    Built in a throwaway bare repo that borrows the source repo's objects, so nothing is written
    into the user's repo and none of its hooks run. A bundle needs a ref name, hence the scratch repo.
    """
    common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    have = []
    for s in exclude:  # only commits the driver also has can be left out
        if subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{s}^{{commit}}"], capture_output=True).returncode == 0:
            have.append(s)
    with tempfile.TemporaryDirectory(prefix="fleet-handoff-", suffix=config.NOINDEX) as tmp:
        scratch = Path(tmp) / "h.git"
        subprocess.run(["git", "init", "-q", "--bare", str(scratch)], check=True, capture_output=True)
        (scratch / "objects" / "info" / "alternates").write_text(str(common / "objects") + "\n")
        _git(str(scratch), "update-ref", ref, sha)
        out = Path(tmp) / "h.bundle"
        res = subprocess.run(["git", "-C", str(scratch), "bundle", "create", "-q", str(out), ref, *[f"^{h}" for h in have]],
                             capture_output=True, text=True)
        if res.returncode != 0 and have and "empty bundle" in res.stderr:
            # The worker already has this exact commit under another lane: send it with no exclusions.
            res = subprocess.run(["git", "-C", str(scratch), "bundle", "create", "-q", str(out), ref],
                                 capture_output=True, text=True)
        if res.returncode != 0:
            raise LaneError(f"git bundle: {res.stderr.strip()}")
        return out.read_bytes()


def hand_off(repo: str, name: str, host: str, sha: str, ref: str) -> None:
    """Copy one commit into the worker's bare repo as `ref`.

    A bundle over SSH, not a push: a hand-off isn't publishing, so the repo's pre-push hooks
    (which may refuse anything but HEAD, or run minutes of checks) don't apply.
    """
    heads = remote.run(host, [config.LANE_BIN, "heads", name])
    exclude = (heads.stdout or b"").decode().split() if heads.returncode == 0 else []
    res = remote.run(host, [config.LANE_BIN, "receive", name], stdin=_bundle(repo, sha, ref, exclude), timeout=900)
    if res.returncode != 0:
        err = (res.stderr or b"").decode(errors="replace").strip()
        if res.returncode == 2 and b"lane prepare" in (res.stdout or b""):  # an old runner printing its usage
            raise LaneError(f"{host}: its lane runner is older than this fleet; run `fleet up --only {host}`")
        raise LaneError(f"hand-off to {host}: {err or f'exit {res.returncode}'}")


def container_command(command: str, image: str, secret_names: list[str] | None = None) -> str:
    """cmd.sh for a lane that runs inside a Docker image: the worktree is mounted at /work, the brief read-only.

    Named secrets pass through as `-e NAME` (name only: docker reads the value from the lane's environment)."""
    from .place import IMAGE_RE
    if not IMAGE_RE.match(image):
        raise LaneError(f"bad image reference {image!r}")
    q = shlex.quote
    return "\n".join([
        f"# fleet: runs inside {image}. Your command: {command.splitlines()[0][:200] if command.strip() else ''}",
        'set -- docker run --rm --init -v "$FLEET_WORKTREE:/work" -w /work -e FLEET_LANE -e FLEET_CPUS -e FLEET_WORKTREE=/work'
        + "".join(f" -e {n}" for n in config.check_secret_names(secret_names, "needs.secrets")),
        'if [ -n "${FLEET_BRIEF:-}" ]; then',
        '  set -- "$@" -v "$(dirname "$FLEET_BRIEF"):/fleet:ro" -e FLEET_BRIEF=/fleet/BRIEF.md',
        "fi",
        f'"$@" {q(image)} sh -c {q(command.rstrip())}',
    ])


FILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _payload(command: str, brief: str | None, secrets: list[str] | None = None, cfg: config.Config | None = None,
             conf: str | None = None, files: dict[str, str] | None = None,
             scoped: tuple[list[str], str] | None = None) -> bytes:
    """cmd.sh, BRIEF.md, lane.conf (CPU threads, warm slots, keep list), and for jobs with needs.secrets
    the secret NAMES and where to fetch missing ones. Never values.

    `files` ({name: local path}) go under files/: data for the command (a `fleet test` shard's ids), read
    from $FLEET_LANE_DIR/payload/files/<name>. Every runner unpacks the whole payload, so old ones too.

    `scoped` ((names, command)) makes a lane with scoped secrets: `scoped` lists the only secret names the
    lane may see and cmd-scoped.sh is the command; `command` is then SCOPED_STUB, for old runners."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
            tar.addfile(info, io.BytesIO(data))
        add("cmd.sh", (command.rstrip() + "\n").encode())
        if brief:
            add("BRIEF.md", Path(brief).read_bytes())
        if conf:
            add("lane.conf", conf.encode())
        if scoped:
            add("scoped", ("\n".join(config.check_secret_names(scoped[0], "scoped secrets")) + "\n").encode())
            add("cmd-scoped.sh", (scoped[1].rstrip() + "\n").encode())
        for name, path in (files or {}).items():
            if not FILE_NAME_RE.match(name):
                raise LaneError(f"bad payload file name {name!r}")
            add(f"files/{name}", Path(path).read_bytes())
        if secrets:
            add("secrets", ("\n".join(config.check_secret_names(secrets, "needs.secrets")) + "\n").encode())
            sec = cfg.secrets if cfg else config.Secrets()
            if sec.provider:
                add("secrets-provider", f"provider={sec.provider}\nproject={sec.project}\nconfig={sec.config}\n".encode())
    return buf.getvalue()


def _check(res: subprocess.CompletedProcess, what: str) -> str:
    if res.returncode != 0:
        msg = (res.stderr or b"").decode(errors="replace").strip() or (res.stdout or b"").decode(errors="replace").strip()
        raise LaneError(f"{what}: {msg or f'exit {res.returncode}'}")
    return (res.stdout or b"").decode(errors="replace").strip()


# ---------- operations ----------

def lane_command(job: dict, secret_names: list[str] | None = None) -> str:
    """cmd.sh's body: `script` when the job has one (`fleet test` shards: the lease keeps the short `command`
    for people to read), else `command`; wrapped in `docker run` for a container job."""
    body = job.get("script") or job["command"]
    image = (job.get("needs") or {}).get("image")
    return container_command(body, image, secret_names) if image else body


def dispatch(cfg: config.Config, job: dict, host: str, reason: str = "", lane_id: str | None = None,
             base_ref: str | None = None, started=None) -> dict:
    """Hand the job's commit to `host` and start it there.

    With `base_ref`, the commit is already on the worker under that ref (an earlier lane of the same
    `fleet test` run handed it off), so this only starts the lane: one hand-off per worker, not per lane.

    Interrupted while the lane starts (hold_interrupts), it lets the start finish, ends the job as `fleet stop`
    does and raises KeyboardInterrupt. `started(lease)` is called once the lease is saved, still inside that."""
    if os.environ.get("FLEET_LANE"):
        raise LaneError("this is already a lane; lanes don't start lanes (hand the work back to the driver instead)")
    lane_id = lane_id or job.get("id") or new_id()
    if not re.fullmatch(r"[A-Za-z0-9._-]+", lane_id):
        raise LaneError(f"bad lane id {lane_id!r}")
    token = new_token()
    if _path(lane_id).exists():
        mine = get(lane_id)
        token = mine.get("start_token") or token  # a `fleet stop` since the reservation has named this one
        if not (mine.get("state") == "reserved" and mine.get("pid") == os.getpid()):
            raise LaneError(f"lane {lane_id} already exists")
    with lock():
        _refuse_updating(host)
    repo, name = repo_info(job.get("repo"))
    ref = job.get("ref", "HEAD")
    sha = _git(repo, "rev-parse", f"{ref}^{{commit}}")
    dirty = bool(_git(repo, "--no-optional-locks", "status", "--porcelain"))  # never rewrites the index
    branch = job.get("branch") or f"lane/{lane_id}"
    # Again here, against the commit the lane starts from: queued jobs reach dispatch without load_job.
    check_policy(cfg, job, repo, sha)
    check_claude_limit(cfg, job, host)
    try:
        secret_names = config.check_secret_names(((job.get("needs") or {}).get("secrets")), "needs.secrets")
    except ValueError as e:
        raise LaneError(str(e)) from e

    # FLEET_CPUS goes in cmd.sh itself, so it reaches the command whatever version the worker's runner is.
    cmd = f"export FLEET_CPUS={lease_cpus(job)}\n{lane_command(job, secret_names)}"
    try:
        conf = slots.lane_conf(cfg, name, host, lease_cpus(job))
    except slots.SlotError as e:
        raise LaneError(str(e)) from e
    if scoped(job):
        allowed = sorted(set(secret_names) | set(agents.AUTH_SECRETS))
        payload = _payload(SCOPED_STUB, job.get("brief"), secret_names, cfg, conf, job.get("files"), (allowed, cmd))
    else:
        payload = _payload(cmd, job.get("brief"), secret_names, cfg, conf, job.get("files"))

    if not base_ref:
        base_ref = f"refs/fleet/base/{lane_id}"
        try:
            _check(remote.run(host, [config.LANE_BIN, "prepare", name]), f"{host}: prepare {name}")
            hand_off(repo, name, host, sha, base_ref)
        except (LaneError, subprocess.TimeoutExpired, OSError) as e:
            raise HandoffError(str(e) if not isinstance(e, subprocess.TimeoutExpired) else f"{host}: no answer",
                               started=False) from e
    started_ts = time.time()
    with hold_interrupts() as held:
        if held.asked:
            raise KeyboardInterrupt  # it came during the hand-off, before anything was started
        error, there = None, True
        try:
            _check(remote.run(host, [config.LANE_BIN, "start", lane_id, name, base_ref, branch, token], stdin=payload,
                              timeout=START_MAX_S), f"{host}: start lane")
        except KeyboardInterrupt:
            held.asked.append(signal.SIGINT)
            error = f"{host}: start lane: interrupted"
        except (LaneError, subprocess.TimeoutExpired, OSError) as e:
            error = str(e) if not isinstance(e, subprocess.TimeoutExpired) else f"{host}: start lane: no answer"
        landed = not error
        if error and not held.asked:
            there = not _not_started(host, lane_id, token)

        def saved() -> dict:
            return _save_started(cfg, job, lane_id, host, reason, repo, name, sha, branch, dirty, started_ts, token)

        # A start with no clear answer is tracked as a lane too (reconcile finds it or marks it lost), and the
        # command never runs anywhere else.
        lease = saved() if there or held.asked else None
        if lease and not error and started and not held.asked:
            started(lease)
        if held.over():
            _end_interrupted(lease or saved(), landed)
            raise KeyboardInterrupt
        if error and there:
            raise HandoffError(f"{error}; lane {lane_id} may have started on {host}", started=None, token=token)
        if error:
            raise HandoffError(error, started=False, token=token)
    events.emit(cfg, "lane.dispatched", lease, f"lane {lane_id} → {host}: {lease['title']}")
    return lease


# ---------- an interrupt while a lane starts ----------

_INTERRUPTS = (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)
_holding: _Held | None = None  # the process's one hold: a start on another thread shares it


class _Held:
    """What came while interrupts are held: see hold_interrupts."""

    def __init__(self, asked: list[int] | None = None):
        self.asked: list[int] = [] if asked is None else asked
        self._before: dict = {}

    def _take(self) -> None:
        now = {s: signal.getsignal(s) for s in _INTERRUPTS}
        if any(h not in (signal.SIG_DFL, signal.SIG_IGN, signal.default_int_handler) for h in now.values()):
            return  # the process has an ending of its own (a queued job's placer) and lets starts finish itself
        for s, h in now.items():
            if h != signal.SIG_IGN:  # `nohup` and background shells ignore some: they stay ignored
                self._before[s] = signal.signal(s, self._came)

    def _came(self, sig, _frame) -> None:
        if not self.asked:
            with contextlib.suppress(OSError):  # the terminal may be what went away
                os.write(2, b"fleet: interrupted; ending what has started, which can take a few minutes\n")
        self.asked.append(sig)

    def _give_back(self) -> None:
        for s in list(self._before):
            signal.signal(s, self._before.pop(s))

    def over(self) -> bool:
        """The last look: True when an interrupt came, and they stay held while it is acted on. Else they have
        their usual effect again before this returns, so none is lost in between."""
        if not self.asked and self._before:
            self._give_back()
            if self.asked:
                self._take()
        return bool(self.asked)


@contextlib.contextmanager
def hold_interrupts(drop: bool = False):
    """Ctrl-C, a closed terminal and a terminate signal only leave a note in `asked` while this is open, so what is
    under way finishes; one that nobody acted on is raised as KeyboardInterrupt at the end, or dropped with `drop`."""
    global _holding
    if _holding is not None or threading.current_thread() is not threading.main_thread():
        yield _Held(_holding.asked if _holding is not None else None)
        return
    held = _holding = _Held()
    try:
        held._take()
        yield held
    finally:
        _holding = None
        held._give_back()
    if held.asked and not drop:
        raise KeyboardInterrupt


def _named(token: str | None) -> list[str]:
    return [token] if token else []


def _stop_on_worker(host: str, lane_id: str, token: str | None) -> subprocess.CompletedProcess:
    # Up to ~2 min: the runner waits for the repo's .fleet/lane-post.sh teardown before giving up on it.
    return remote.run(host, [config.LANE_BIN, "stop", lane_id, *_named(token)], timeout=150)


def end_start(host: str, lane_id: str, token: str | None = None, made: tuple[str, str] | None = None) -> str | None:
    """End a job nobody is waiting for: stopped as `fleet stop` stops it, then its folder, checkout and branch
    removed. A start still at work on the worker does the removing when it ends; one that has yet to arrive is refused.

    `made`: (repo, branch) of a start that is known to have finished; a runner from before tokens leaves the branch.
    Returns why the job may still be there, None when it is not."""
    try:
        res = _stop_on_worker(host, lane_id, token)
        if res.returncode != 0 and not _not_started(host, lane_id, token):
            _check(res, f"{host}: stop")
        res = _drop_on_worker(host, lane_id, token)
        _check(res, f"{host}: clean")
        if made and made[1].startswith("lane/") and b" and its branch" not in res.stdout:
            remote.run(host, [config.LANE_BIN, "gc-branch", *made], timeout=60)
    except (LaneError, OSError) as e:
        return str(e)
    except subprocess.TimeoutExpired:
        return f"{host}: no answer"
    return None


def _drop_on_worker(host: str, lane_id: str, token: str | None) -> subprocess.CompletedProcess:
    """Remove a lane whose work nobody wants: no output saved, and its branch goes too."""
    return remote.run(host, [config.LANE_BIN, "clean", lane_id, token or "", "branch"], timeout=60)


def _end_interrupted(lease: dict, landed: bool) -> None:
    """The lease goes last: while the job may be on its worker, `fleet lanes` lists it and `fleet stop` ends it."""
    why = end_start(lease["host"], lease["id"], lease.get("start_token"),
                    (lease["repo_name"], lease["branch"]) if landed else None)
    if why is None:
        with lock():
            _path(lease["id"]).unlink(missing_ok=True)
        return
    with contextlib.suppress(OSError):
        print(f"fleet: could not end lane {lease['id']} ({why}). Run `fleet stop {lease['id']}`.", file=sys.stderr, flush=True)


def _not_started(host: str, lane_id: str, token: str | None) -> bool:
    """True only if the worker answers and says this start made no lane there (or one that never got a session)."""
    try:
        res = remote.run(host, [config.LANE_BIN, "status", lane_id], timeout=15)
    except (subprocess.TimeoutExpired, OSError):
        return False
    if res.returncode != 0:
        return False
    row = _row_of(_parse_status(res.stdout.decode(errors="replace")), lane_id, token)
    if row is None:
        return True
    if row["state"] == "dead" and not row["started"]:  # no session ever ran it
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            _drop_on_worker(host, lane_id, token)
        return True
    return False


def _save_started(cfg, job, lane_id, host, reason, repo, name, sha, branch, dirty, now, token) -> dict:
    lease = {
        "id": lane_id,
        "title": job.get("title") or job["command"][:60],
        "host": host,
        "state": "starting",
        "created": events.now_iso(),
        "created_ts": now,
        "lease_until": now + cfg.lease_ttl_min * 60,
        "repo_path": repo,
        "repo_name": name,
        "base_sha": sha,
        "branch": branch,
        "command": job["command"],
        "brief": bool(job.get("brief")),
        "agent": job.get("agent"),
        "needs": job.get("needs", {}),
        "placement": reason,
        "dirty_at_dispatch": dirty,
        "touches": job.get("touches") or [],
        "proposal_id": job.get("proposal_id"),
        "start_token": token,
        **({"test": job["test"]} if job.get("test") else {}),
    }
    save(lease)
    return lease


def _parse_status(text: str) -> dict:
    """`lane status` rows, by id and by (id, start token)."""
    rows = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            parts += [""] * (9 - len(parts))
            row = {"state": parts[1], "rc": parts[2], "started": parts[3], "ended": parts[4], "branch": parts[5],
                   "slot": parts[6], "ended_at": parts[7], "token": parts[8]}
            rows[parts[0]] = rows[parts[0], row["token"]] = row
    return rows


def _row_of(rows: dict, lane_id: str, token: str | None) -> dict | None:
    """The row of the lane this start made, never one an earlier start with the same id left. A row or a lease
    without a token is from before tokens: there the id decides."""
    row = rows.get(lane_id)
    if token and row and row["token"]:
        return rows.get((lane_id, token))
    return row


def _set_state(lease: dict, state: str, note: str = "") -> str:
    """Save the lease in its new state; returns the event's text."""
    lease["state"] = state
    rc = f" rc={lease['rc']}" if lease.get("rc") not in (None, "") else ""
    save(lease)
    return f"lane {lease['id']} {state} on {lease['host']}{rc}: {lease['title']}" + (f" ({note})" if note else "")


def mark_collected(cfg: config.Config, lane_id: str, note: str, **keys) -> dict:
    """The one way an ended lane becomes `collected`: how it ended moves to `outcome`, `keys` are set too.

    Judged by the lease on disk under lock(), never by a copy read before a slow fetch: another process may
    have collected the lane meanwhile, and then its `outcome` stays."""
    text = None
    with lock():
        lease = get(lane_id)
        lease.update(keys)
        if lease["state"] in TERMINAL:
            lease["outcome"] = lease["state"]
            lease["collected"] = events.now_iso()
            text = _set_state(lease, "collected", note)
        else:
            save(lease)
    if text:
        events.emit(cfg, "lane.collected", lease, text)
    return lease


# `lane status` takes a while per finished lane folder: 338 of them on a loaded worker took 15 s, and an
# answer cut off there leaves every ended lane looking unfinished.
STATUS_TIMEOUT_S = 60


def reconcile(cfg: config.Config) -> list[dict]:
    """Ask each host about its active lanes, renew leases, emit an event per state change."""
    active = [lease for lease in all_leases() if lease["state"] in ACTIVE and lease["state"] != "reserved"]
    by_host: dict[str, list[dict]] = {}
    for lease in active:
        by_host.setdefault(lease["host"], []).append(lease)

    def ask(host: str):
        try:
            return host, remote.run(host, [config.LANE_BIN, "status"], timeout=STATUS_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return host, None

    changes: list[dict] = []
    for host, res in remote.parallel(ask, by_host):
        text = res.stdout.decode(errors="replace") if res is not None and res.returncode == 0 else None
        changes += apply_status(cfg, host, by_host[host], text)
    return changes


def apply_status(cfg: config.Config, host: str, leases: list[dict], status: str | None) -> list[dict]:
    """Bring these leases in line with `lane status` output from their host (None: the host didn't answer).

    Each change is re-checked against the lease on disk under lock(), so a `fleet run --wait` and the
    background watcher reconciling the same lane emit its events once, not twice."""
    moved: list[tuple[dict, str, str]] = []
    now = time.time()
    rows = _parse_status(status) if status is not None else None
    for lease in leases:
        if rows is None:
            new, note, update = ("lost", f"{host} unreachable past the lease", {}) if now > lease["lease_until"] else (None, "", {})
        else:
            row = _row_of(rows, lease["id"], lease.get("start_token"))
            if not row:
                new, note, update = "lost", "lane missing on host", {}
            else:
                update = {"rc": row["rc"], "started": row["started"], "ended": row["ended"],
                          "lease_until": now + cfg.lease_ttl_min * 60}
                if row["ended_at"]:
                    update["ended_at"] = row["ended_at"]  # epoch seconds, sub-second (a runner from before has none)
                if row["slot"]:
                    update["slot"] = row["slot"]  # the warm slot it runs in (worker/lane), empty for a fresh worktree
                new = "lost" if row["state"] == "dead" else row["state"]
                note = "session ended without a result (reboot or crash?)" if row["state"] == "dead" else ""
        tmp, whole = None, False
        if new in ("done", "failed", "stopped") and new != lease["state"]:
            tmp, whole = _fetch_to_temp(lease)  # the SSH call and the write: before taking the lock
            if new == "stopped" and not update["ended"] and not whole:
                new = None  # still stopping: the job or its teardown prints on, so the lane hasn't ended yet
        try:
            with lock():
                try:
                    cur = get(lease["id"])
                except LaneError:
                    cur = None  # cleaned up meanwhile
                if cur is None or cur["state"] not in ACTIVE or cur["state"] == "reserved":
                    # Someone else already moved it on; our fetch may be the only one that worked.
                    if tmp and (cur is None or cur["state"] != "reserved"):
                        _place_log(cur, lease["id"], tmp, whole)
                        if cur:
                            save(cur)
                    continue
                cur.update(update)
                if tmp:
                    # The mover's copy replaces any part: a reused lane id must not keep the old log.
                    _place_log(cur, lease["id"], tmp, whole, replace=True)
                lease.clear()
                lease.update(cur)
                if new and new != cur["state"]:
                    moved.append((cur, new, _set_state(cur, new, note)))
                    lease.update(cur)
                elif update:
                    save(cur)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
    # Notifiers run after the lock is released: one may well call `fleet` itself.
    return [events.emit(cfg, f"lane.{state}", cur, text) for cur, state, text in moved]


def listed_for_probe(host: str) -> list[dict]:
    """(id, created_ts) of the host's active leases that have a lane started: the ones a probe may judge.
    Call under lock(), just before the probe's SSH call."""
    return [{"id": x["id"], "created_ts": x.get("created_ts", 0)} for x in all_leases()
            if x["host"] == host and x["state"] in ACTIVE and x["state"] != "reserved"]


def reconcile_probe(cfg: config.Config, view: dict, listed: list[dict]) -> list[dict]:
    """Mark lost the listed leases a fresh probe shows the worker no longer has: started before it booted, or
    with no lane folder. An unreadable boot time keeps those only the boot time would have dropped."""
    if not view.get("reachable") or not listed:
        return []
    boot, ts, driver_ts = view.get("boot_ts"), view.get("ts"), view.get("driver_ts")
    ids = set(view.get("lane_ids") or [])
    moved = []
    with lock():
        for item in listed:
            try:
                cur = get(item["id"])
            except LaneError:
                continue
            if cur["state"] not in ACTIVE or cur["state"] == "reserved" or cur["host"] != view["name"]:
                continue
            why = None
            if boot and ts and driver_ts is not None and item["created_ts"] + (ts - driver_ts) < boot - 2 - (view.get("rtt_s") or 0):
                why = "worker rebooted"
            elif view.get("lane_ids_ok", True) and item["id"] not in ids:
                why = "lane missing on host"
            if why:
                cur["lost_why"] = why
                moved.append((cur, _set_state(cur, "lost", why)))
    return [events.emit(cfg, "lane.lost", cur, text) for cur, text in moved]


def reconcile_one(cfg: config.Config, lane_id: str, status: str | None) -> list[dict]:
    """reconcile() for one lane, from a status line already fetched (wait.follow's combined poll)."""
    lease = get(lane_id)
    if lease["state"] not in ACTIVE or lease["state"] == "reserved":
        return []
    return apply_status(cfg, lease["host"], [lease], status)


_GONE_RC = 96  # the log scripts' own exit code: the worker has no folder for this lane
_LOG_MARK = b"\x1efleet-log ended="


class LogGone(LaneError):
    """The worker no longer has the lane, so its output can't be fetched again."""


class LaneLog(NamedTuple):
    data: bytes
    whole: bool  # the lane had finished on the worker before the log was read, so nothing can follow


def _runner_pattern(lane_id: str) -> str:
    """`pgrep -f` pattern for the lane's own runner: a whole command line that is the runner script and its
    arguments, after at most a shell and its options. Anything else that only mentions them is not the runner:
    the worker's tmux server keeps the `tmux new-session ... lane _run <id>` that started it for as long as it lives."""
    return rf"^([^ ]+ (-[^ ]+ )*)?[^ ]*/\.fleet/bin/lane _run {re.escape(lane_id)}$"


def fetch_log(lease: dict) -> LaneLog | None:
    """The lane's output so far from its worker, byte for byte; None when it didn't answer. Raises LogGone.

    The lane has finished when the runner wrote its last phase, or when the runner's process is gone (a
    reboot, a kill). `stopped` alone doesn't say so: `lane stop` writes it before the job and its teardown
    have stopped printing. When the processes can't be listed, the lane counts as unfinished.
    A lane folder with no log file is a job that printed nothing (stopped before its command began)."""
    lid = lease["id"]
    script = f"""d="$HOME/.fleet/lanes/"{shlex.quote(lid)}
[ -d "$d" ] || exit {_GONE_RC}
key() {{ sed -n "s/^$1=//p" "$d/status" 2>/dev/null | head -n 1; }}
ended=1
if [ "$(key phase)" != end ]; then
  pgrep -f {shlex.quote(_runner_pattern(lid))} >/dev/null 2>&1
  [ $? = 1 ] || ended=0
  # no process yet: `lane start` is still preparing the checkout (the runner gives it 10 minutes too)
  created="$(key created_epoch)"
  if [ "$(key state)" = starting ] && [ $(($(date +%s) - ${{created:-0}})) -lt 600 ]; then ended=0; fi
fi
printf '\036fleet-log ended=%s\n' "$ended"
[ -f "$d/log" ] || exit 0
cat "$d/log"
"""
    try:
        res = remote.run_script(lease["host"], script, timeout=120)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode == _GONE_RC:
        raise LogGone(f"{lease['host']} no longer has lane {lid}")
    _, mark, rest = (res.stdout or b"").partition(_LOG_MARK)
    if res.returncode != 0 or not mark:
        return None
    ended, _, data = rest.partition(b"\n")
    return LaneLog(data, ended == b"1")


def _fetch_to_temp(lease: dict) -> tuple[Path | None, bool]:
    """(the fetched log in a temp file, whether it is whole); (None, False) when there is none to save."""
    try:
        log = fetch_log(lease)
    except LogGone:
        log = None
    return (logs.write_lane_log_temp(lease["id"], log.data), log.whole) if log else (None, False)


def _place_log(lease: dict | None, lane_id: str, tmp: Path, whole: bool, replace: bool = False) -> None:
    """Make `tmp` the saved copy when it is better, and say so on the lease (`log`, `log_whole`).

    A whole copy beats any part and nothing replaces it; of two parts the longer stays, unless `replace`.
    Call under lock(), with the lease as it is on disk (None: it has none), and save it after. The caller
    deletes a `tmp` left over."""
    p = logs.lane_log_path(lane_id)
    if lease and lease.get("log_whole") and p.exists():
        return
    if replace or (whole and lease) or tmp.stat().st_size > (p.stat().st_size if p.exists() else 0):
        tmp.replace(p)
        if lease:
            lease["log"] = str(p)
    if whole and lease:
        lease["log_whole"] = True


def _keep_log(lane_id: str, log: LaneLog) -> None:
    tmp = logs.write_lane_log_temp(lane_id, log.data)
    try:
        with lock():  # only the compare and the rename: a long log holds up no other command
            try:
                cur = get(lane_id)
            except LaneError:
                cur = None
            _place_log(cur, lane_id, tmp, log.whole)
            if cur:
                save(cur)
    finally:
        tmp.unlink(missing_ok=True)


def saved_log(lease: dict) -> Path | None:
    """The copy of the lane's output on this Mac, whole or not."""
    return next((Path(p) for p in (lease.get("log"), logs.lane_log_path(lease["id"])) if p and Path(p).exists()), None)


def say_if_part(lease: dict, why: str) -> None:
    """The one line that goes with a saved copy the worker can no longer complete, every time it is handed
    back and whatever happened to the lane since: only `log_whole` says a copy is all of the output."""
    if not lease.get("log_whole"):
        print(f"fleet: {why}; the output saved here may not be all of it", file=sys.stderr)


def ensure_log(lease: dict) -> Path | None:
    """The saved copy of a lane's whole output, fetched unless it is already here. `lease` is brought up to
    date with the one on disk.

    None: the worker didn't answer or the lane still prints, so keep the lane; saved_log() may have a part.
    Raises LogGone when the worker no longer has the lane and nothing is saved."""
    with contextlib.suppress(LaneError):
        lease.update(get(lease["id"]))
    saved = saved_log(lease)
    if saved and lease.get("log_whole"):
        return saved
    try:
        log = fetch_log(lease)
    except LogGone as e:
        if not saved:
            raise
        say_if_part(lease, str(e))
        return saved
    if log is None:
        return None
    _keep_log(lease["id"], log)
    with contextlib.suppress(LaneError):
        lease.update(get(lease["id"]))
    return logs.lane_log_path(lease["id"]) if log.whole else None


def require_log(lease: dict) -> None:
    """Before a lane is cleaned, which deletes the worker's copy: its whole output is saved here, or the
    worker no longer has it. Raises LaneError otherwise."""
    try:
        if ensure_log(lease) is None:
            raise LaneError(f"{lease['host']}: could not fetch all of lane {lease['id']}'s output")
    except LogGone as e:
        print(f"fleet: {e}; its output is gone", file=sys.stderr)


def clean_on_worker(lease: dict, timeout: float = 60) -> None:
    """The one way an ended lane is removed from its worker: never before its output is safe."""
    require_log(lease)
    _check(remote.run(lease["host"], [config.LANE_BIN, "clean", lease["id"], *_named(lease.get("start_token"))], timeout=timeout),
           f"{lease['host']}: clean")


def collect(cfg: config.Config, lane_id: str, clean: bool = False) -> dict:
    lease = get(lane_id)
    url = remote.repo_url(lease["host"], lease["repo_name"])
    b = lease["branch"]
    fetch = subprocess.run(["git", "-C", lease["repo_path"], "fetch", "--quiet", url, f"+refs/heads/{b}:refs/heads/{b}"],
                           capture_output=True, text=True)
    if fetch.returncode != 0:
        raise LaneError(f"fetch from {lease['host']}: {fetch.stderr.strip()}")
    rng = f"{lease['base_sha']}..{b}"
    commits = _git(lease["repo_path"], "log", "--oneline", rng).splitlines()
    stat = _git(lease["repo_path"], "diff", "--shortstat", rng)
    result = {"id": lane_id, "branch": b, "repo": lease["repo_path"], "commits": commits, "diffstat": stat,
              "state": lease["state"], "review": f"git -C {lease['repo_path']} diff {rng}"}
    if lease["state"] in TERMINAL:
        if clean:  # before the lease moves on, so a failed fetch leaves it as it was
            try:
                require_log(lease)
            except LaneError as e:
                raise LaneError(f"{e}; `fleet collect {lane_id} --clean` tries again") from e
        lease = mark_collected(cfg, lane_id, f"{len(commits)} commit(s), {stat or 'no changes'}")
        if clean:
            clean_on_worker(lease)
    return result


def stop(cfg: config.Config, lane_id: str) -> dict:
    lease = get(lane_id)
    res = _stop_on_worker(lease["host"], lane_id, lease.get("start_token"))
    reconcile(cfg)
    # A waiter can see the lane end, and clean it, before the runner's stop has returned: that lane is stopped.
    if res.returncode != 0 and get(lane_id)["state"] in ACTIVE | {"lost"}:
        _check(res, f"{lease['host']}: stop")
    with contextlib.suppress(LogGone):
        ensure_log(lease)
    return get(lane_id)


def lane_log(lane_id: str, lines: int = 200) -> str:
    """Live output from the worker; the local copy when the worker can't be reached or no longer has the lane."""
    lease = get(lane_id)
    # Not `lane log`: it answers a missing lane with nothing and exit 0, as for a job that printed nothing.
    script = (f'd="$HOME/.fleet/lanes/"{shlex.quote(lane_id)}\n[ -d "$d" ] || exit {_GONE_RC}\n'
              f'[ -f "$d/log" ] || exit 0\ntail -n {int(lines)} "$d/log"\n')
    why = "unreachable"
    try:
        res = remote.run_script(lease["host"], script, timeout=20)
        if res.returncode == 0:
            return res.stdout.decode(errors="replace").strip()
        if res.returncode == _GONE_RC:
            why = "no longer has the lane"
    except (subprocess.TimeoutExpired, OSError):
        pass
    local = saved_log(lease)
    if local:
        say_if_part(lease, f"{lease['host']} {why}")
        return "\n".join(local.read_text(errors="replace").splitlines()[-lines:]) + f"\n[local copy: {local}]"
    raise LaneError(f"{lease['host']} {why} and no local copy of lane {lane_id}'s log")


def attach(lane_id: str) -> int:
    lease = get(lane_id)
    return remote.interactive(lease["host"], [config.LANE_BIN, "attach", lane_id])


# ---------- watcher ----------

def watcher_alive() -> bool:
    try:
        os.kill(int(config.WATCH_PID.read_text()), 0)
        return True
    except (OSError, ValueError):
        return False


def ensure_watcher() -> None:
    """Start a background `fleet watch` if none is running. It exits once no lanes are active."""
    if os.environ.get("FLEET_NO_WATCH") or watcher_alive():
        return
    config.LOGS.mkdir(parents=True, exist_ok=True)
    log = config.WATCH_LOG.open("a")
    subprocess.Popen(
        [sys.executable, "-m", "fleet_lib", "watch"],
        cwd=config.ROOT, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "PYTHONPATH": str(config.ROOT)},
    )


def watch(cfg: config.Config, forever: bool = False, interval: int | None = None, out=print) -> None:
    config.WATCH_PID.parent.mkdir(parents=True, exist_ok=True)
    config.WATCH_PID.write_text(str(os.getpid()))
    try:
        while True:
            changes = reconcile(cfg)
            for ev in changes:
                out(f"{ev['ts']} {ev['text']}")
            waiting = False
            if cfg.auto_drain:
                from . import drain, queue  # the orchestrator rides the same loop when it's on
                waiting = bool(queue.all_proposals(("approved",)))
                if waiting and (changes or not any(x["state"] in ACTIVE for x in all_leases())):
                    for d in drain.drain(cfg)["dispatched"]:
                        out(f"{events.now_iso()} drain: {d['proposal']} → lane {d['lane']} on {d['host']}")
            if not forever and not waiting and not any(lease["state"] in ACTIVE for lease in all_leases()):
                return
            time.sleep(interval or cfg.watch_interval_s)
    finally:
        try:
            if config.WATCH_PID.read_text() == str(os.getpid()):
                config.WATCH_PID.unlink()
        except OSError:
            pass
