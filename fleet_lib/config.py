"""Load fleet.toml and define where state lives.

Two kinds of path. ROOT is where fleet's own files are (fleet_lib, worker/lane, deploy.py,
adapters, the default fleet.toml): a git checkout, or the copy the Claude Code plugin ships.
It is read-only as far as fleet is concerned. Everything that belongs to the user (state/:
keys, lanes, logs, known machines, the queue; and their fleet.toml) lives in a per-user home:

- FLEET_HOME, if set: $FLEET_HOME/fleet.toml and $FLEET_HOME/state. A FLEET_HOME that is a
  checkout (the old meaning) therefore keeps using that checkout's files.
- otherwise XDG: ${XDG_CONFIG_HOME:-~/.config}/fleet/fleet.toml and
  ${XDG_DATA_HOME:-~/.local/share}/fleet/state.
- a checkout that still has its own state/ while the per-user state doesn't exist yet keeps
  using the checkout (mode "checkout"); `fleet migrate-home` moves it.

FLEET_STATE and FLEET_CONFIG still override the state folder and the config file one by one.
Every path to user data comes from this module; nothing else joins ROOT with "state".
"""

from __future__ import annotations

import getpass
import os
import re
import shutil
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "fleet.toml"  # shipped; copied to the per-user home on first run


@dataclass(frozen=True)
class Home:
    config: Path  # fleet.toml
    state: Path  # state/
    mode: str  # "fleet_home", "user" (XDG) or "checkout" (legacy, not migrated yet)


def _xdg(var: str, default: str) -> Path:
    v = os.environ.get(var, "")
    return Path(v) if v and os.path.isabs(v) else Path.home() / default


def user_home() -> Home:
    """Where the per-user home is, ignoring the legacy checkout fallback (migrate-home's target)."""
    fh = os.environ.get("FLEET_HOME", "")
    if fh:
        h = Path(fh).expanduser()
        return Home(h / "fleet.toml", h / "state", "fleet_home")
    return Home(_xdg("XDG_CONFIG_HOME", ".config") / "fleet" / "fleet.toml",
                _xdg("XDG_DATA_HOME", ".local/share") / "fleet" / "state", "user")


def resolve(root: Path = ROOT) -> Home:
    """The home this run uses: user_home(), or the checkout's own state/ until it is migrated."""
    h = user_home()
    if h.mode == "user" and (root / "state").is_dir() and not h.state.exists():
        h = Home(root / "fleet.toml", root / "state", "checkout")
    if os.environ.get("FLEET_CONFIG"):
        h = Home(Path(os.environ["FLEET_CONFIG"]), h.state, h.mode)
    if os.environ.get("FLEET_STATE"):
        h = Home(h.config, Path(os.environ["FLEET_STATE"]), h.mode)
    return h


HOME = resolve()
CONFIG = HOME.config
STATE = HOME.state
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
DURATIONS = STATE / "durations"  # `fleet test`: what each test took last time, per repo
NOINDEX = ".noindex"  # Spotlight skips a folder with this ending; see decision `spotlight-skip`
COLLECT_CACHE = STATE / ("collect-cache" + NOINDEX)  # `fleet test`: each repo's collected test ids, by what they depend on
TEST_RUNS = STATE / "test-runs"  # `fleet test`: each run's merged junit, shard logs and summary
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


def remove_noindexed(path: Path) -> None:
    """Remove a folder fleet names with NOINDEX, and its copy under the name it had before (decision spotlight-skip)."""
    shutil.rmtree(path, ignore_errors=True)
    retire_old_name(path)


def retire_old_name(path: Path) -> None:
    """Remove the folder `path` was called before it took NOINDEX, if one is still on disk."""
    if path.name.endswith(NOINDEX):
        shutil.rmtree(path.with_name(path.name.removesuffix(NOINDEX)), ignore_errors=True)


@dataclass
class Secrets:
    """[secrets] in fleet.toml: where lanes get secrets. Only names live here, never values."""
    provider: str = ""  # "" (only ~/.fleet/secrets.env on each worker) or "doppler"
    project: str = ""  # Doppler project; leave empty with a service token (it is scoped already)
    config: str = ""  # Doppler config
    names: list[str] = field(default_factory=list)  # names every probe checks, so doctor can warn early


DEFAULT_LOAD_MAX_PER_CORE = 1.5  # [local] load_max_per_core; decision `load-threshold` replaces it once measured


