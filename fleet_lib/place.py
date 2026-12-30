"""Placement: a pure function from (what the job needs, what each host has) to a host.

The model, or a person, writes the needs. This code picks the host. Every decision
comes with one line saying why, and every rejected host says why not.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from .config import check_secret_names

REJECT_KINDS = ("unreachable", "capacity", "misfit", "stale_probe")
LINK_POINTS = {"lan": 10, "direct": 5, "unknown": 3, "relay": 0}
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@+-]*$")


@dataclass
class Needs:
    ram_gb: float = 0
    cpus: int = 1  # CPU threads the job uses; placement counts them against the worker's hw threads
    arch: str = "any"  # any | x86_64 | arm64
    docker: bool = False
    tools: list[str] = field(default_factory=list)
    data: str = "light"  # light | heavy  (heavy never goes over a relayed link)
    est_min: float | None = None
    interactive: bool = False
    repo: str | None = None  # repo name, used to prefer hosts that already have it
    image: str | None = None  # run the lane command inside this Docker image; implies docker = true
    secrets: list[str] = field(default_factory=list)  # env var names the worker must provide over plain SSH
    scoped_secrets: bool = False  # set by fleet for agent lanes: the runner must give the lane only `secrets`
    uses_claude: bool = False  # set by fleet for jobs that start Claude: a worker's claude_max_pct applies

    @classmethod
    def from_dict(cls, d: dict | None) -> "Needs":
        d = dict(d or {})
        known = {k: d.pop(k) for k in list(d) if k in cls.__dataclass_fields__}
        if d:
            raise ValueError(f"unknown needs: {', '.join(sorted(d))}")
        n = cls(**known)
        if n.arch not in ("any", "x86_64", "arm64"):
            raise ValueError(f"needs.arch must be any, x86_64 or arm64, not {n.arch!r}")
        if isinstance(n.cpus, bool) or not isinstance(n.cpus, int) or n.cpus < 1:
            raise ValueError(f"needs.cpus must be a whole number of at least 1, not {n.cpus!r}")
        if n.data not in ("light", "heavy"):
            raise ValueError(f"needs.data must be light or heavy, not {n.data!r}")
        if n.image is not None:
            if not isinstance(n.image, str) or not IMAGE_RE.match(n.image):
                raise ValueError(f"needs.image must be a Docker image reference like python:3.12-slim, not {n.image!r}")
            n.docker = True
        n.secrets = check_secret_names(n.secrets, "needs.secrets")
        return n


# Claude Code's --permission-mode choices, from `claude --help` (2.1.348).
PERMISSION_MODES = ("acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan")
BYPASS_RE = re.compile(r"--(allow-)?dangerously-skip-permissions\b|\bbypassPermissions\b")
_NAME_RE = re.compile(r"^[A-Za-z0-9._+-]+$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9._\[\]:@/-]+$")
# Keys that become CLI flags. With a hand-written `command` they'd be silently ignored, so they're refused.
AGENT_FLAG_KEYS = ("permission_mode", "allowed_tools", "disallowed_tools", "max_turns", "max_budget_usd", "model")


@dataclass
class Agent:
    """The [agent] table: a headless agent lane whose permissions are committed in the job file.

    With no `command`, the lane command is built from these keys (see lanes.agent_command).
    """

    cli: str = "claude"
    permission_mode: str = "acceptEdits"
    allowed_tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    max_turns: int | None = None
    max_budget_usd: float | None = None
    model: str | None = None
    allow_bypass: bool = False
    role: str | None = None  # a role in the repo's .fleet/agents.toml (fleet_lib/agents.py)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Agent":
        if not isinstance(d, dict):
            raise ValueError("[agent] must be a table")
        d = dict(d)
        known = {k: d.pop(k) for k in list(d) if k in cls.__dataclass_fields__}
        if d:
            raise ValueError(f"unknown [agent] keys: {', '.join(sorted(d))}")
        a = cls(**known)
        if not isinstance(a.cli, str) or not _NAME_RE.match(a.cli):
            raise ValueError(f"agent.cli must be a command name on the worker's PATH, not {a.cli!r}")
        if a.permission_mode not in PERMISSION_MODES:
            raise ValueError(f"agent.permission_mode must be one of {', '.join(PERMISSION_MODES)}, not {a.permission_mode!r}")
        if not isinstance(a.allow_bypass, bool):
            raise ValueError("agent.allow_bypass must be true or false")
        for key in ("allowed_tools", "disallowed_tools"):
            v = getattr(a, key)
            if not isinstance(v, list) or not all(isinstance(t, str) and t.strip() and not t.startswith("-") and "\n" not in t for t in v):
                raise ValueError(f"agent.{key} must be a list of tool rules, e.g. [\"Edit\", \"Bash(make check)\"]")
        if a.max_turns is not None and (isinstance(a.max_turns, bool) or not isinstance(a.max_turns, int) or a.max_turns < 1):
            raise ValueError("agent.max_turns must be a whole number of at least 1")
        if a.max_budget_usd is not None and (isinstance(a.max_budget_usd, bool) or not isinstance(a.max_budget_usd, (int, float))
                                             or a.max_budget_usd <= 0):
            raise ValueError("agent.max_budget_usd must be a positive number")
        if a.model is not None and (not isinstance(a.model, str) or not _MODEL_RE.match(a.model)):
            raise ValueError(f"agent.model must be a model alias or name, not {a.model!r}")
        if a.role is not None and (not isinstance(a.role, str) or not _NAME_RE.match(a.role)):
            raise ValueError(f"agent.role must be a role name, e.g. \"implement\", not {a.role!r}")
        # bypassPermissions is decided with the repo's policy and fleet.toml: agents.apply.
        return a


@dataclass
class Decision:
    host: str | None  # a host name, "local", or None when nothing fits
    reason: str
    ranked: list[dict] = field(default_factory=list)
    rejected: dict[str, str] = field(default_factory=dict)
    rejected_kinds: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def docker_reason(view: dict) -> str:
    """Why the lane runner's write check says Docker is down, or "" when it gives no reason."""
    why = view.get("docker_why") or ""
    return "" if why == "write check pending" else why


