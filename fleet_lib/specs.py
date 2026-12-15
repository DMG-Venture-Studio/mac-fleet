"""Read a Mac's specs and turn them into a provisioning profile."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .config import Config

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
"""

# Uploaded to ~/.fleet/env and sourced from ~/.zshenv, so non-interactive SSH
# (pyinfra, docker contexts) finds Homebrew and OrbStack. bootstrap.sh writes the same file.
ENV_FILE = """\
# Managed by fleet. Puts Homebrew and OrbStack on PATH for every shell, including non-interactive SSH.
for d in /opt/homebrew/bin /usr/local/bin "$HOME/.orbstack/bin" "$HOME/.local/bin" "$HOME/.fleet/bin"; do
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


@dataclass
class Profile:
    role: str
    lanes: int
    brew: list[str]
    casks: list[str]
    pmset: str
    x86: bool
    warnings: list[str] = field(default_factory=list)
    manual: list[str] = field(default_factory=list)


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
    )


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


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
        brew=_dedupe(cfg.base_brew + list(r.get("brew", [])) + list(over.get("brew", []))),
        casks=_dedupe(casks),
        pmset=pmset,
        x86=s.arch == "x86_64",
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
