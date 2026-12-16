"""Read a Mac's specs and turn them into a provisioning profile."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from .config import Config, packages

# Runs on the target through sh. No single quotes: pyinfra wraps fact commands in them.
SPEC_SCRIPT = """\
echo "arch=$(uname -m)"
echo "model=$(sysctl -n hw.model 2>/dev/null)"
echo "cpu=$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
echo "cores=$(sysctl -n hw.physicalcpu 2>/dev/null)"
echo "threads=$(sysctl -n hw.logicalcpu 2>/dev/null)"
echo "mem_bytes=$(sysctl -n hw.memsize 2>/dev/null)"
echo "macos=$(sw_vers -productVersion 2>/dev/null)"
set -- $(df -k / | tail -n 1)
echo "disk_free_kb=$4"
if pmset -g batt 2>/dev/null | grep -q InternalBattery; then echo laptop=1; else echo laptop=0; fi
echo "filevault=$(fdesetup status 2>/dev/null | head -n 1)"
echo "user=$(id -un)"
echo "home=$HOME"
for b in brew docker; do if command -v $b >/dev/null 2>&1; then echo has_$b=1; else echo has_$b=0; fi; done
P=$(command -v port 2>/dev/null || echo /opt/local/bin/port)
if [ -x "$P" ]; then echo has_port=1; echo "port=$P"; else echo has_port=0; fi
"""

# Uploaded to ~/.fleet/env and sourced from ~/.zshenv, so non-interactive SSH
# (pyinfra, docker contexts) finds Homebrew or MacPorts, and OrbStack. bootstrap.sh writes the same file.
# Later entries win: MacPorts (/opt/local) beats a leftover Intel Homebrew in /usr/local.
ENV_FILE = """\
# Managed by fleet. Puts Homebrew or MacPorts, and OrbStack, on PATH for every shell, including non-interactive SSH.
for d in /opt/homebrew/bin /usr/local/bin /opt/local/sbin /opt/local/bin "$HOME/.orbstack/bin" "$HOME/.local/bin" "$HOME/.fleet/bin"; do
  case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$d:$PATH" ;; esac