def load_local(raw: dict | None) -> float:
    """[local] load_max_per_core in fleet.toml: load per core above which this Mac starts no more fleet work."""
    raw = dict(raw or {})
    unknown = sorted(set(raw) - {"load_max_per_core"})
    if unknown:
        raise ValueError(f"[local] in fleet.toml: unknown keys {', '.join(unknown)} (it takes load_max_per_core)")
    v = raw.get("load_max_per_core", DEFAULT_LOAD_MAX_PER_CORE)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0 or v != v or v == float("inf"):
        raise ValueError(f"[local] load_max_per_core must be a number above 0, not {v!r}")
    return float(v)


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
    slots: bool = True  # [lanes] slots: warm per-repo slots on workers instead of a fresh worktree per lane
    max_slots: int = 8  # [lanes] max_slots: at most this many slots per repo per worker
    test: dict = field(default_factory=dict)  # [test]: `fleet test` (runner, serial_markers, max_shards, min_shard_s)
    agent_allow_bypass: bool = False  # [agent] allow_bypass: agent roles may use bypassPermissions without each job saying so
    agent_models: list[str] = field(default_factory=list)  # [agent] models: model ids lanes may use (empty: agents.DEFAULT_MODELS)
    load_max_per_core: float = DEFAULT_LOAD_MAX_PER_CORE  # [local] load_max_per_core: the main Mac's busy line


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


def load_agent(raw: dict | None) -> tuple[bool, list[str]]:
    """[agent] in fleet.toml: the driver-wide bypass opt-in and the model ids lanes may use."""
    raw = dict(raw or {})
    unknown = sorted(set(raw) - {"allow_bypass", "models"})
    if unknown:
        raise ValueError(f"[agent] in fleet.toml: unknown keys {', '.join(unknown)} (it takes allow_bypass, models)")
    allow = raw.get("allow_bypass", False)
    if not isinstance(allow, bool):
        raise ValueError("[agent] allow_bypass must be true or false")
    models = raw.get("models", [])
    if not isinstance(models, list) or not all(isinstance(m, str) and re.match(r"^[A-Za-z0-9._\[\]:@/-]+$", m) for m in models):
        raise ValueError("[agent] models must be a list of model ids, e.g. [\"claude-sonnet-5-5\", \"sonnet\"]")
    return allow, list(dict.fromkeys(models))


def packages(section: dict) -> list[str]:
    """Package names from a [base], [roles.x] or [machines] entry. `brew` is the old key for `packages`."""
    return list(dict.fromkeys(list(section.get("packages", [])) + list(section.get("brew", []))))


def ensure_config() -> Path:
    """Copy the shipped fleet.toml to the per-user home the first time; return the config path."""
    if not CONFIG.exists() and HOME.mode != "checkout" and not os.environ.get("FLEET_CONFIG"):
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEFAULT_CONFIG, CONFIG)
        print(f"fleet: created {CONFIG} from the defaults; edit it to configure your fleet", file=sys.stderr)
    return CONFIG


def load_machines(raw: dict | None) -> dict[str, dict]:
    """[machines] in fleet.toml, with each claude_max_pct checked: a typo must not lift the limit."""
    out = dict(raw or {})
    for name, m in out.items():
        pct = m.get("claude_max_pct") if isinstance(m, dict) else None
        if pct is not None and (isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 <= pct <= 100):
            raise ValueError(f"[machines] {name}: claude_max_pct must be a number from 0 to 100, not {pct!r}")
    return out


def load_unwritten() -> Config:
    """The Config the next run reads, refused the same way, without creating fleet.toml: for read-only commands."""
    first_run = not CONFIG.exists() and HOME.mode != "checkout" and not os.environ.get("FLEET_CONFIG")
    return load(DEFAULT_CONFIG if first_run else CONFIG)


def load(path: Path | None = None) -> Config:
    raw = tomllib.loads(Path(path or os.environ.get("FLEET_CONFIG") or ensure_config()).read_text())
    agent_allow_bypass, agent_models = load_agent(raw.get("agent"))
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
        machines=load_machines(raw.get("machines")),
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
        slots=bool(lanes.get("slots", True)),
        max_slots=max(0, int(lanes.get("max_slots", 8))),
        test=dict(raw.get("test", {})),
        agent_allow_bypass=agent_allow_bypass,
        agent_models=agent_models,
        load_max_per_core=load_local(raw.get("local")),
    )