def claude_reason(view: dict) -> tuple[str, str] | None:
    """Why this worker may start no Claude job under its claude_max_pct, as (reason, kind), or None.

    A limit that can't be read counts as reached. Over the limit is a misfit, not capacity: it may take days to
    reset, too long to keep a job waiting."""
    cap = view.get("claude_max_pct")
    if cap is None:
        return None
    u = view.get("claude_usage") or {}
    if u.get("pending"):
        return "Claude usage is being read", "capacity"
    if u.get("weekly") is None:
        why = u.get("why") or ("no reading" if u.get("asked") else "the lane runner can't read it; run `fleet up`")
        return f"Claude usage unknown ({why}), and this worker stops at {cap:g}%", "misfit"
    for key, label in (("weekly", "weekly"), ("session", "5-hour")):
        if u.get(key) is not None and u[key] >= cap:
            return f"Claude account at {u[key]:g}% of its {label} limit; this worker stops at {cap:g}%", "misfit"
    return None


def _reject(view: dict, needs: Needs, pending: int, cpu_used: int = 0,
            updating: frozenset[str] | set[str] = frozenset()) -> tuple[str, str] | None:
    """Why this worker can't take the job, as (reason, kind), or None. `capacity` means it would fit once
    something frees up (or a relayed link turns direct); `misfit` never will; the kinds are REJECT_KINDS."""
    if not view.get("provisioned"):
        return "not provisioned; run `fleet up`", "misfit"
    if not view.get("reachable"):
        return f"unreachable ({view.get('error', 'no answer')})", "unreachable"
    if not view.get("lane_runner"):
        return "lane runner missing; run `fleet up`", "misfit"
    if needs.arch != "any" and view.get("arch") != needs.arch:
        return f"arch is {view.get('arch')}, job needs {needs.arch}", "misfit"
    if not view.get("on_ac", True):
        return "on battery", "misfit"
    if needs.docker and not view.get("docker"):
        why = docker_reason(view)
        return (f"Docker down: {why}" if why else "OrbStack (Docker engine) isn't running"), "misfit"
    # In a container lane the tools come from the image, not the worker.
    missing = [] if needs.image else [t for t in needs.tools if not view.get("tools", {}).get(t)]
    if missing:
        return f"missing {', '.join(missing)}", "misfit"
    if needs.scoped_secrets and view.get("lane_features") is not None and "scoped-secrets" not in view["lane_features"]:
        return "lane runner predates scoped secrets for agent lanes; run `fleet up`", "misfit"
    if needs.uses_claude:
        no = claude_reason(view)
        if no:
            return no
    if needs.secrets:
        gap = secrets_gap(view, needs.secrets)
        if gap:
            return gap, ("stale_probe" if "not checked by the last probe" in gap else "misfit")
    capacity = view.get("lanes_capacity", 0)
    threads = view.get("cpus") or 0
    total_gb = view.get("mem_total_gb", 0)
    if capacity < 1:
        return f"no lanes (capacity {capacity})", "misfit"
    if threads and needs.cpus > threads:
        return f"{threads} CPU threads, job needs {needs.cpus}", "misfit"
    if needs.ram_gb and total_gb < needs.ram_gb:
        return f"{total_gb:.0f} GB in total, job needs {needs.ram_gb:g}", "misfit"
    if view.get("name") in updating:
        return "being updated", "capacity"
    free_lanes = capacity - view.get("lanes_running", 0) - pending
    if free_lanes < 1:
        return f"no free lanes ({view.get('lanes_running', 0)} running, {pending} starting, capacity {capacity})", "capacity"
    if threads:
        busy = cpu_busy(view, pending, cpu_used)
        if threads - busy < needs.cpus:
            return f"{max(0, threads - busy)} of {threads} CPU threads free, job needs {needs.cpus}", "capacity"
    free_gb = total_gb * view.get("mem_free_pct", 0) / 100
    if needs.ram_gb and free_gb < needs.ram_gb:
        return f"{free_gb:.0f} GB free, job needs {needs.ram_gb:g}", "capacity"
    if needs.data == "heavy" and view.get("link", {}).get("class") == "relay":
        return "relayed link; heavy-data jobs need a direct path", "capacity"
    return None