done
export PATH
"""

# If Docker isn't answering, nudge OrbStack to start (works once it has been opened by hand).
HEALTH_SCRIPT = (
    'if v=$(docker info --format "{{.ServerVersion}}" 2>/dev/null); then echo "docker=$v"; '
    "else open -ga OrbStack 2>/dev/null; echo docker=none; fi; "
    'echo "uptime=$(uptime | sed -e "s/.*up //" -e "s/,.*//")"'
)


@dataclass
class Specs:
    arch: str
    model: str
    cpu: str
    cores: int
    threads: int
    ram_gb: int
    macos: str
    disk_free_gb: int
    laptop: bool
    filevault: bool
    user: str
    home: str
    has_brew: bool
    has_docker: bool
    has_port: bool = False
    port: str = "/opt/local/bin/port"


@dataclass
class Profile:
    role: str
    lanes: int
    packages: list[str]
    casks: list[str]
    pmset: str
    x86: bool
    pm: str = "brew"  # brew or macports
    pmset_more: list[str] = field(default_factory=list)  # further `pmset` runs, e.g. disablesleep
    warnings: list[str] = field(default_factory=list)
    manual: list[str] = field(default_factory=list)
    setup: list[dict] = field(default_factory=list)  # per-repo .fleet/worker-setup.sh results (fleet_lib/worker_setup.py)


def _int(v: str | None) -> int:
    try:
        return int((v or "").strip())
    except ValueError:
        return 0


def parse_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            out[k.strip()] = v.strip()
    return out


def parse(text: str) -> Specs:
    d = parse_kv(text)
    return Specs(
        arch=d.get("arch", ""),
        model=d.get("model", ""),
        cpu=d.get("cpu", "").replace("(R)", "").replace("(TM)", "").replace(" CPU", ""),
        cores=_int(d.get("cores")),
        threads=_int(d.get("threads")),
        ram_gb=round(_int(d.get("mem_bytes")) / 2**30),
        macos=d.get("macos", ""),
        disk_free_gb=_int(d.get("disk_free_kb")) // (1024 * 1024),
        laptop=d.get("laptop") == "1",
        filevault="is On" in d.get("filevault", ""),
        user=d.get("user", ""),
        home=d.get("home", ""),
        has_brew=d.get("has_brew") == "1",
        has_docker=d.get("has_docker") == "1",
        has_port=d.get("has_port") == "1",
        port=d.get("port") or "/opt/local/bin/port",
    )


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


PKG_RE = re.compile(r"^[A-Za-z0-9._+@-]+$")


def package_manager(s: Specs, cfg: Config, name: str = "") -> str:
    """MacPorts on Intel (Homebrew is Tier 3 there since Sept 2026), Homebrew on Apple Silicon."""
    choice = str(cfg.machines.get(name, {}).get("package_manager") or cfg.package_manager or "auto").lower()
    if choice in ("brew", "homebrew"):
        return "brew"
    if choice == "macports":
        return "macports"
    return "macports" if s.arch == "x86_64" else "brew"


def port_names(pkgs: list[str], cfg: Config) -> list[str]:
    return _dedupe([cfg.port_names.get(x, x) for x in pkgs])


def build_profile(name: str, s: Specs, cfg: Config) -> Profile:
    over = cfg.machines.get(name, {})
    role = over.get("role", "worker")
    if role not in cfg.roles:
        raise ValueError(f"{name}: role '{role}' is not defined under [roles] in fleet.toml")
    r = cfg.roles[role]

    if "lanes" in over:
        lanes = int(over["lanes"])
    elif r.get("lanes", True):
        lanes = max(0, (s.ram_gb - cfg.reserve_gb) // cfg.per_lane_gb)
    else:
        lanes = 0

    casks = list(r.get("casks", []))
    if s.laptop:
        casks += cfg.laptop_casks
    casks += over.get("casks", [])

    if s.laptop:
        # Laptops: settings apply on charger only; battery behaviour stays stock.
        pmset = "-c sleep 0 disksleep 0 displaysleep 5"
    else:
        pmset = "-a sleep 0 disksleep 0 displaysleep 5 autorestart 1 womp 1"

    p = Profile(
        role=role,
        lanes=lanes,
        packages=_dedupe(cfg.base_packages + packages(r) + packages(over)),
        casks=_dedupe(casks),
        pmset=pmset,
        x86=s.arch == "x86_64",
        pm=package_manager(s, cfg, name),
    )
    if p.pm == "macports":
        p.packages = port_names(p.packages, cfg)

    # A laptop standing with its lid shut sleeps whatever `sleep 0` says, unless sleep is disabled outright.
    # Per machine `lid_closed` wins over [laptop] lid_closed; unset leaves the Mac's setting alone.
    lid = over.get("lid_closed", cfg.lid_closed)
    if s.laptop and lid is not None:
        p.pmset_more.append(f"-a disablesleep {1 if lid else 0}")
        if lid:
            p.warnings.append(
                "Lid closed: sleep is disabled on this Mac, on battery too. Keep it on its charger and "
                "give it air; a shut i9 laptop runs hot under load."
            )

    if s.filevault:
        p.warnings.append(
            "FileVault is on: after a reboot this Mac waits at the unlock screen and nothing runs "
            "until someone types the password. For planned reboots use `sudo fdesetup authrestart`."
        )
    if s.disk_free_gb and s.disk_free_gb < 40:
        p.warnings.append(f"Only {s.disk_free_gb} GB free on the startup disk.")
    if r.get("lanes", True) and lanes == 0 and "lanes" not in over:
        p.warnings.append(f"{s.ram_gb} GB RAM leaves no room for lanes after the {cfg.reserve_gb} GB reserve.")
    if s.laptop and "aldente" in p.casks:
        p.manual.append("Open AlDente once, approve its helper, and set the charge limit to 60%.")
    return p


def to_dict(obj) -> dict:
    return asdict(obj)
