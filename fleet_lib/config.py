"""Load fleet.toml and define where state lives."""

from __future__ import annotations

import getpass
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("FLEET_STATE", ROOT / "state"))
KEYS = STATE / "keys"
HOSTS = STATE / "hosts"
RETIRED = STATE / "retired"
LANES = STATE / "lanes"
KNOWN = STATE / "known.json"
TARGETS = STATE / "targets.json"
PROBE = STATE / "probe.json"
EVENTS = STATE / "events.jsonl"
WATCH_PID = STATE / "watch.pid"
ADMIN_KEY = KEYS / "admin"
LOGS = STATE / "logs"  # everything fleet-doctor reads lives here, on the driver
LANE_LOGS = LOGS / "lanes"
WORKER_LOGS = LOGS / "workers"
CMD_LOG = LOGS / "fleet.jsonl"
PROBE_HISTORY = LOGS / "probe.jsonl"
NOTIFY_LOG = LOGS / "notify.log"
WATCH_LOG = LOGS / "watch.log"
PLACEMENTS = LOGS / "placements.jsonl"
QUEUE = STATE / "queue"
DRIVER = "local"  # name the main Mac goes by on the board
LANE_BIN = ".fleet/bin/lane"  # relative to the worker's home; SSH commands start there

TOOL_RE = re.compile(r"^[A-Za-z0-9._+-]+$")
SECRET_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")  # an environment variable name
SCOPE_RE = re.compile(r"^[A-Za-z0-9._-]+$")  # a Doppler project or config name
SECRET_PROVIDERS = ("", "doppler")


@dataclass
class Secrets:
    """[secrets] in fleet.toml: where lanes get secrets. Only names live here, never values."""
    provider: str = ""  # "" (only ~/.fleet/secrets.env on each worker) or "doppler"
    project: str = ""  # Doppler project; leave empty with a service token (it is scoped already)
    config: str = ""  # Doppler config
    names: list[str] = field(default_factory=list)  # names every probe checks, so doctor can warn early


@dataclass
class Config:
    prefix: str
    ssh_user: str
    base_packages: list[str]
    laptop_casks: list[str]
    roles: dict[str, dict]
    reserve_gb: int
    per_lane_gb: int
    machines: dict[str, dict]
    lease_ttl_min: int = 15
    local_below_min: float = 3
    probe_max_age_s: int = 120
    watch_interval_s: int = 15
    tools: list[str] = field(default_factory=list)
    notify: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    auto_drain: bool = False
    repos: dict[str, dict] = field(default_factory=dict)
    package_manager: str = "auto"  # auto: MacPorts on Intel, Homebrew on Apple Silicon
    port_names: dict[str, str] = field(default_factory=dict)  # Homebrew name -> MacPorts name where they differ
    apps: dict[str, dict] = field(default_factory=dict)  # pinned app downloads for MacPorts Macs
    driver_name: str = ""  # what `fleet roles` calls the driver; default: this Mac's hostname
    lid_closed: bool | None = None  # [laptop] lid_closed: keep laptops awake with the lid shut
    secrets: Secrets = field(default_factory=Secrets)


def check_secret_names(names, where: str = "secrets") -> list[str]:
    names = list(names or [])
    bad = [n for n in names if not isinstance(n, str) or not SECRET_RE.match(n)]
    if bad:
        raise ValueError(f"{where}: not valid environment variable names: {', '.join(map(str, bad))}")
    return list(dict.fromkeys(names))


def load_secrets(raw: dict | None) -> Secrets:
    raw = dict(raw or {})
    provider = str(raw.get("provider", "") or "").lower()
    if provider not in SECRET_PROVIDERS:
        raise ValueError(f"[secrets] provider must be \"doppler\" or unset, not {provider!r}")
    scope = {k: str(raw.get(k, "") or "") for k in ("project", "config")}
    for k, v in scope.items():
        if v and not SCOPE_RE.match(v):
            raise ValueError(f"[secrets] {k} {v!r} has characters fleet won't pass to a shell")
    return Secrets(provider=provider, names=check_secret_names(raw.get("names"), "[secrets] names"), **scope)


def packages(section: dict) -> list[str]:
    """Package names from a [base], [roles.x] or [machines] entry. `brew` is the old key for `packages`."""
    return list(dict.fromkeys(list(section.get("packages", [])) + list(section.get("brew", []))))


def load(path: Path | None = None) -> Config:
    raw = tomllib.loads(Path(path or os.environ.get("FLEET_CONFIG") or ROOT / "fleet.toml").read_text())
    fleet = raw.get("fleet", {})
    lanes = raw.get("lanes", {})
    off = raw.get("offload", {})
    roles = raw.get("roles") or {"worker": {"casks": [], "packages": [], "lanes": True}}
    tools = [t for t in off.get("tools", ["claude", "codex", "docker", "uv"]) if TOOL_RE.match(t)]
    return Config(
        prefix=fleet.get("prefix", "fleet-").lower(),
        ssh_user=fleet.get("ssh_user") or getpass.getuser(),
        base_packages=packages(raw.get("base", {})),
        laptop_casks=list(raw.get("laptop", {}).get("casks", [])),
        lid_closed=raw.get("laptop", {}).get("lid_closed"),
        roles=roles,
        reserve_gb=int(lanes.get("reserve_gb", 8)),
        per_lane_gb=int(lanes.get("per_lane_gb", 4)),
        machines=dict(raw.get("machines", {})),
        lease_ttl_min=int(off.get("lease_ttl_min", 15)),
        local_below_min=float(off.get("local_below_min", 3)),
        probe_max_age_s=int(off.get("probe_max_age_s", 120)),
        watch_interval_s=int(off.get("watch_interval_s", 15)),
        tools=tools,
        notify=list(raw.get("notify", {}).get("commands", [])),
        agents=[a for a in raw.get("board", {}).get("agents", ["claude", "codex", "aider", "gemini", "opencode", "cursor-agent"])
                if TOOL_RE.match(a)],
        auto_drain=bool(raw.get("board", {}).get("auto_drain", False)),
        package_manager=str(fleet.get("package_manager", "auto")).lower(),
        port_names={str(k): str(v) for k, v in (raw.get("macports", {}).get("names") or {}).items()},
        apps={k: dict(v) for k, v in (raw.get("apps") or {}).items() if isinstance(v, dict)},
        repos=dict(raw.get("repos", {})),
        driver_name=str(fleet.get("driver", "")),
        secrets=load_secrets(raw.get("secrets")),
    )
