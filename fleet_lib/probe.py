"""Live capacity of each worker: one SSH round trip per host, no agent running on it."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import config, discover, logs, mesh, remote
from .specs import parse_kv

# Piped to `sh -s` on the worker. macOS first, Linux fallbacks so tests run anywhere.
PROBE_SCRIPT = r"""
L=.fleet/bin/lane
echo "ts=$(date +%s)"
echo "arch=$(uname -m)"
C=$(sysctl -n hw.logicalcpu 2>/dev/null); [ -n "$C" ] || C=$(getconf _NPROCESSORS_ONLN 2>/dev/null); echo "cpus=$C"
M=$(sysctl -n hw.memsize 2>/dev/null); [ -n "$M" ] || M=$(awk '/MemTotal/ {print $2*1024}' /proc/meminfo 2>/dev/null); echo "mem_bytes=$M"
F=$(memory_pressure -Q 2>/dev/null | awk -F': ' '/free percentage/ {gsub("%","",$2); print $2}')
[ -n "$F" ] || F=$(awk '/MemTotal/ {t=$2} /MemAvailable/ {a=$2} END {if (t) printf "%d", a*100/t}' /proc/meminfo 2>/dev/null)
echo "mem_free_pct=$F"
L1=$(sysctl -n vm.loadavg 2>/dev/null | awk '{print $2}'); [ -n "$L1" ] || L1=$(cut -d' ' -f1 /proc/loadavg 2>/dev/null); echo "load1=$L1"
if pmset -g ps 2>/dev/null | grep -q "Battery Power"; then echo on_ac=0; else echo on_ac=1; fi
S=$(pmset -g therm 2>/dev/null | awk -F'= ' '/CPU_Speed_Limit/ {print $2}'); echo "cpu_speed_limit=${S:-100}"
set -- $(df -k / | tail -n 1); echo "disk_free_kb=$4"
case " $("$L" features 2>/dev/null </dev/null) " in *" docker-check "*) "$L" docker-check 2>/dev/null </dev/null | grep '^docker' ;; *) if [ -S "$HOME/.orbstack/run/docker.sock" ] || [ -S /var/run/docker.sock ]; then echo docker=1; else echo docker=0; fi ;; esac
B=$(sysctl -n kern.boottime 2>/dev/null </dev/null | sed -n 's/^{ sec = \([0-9]*\),.*/\1/p'); [ -n "$B" ] || B=$(awk '/^btime/ {print $2}' /proc/stat 2>/dev/null </dev/null); echo "boot_ts=$B"
D="$HOME/.fleet/lanes"; IDS=; OK=1
if [ -d "$D" ]; then IDS=$(ls -1 "$D" 2>/dev/null </dev/null) || OK=0; fi
NOW=$(date +%s)
# A lane counts while its session is alive, whatever its state, and one `starting` for under 600 s without
# one: the lane runner's `lane_active`, which names a session with `+` for each dot in the id. No process per folder: a worker holds hundreds of finished ones.
# Read in the order a lane goes through, folder, status, session, so one that moves on meanwhile is seen at the
# next look. A new folder with no status yet is not judged: `lane_ids_new` leaves it to the driver to count.
NEW=" "; YOUNG=" "; N=0
for i in $IDS; do
  [ -e "$D/$i/status" ] || [ -z "$(find "$D/$i" -prune -mmin -10 2>/dev/null </dev/null)" ] || NEW="$NEW$i "
done
for f in $(grep -lx state=starting "$D"/*/status 2>/dev/null </dev/null); do
  i=${f%/status}; i=${i##*/}
  c=$(sed -n 's/^created_epoch=//p' "$f" 2>/dev/null </dev/null | head -n 1)
  case "$c" in ''|*[!0-9]*) ;; *) [ $((NOW - c)) -ge 600 ] || YOUNG="$YOUNG$i " ;; esac
done
# A `lane start` still at work holds its lane whatever the state: named by its process id, and its command line in case the id was reused.
for f in "$D"/*/start.pid; do
  [ -f "$f" ] || continue
  i=${f%/start.pid}; i=${i##*/}
  case "$(ps -ww -o command= -p "$(cat "$f" 2>/dev/null </dev/null)" 2>/dev/null </dev/null)" in *" start $i "*) YOUNG="$YOUNG$i " ;; esac