def secrets_gap(view: dict, names: list[str]) -> str | None:
    """Why this worker can't hand these secrets to a lane, or None. The probe reports names only, never values."""
    have = view.get("secrets") or {}
    missing = [s for s in names if s in have and not have[s]]
    if missing:
        return f"can't read secret {', '.join(missing)} over SSH (not in ~/.fleet/secrets.env" + (
            f" or {view['secrets_via']})" if view.get("secrets_via") else ")")
    unchecked = [s for s in names if s not in have]
    if unchecked:
        return f"secret {', '.join(unchecked)} not checked by the last probe; probe again with --fresh"
    return None


def cpu_busy(view: dict, pending: int, cpu_used: int = 0) -> int:
    """CPU threads taken on a worker: what this driver's lanes asked for, and at least one per running lane."""
    return max(cpu_used, view.get("lanes_running", 0) + pending)


def score(view: dict, needs: Needs, pending: int, cpu_used: int = 0) -> tuple[float, str]:
    cap = max(1, view.get("lanes_capacity", 1))
    free = cap - view.get("lanes_running", 0) - pending
    threads = view.get("cpus") or 0
    cpu_free = max(0, threads - cpu_busy(view, pending, cpu_used)) if threads else 0
    mem = view.get("mem_free_pct", 0) / 100
    warm = bool(needs.repo and needs.repo in view.get("repos", []))
    link = view.get("link", {}) or {}
    load = min(1.0, view.get("load1", 0) / max(1, view.get("cpus", 1)))
    speed = view.get("cpu_speed_limit", 100) / 100
    s = 40 * free / cap + 20 * mem + (15 if warm else 0) + LINK_POINTS.get(link.get("class", "unknown"), 3) + 10 * speed - 15 * load
    if threads:
        s += 10 * cpu_free / threads
    ms = f" {link['ms']:g}ms" if link.get("ms") is not None else ""
    why = (
        f"{free}/{cap} lanes free, " + (f"{cpu_free}/{threads} CPU threads free, " if threads else "")
        + f"{view.get('mem_free_pct', 0):.0f}% mem free, "
        f"{'repo warm, ' if warm else ''}{link.get('class', 'unknown')}{ms}, load {view.get('load1', 0):.1f}"
        + (f", CPU limited to {view.get('cpu_speed_limit'):.0f}%" if speed < 1 else "")
    )
    return round(s, 1), why


def place(needs: Needs, views: list[dict], pending: dict[str, int] | None = None, local_below_min: float = 3,
          cpu_used: dict[str, int] | None = None, updating: frozenset[str] | set[str] = frozenset()) -> Decision:
    """Pick a host. `pending` counts lanes started since the probe (it couldn't see them); `cpu_used`
    is the CPU threads this driver's active lanes asked for, per host (lanes.cpus_by_host);
    `updating` the workers under an update lock (lanes.updating_hosts).

    Ties go to the host with fewer lanes running or starting, so equal workers share parallel jobs."""
    pending = pending or {}
    cpu_used = cpu_used or {}
    if needs.interactive:
        return Decision("local", "interactive work stays on this machine")
    if needs.est_min is not None and needs.est_min < local_below_min:
        return Decision("local", f"estimated {needs.est_min:g} min; under {local_below_min:g} min the hand-off costs more than it saves")
    ranked, rejected, kinds = [], {}, {}
    for v in views:
        p, c = pending.get(v["name"], 0), cpu_used.get(v["name"], 0)
        no = _reject(v, needs, p, c, updating)
        if no:
            rejected[v["name"]], kinds[v["name"]] = no
            continue
        s, why = score(v, needs, p, c)
        ranked.append({"host": v["name"], "score": s, "why": why, "busy": v.get("lanes_running", 0) + p})
    ranked.sort(key=lambda r: (-r["score"], r["busy"], r["host"]))
    for r in ranked:
        del r["busy"]
    if not ranked:
        return Decision(None, "no host fits; run it here or wait", ranked, rejected, kinds)
    top = ranked[0]
    return Decision(top["host"], top["why"], ranked, rejected, kinds)


def outcome(d: Decision) -> tuple[str, str]:
    """What to do after nothing was placed: ("wait", why) when a worker would fit once something frees up
    (or once the probe is fresh), else ("here", why). Reads the kinds, never the reason text."""
    kinds = d.rejected_kinds
    if not d.rejected:
        return "here", "no workers set up"
    waits = [h for h, k in kinds.items() if k in ("capacity", "stale_probe")]
    if waits:
        capacity = [h for h in waits if kinds[h] == "capacity"] or waits
        return "wait", "; ".join(f"{h}: {d.rejected[h]}" for h in capacity[:3])
    if all(kinds.get(h) == "unreachable" for h in d.rejected):
        return "here", "no worker reachable"
    return "here", "no worker fits (" + "; ".join(f"{h}: {r}" for h, r in list(d.rejected.items())[:3]) + ")"