done
SL="
$(tmux list-sessions -F '#{session_name}' 2>/dev/null </dev/null | tr + .)
"
for i in $IDS; do
  case "$NEW" in *" $i "*) continue ;; esac
  case "$SL" in *"
lane-$i
"*) N=$((N + 1)); continue ;; esac
  case "$YOUNG" in *" $i "*) N=$((N + 1)) ;; esac
done
echo "lane_ids_new=$(printf '%s' "$NEW" | tr ' ' ,)"
echo "lane_ids_ok=$OK"; echo "lane_ids=$(printf '%s' "$IDS" | tr '\n' ,)"; echo "lanes_running=$N"
if [ -x "$L" ]; then echo "lane_runner=1"; echo "repos=$($L repos)"
  H=$( (shasum -a 256 "$L" 2>/dev/null || sha256sum "$L" 2>/dev/null) | cut -d' ' -f1); echo "lane_sha=$H"
  F=$("$L" features 2>/dev/null) || F=; echo "lane_features=$F"
else echo lane_runner=0; echo repos=; fi
for t in __TOOLS__; do if command -v "$t" >/dev/null 2>&1; then echo "tool_$t=1"; else echo "tool_$t=0"; fi; done
"""

# Appended when any secret names are to be checked. Prints which names the worker can provide
# to a lane over non-interactive SSH, and from where. Values are never printed or kept.
SECRETS_SCRIPT = r"""
for f in "$HOME/.fleet/env" "$HOME/.fleet/secrets.env"; do if [ -f "$f" ]; then . "$f" >/dev/null 2>&1; fi; done
SF="$HOME/.fleet/secrets.env"
if [ -f "$SF" ]; then echo "secrets_file_mode=$(stat -c %a "$SF" 2>/dev/null || stat -f %Lp "$SF" 2>/dev/null)"; else echo secrets_file_mode=; fi
DN=
if [ "__PROVIDER__" = doppler ]; then
  if ! command -v doppler >/dev/null 2>&1; then echo secrets_provider=missing
  elif DN=$(doppler secrets --only-names --json __DARGS__ 2>/dev/null); then DN=$(printf %s "$DN" | tr -d " \t\r\n"); echo secrets_provider=ok
  else DN=; echo secrets_provider=failed; fi
fi
for s in __SECRETS__; do
  eval "v=\${$s:-}"
  if [ -n "$v" ]; then echo "secret_$s=env"
  else case "$DN" in *"\"$s\":"*) echo "secret_$s=__PROVIDER__" ;; *) echo "secret_$s=" ;; esac; fi
done
v=; DN=
"""


def secrets_script(cfg: config.Config, names: list[str]) -> str:
    """The secrets part of the probe for these names. Names and scope are validated before they get here."""
    names = config.check_secret_names(names)
    if not names:
        return ""
    sec = cfg.secrets
    dargs = " ".join(f"--{k} {v}" for k, v in (("project", sec.project), ("config", sec.config)) if v)
    return (SECRETS_SCRIPT.replace("__PROVIDER__", sec.provider or "none")
            .replace("__DARGS__", dargs).replace("__SECRETS__", " ".join(names)))


# Appended for a worker with a claude_max_pct. An older lane runner prints no claude_ line.
CLAUDE_SCRIPT = """
"$L" claude-check 2>/dev/null </dev/null | grep '^claude_' || true
"""


def parse_claude(d: dict[str, str]) -> dict:
    """The worker's last reading of the Claude account's usage: percent used per limit, or why there is none."""
    def pct(key: str) -> float | None:
        try:
            v = float(d.get(key, ""))
        except ValueError:
            return None
        return v if v >= 0 else None  # NaN too

    return {"weekly": pct("claude_weekly_all"), "session": pct("claude_session"),
            "pending": d.get("claude_pending") == "1", "why": d.get("claude_why", ""),
            "asked": any(k.startswith("claude_") for k in d)}


def secret_names(cfg: config.Config, extra: list[str] | None = None) -> list[str]:
    """Names each probe checks: [secrets] names, the needs of every open queue item, and any extra."""
    from . import queue
    names = list(cfg.secrets.names)
    for p in queue.all_proposals(queue.OPEN):
        names += list(((p.get("job") or {}).get("needs") or {}).get("secrets") or [])
    names += list(extra or [])
    return [n for n in dict.fromkeys(names) if config.SECRET_RE.match(str(n))]


def parse_secrets(d: dict[str, str], cfg: config.Config | None = None) -> dict:
    """{"secrets": {NAME: "env" | "doppler" | ""}, ...} from parsed probe output. Only names and sources."""
    out: dict = {}
    names = {k[len("secret_"):]: v for k, v in d.items() if k.startswith("secret_")}
    if not names and "secrets_provider" not in d and "secrets_file_mode" not in d:
        return out
    out["secrets"] = names
    out["secrets_file_mode"] = d.get("secrets_file_mode", "")
    if "secrets_provider" in d:
        out["secrets_provider"] = d["secrets_provider"]
    if cfg is not None and cfg.secrets.provider:
        out["secrets_via"] = cfg.secrets.provider.capitalize()
    return out


def _f(v: str | None, default: float = 0.0) -> float:
    try:
        return float(v) if v not in (None, "") else default
    except ValueError:
        return default


def parse_probe(text: str, tools: list[str], cfg: config.Config | None = None) -> dict:
    d = parse_kv(text)
    return {**parse_secrets(d, cfg),
        "ts": int(_f(d.get("ts"), time.time())),
        "arch": d.get("arch", ""),
        "cpus": int(_f(d.get("cpus"), 1)) or 1,
        "mem_total_gb": round(_f(d.get("mem_bytes")) / 2**30, 1),
        "mem_free_pct": _f(d.get("mem_free_pct"), 0),
        "load1": _f(d.get("load1")),
        "on_ac": d.get("on_ac", "1") == "1",
        "cpu_speed_limit": _f(d.get("cpu_speed_limit"), 100),
        "disk_free_gb": int(_f(d.get("disk_free_kb")) // (1024 * 1024)),
        "docker": d.get("docker") == "1",
        "docker_why": d.get("docker_why", ""),
        "lane_runner": d.get("lane_runner") == "1",
        "lanes_running": int(_f(d.get("lanes_running"))),
        "boot_ts": int(_f(d.get("boot_ts"))) or None,
        "lane_ids": [i for i in (d.get("lane_ids") or "").split(",") if i],
        "lane_ids_new": [i for i in (d.get("lane_ids_new") or "").split(",") if i],  # listed, not counted either way
        "lane_ids_ok": d.get("lane_ids_ok", "1") == "1",
        "repos": [r for r in (d.get("repos") or "").split(",") if r],
        "lane_sha": d.get("lane_sha", ""),
        # None: an older probe that didn't ask; []: a runner from before `lane features`
        "lane_features": d["lane_features"].split() if "lane_features" in d else None,
        "tools": {t: d.get(f"tool_{t}") == "1" for t in tools},
    }


PRIVATE_V4 = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")]


def classify_ping(output: str) -> dict:
    """Read `tailscale ping` output: is the path the local network, direct over the internet, or relayed?"""
    ms = re.search(r"in ([\d.]+)\s*ms", output)
    latency = float(ms.group(1)) if ms else None
    if "via DERP" in output:
        return {"class": "relay", "ms": latency}
    via = re.search(r"via \[([0-9a-fA-F:.]+)\]:\d+", output) or re.search(r"via ([0-9.]+):\d+", output)
    if via:
        try:
            ip = ipaddress.ip_address(via.group(1))
            local = ip.version == 4 and any(ip in n for n in PRIVATE_V4)
            return {"class": "lan" if local else "direct", "ms": latency}
        except ValueError:
            pass
    return {"class": "unknown", "ms": latency}


def _tailscale() -> str | None:
    return shutil.which("tailscale") or (discover.APP_CLI if Path(discover.APP_CLI).exists() else None)


# Placement before `fleet exec` / `run --wait` probes with these: a worker that's off, or a driver
# with no network, costs a few seconds, not a minute. A dead SSH ControlMaster can't hang it either:
# the whole SSH call is bounded, not just the connect.
FAST = {"connect": 3, "script": 5, "ping": 1}
FULL = {"connect": 6, "script": 15, "ping": 3}


def link(ip: str, ping_s: int = 3) -> dict:
    exe = _tailscale()
    if not exe or remote._local():
        return {"class": "unknown", "ms": None}
    try:
        out = subprocess.run([exe, "ping", "-c", "1", "--timeout", f"{ping_s}s", ip], capture_output=True, text=True,
                             timeout=ping_s + 2)
        return classify_ping(out.stdout + out.stderr)
    except (subprocess.TimeoutExpired, OSError):
        return {"class": "unknown", "ms": None}


def _capacity(name: str) -> tuple[int, str | None]:
    p = config.HOSTS / f"{name}.json"
    if not p.exists():
        return 0, None
    h = json.loads(p.read_text())
    prof = h.get("profile") or {}
    return int(prof.get("lanes", 0)), prof.get("role")


def probe_host(name: str, cfg: config.Config, secrets: list[str] | None = None, fast: bool = False) -> dict:
    t = FAST if fast else FULL
    known = mesh.load_known().get(name, {})
    view: dict = {"name": name, "hostname": known.get("hostname"), "ip": known.get("ip")}
    cap, role = _capacity(name)
    view.update(lanes_capacity=cap, role=role, provisioned=role is not None)
    script = PROBE_SCRIPT.replace("__TOOLS__", " ".join(cfg.tools) or "true") + secrets_script(cfg, secrets or [])
    cap = cfg.machines.get(name, {}).get("claude_max_pct")
    if cap is not None:
        script += CLAUDE_SCRIPT
    from . import lanes
    with lanes.lock():
        view["_listed"] = lanes.listed_for_probe(name)  # leases this probe may judge; a later one is never judged
    driver_ts = time.time()
    try:
        res = remote.run_script(name, script, timeout=t["script"], connect_timeout=t["connect"])
        ok = res.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        ok, res = False, None
    view.update(driver_ts=driver_ts, rtt_s=round(time.time() - driver_ts, 3))
    if not ok:
        err = (res.stderr.decode(errors="replace").strip().splitlines() or ["timeout"])[-1] if res else "timeout"
        view.update(reachable=False, error=err, ts=int(time.time()))
        return view
    text = res.stdout.decode(errors="replace")
    view.update(reachable=True, **parse_probe(text, cfg.tools, cfg))
    if cap is not None:
        view.update(claude_max_pct=cap, claude_usage=parse_claude(parse_kv(text)))
    view["link"] = link(view["ip"], t["ping"]) if view.get("ip") else {"class": "unknown", "ms": None}
    return view


def probe_all(cfg: config.Config, names: list[str] | None = None, secrets: list[str] | None = None,
              fast: bool = False) -> list[dict]:
    from . import local, queue  # local imports keep probe usable on its own
    names = names or sorted(mesh.load_known())
    wanted = secret_names(cfg, secrets)
    views = remote.parallel(lambda n: probe_host(n, cfg, wanted, fast), names, workers=16)
    driver = local.probe_driver(cfg)
    listed = {v["name"]: v.pop("_listed", []) for v in views}
    config.PROBE.parent.mkdir(parents=True, exist_ok=True)
    tmp = config.PROBE.with_name(f".probe.{os.getpid()}.tmp")  # parallel `fleet exec`s may probe at once
    tmp.write_text(json.dumps({"ts": int(time.time()), "hosts": views, "driver": driver}, indent=2) + "\n")
    tmp.replace(config.PROBE)
    from . import lanes
    for v in views:
        lanes.reconcile_probe(cfg, v, listed.get(v["name"], []))
    logs.probe(views, driver, queue.waiting_by_repo())
    return views


def cached_ts() -> int | None:
    if not config.PROBE.exists():
        return None
    return json.loads(config.PROBE.read_text()).get("ts")


def cached_driver() -> dict | None:
    if not config.PROBE.exists():
        return None
    return json.loads(config.PROBE.read_text()).get("driver")


def mark_unreachable(name: str, error: str) -> None:
    """A hand-off just failed to reach `name`: say so in the cached probe, so the next placement
    doesn't pick it again and wait out another SSH timeout."""
    if not config.PROBE.exists():
        return
    try:
        data = json.loads(config.PROBE.read_text())
    except ValueError:
        return
    hit = False
    for v in data.get("hosts", []):
        if v.get("name") == name and v.get("reachable"):
            v.update(reachable=False, error=error[:200])
            hit = True
    if hit:
        tmp = config.PROBE.with_name(f".probe.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        tmp.replace(config.PROBE)


def cached(cfg: config.Config, max_age: int | None = None) -> list[dict] | None:
    if not config.PROBE.exists():
        return None
    data = json.loads(config.PROBE.read_text())
    if time.time() - data.get("ts", 0) > (cfg.probe_max_age_s if max_age is None else max_age):
        return None
    return data["hosts"]
