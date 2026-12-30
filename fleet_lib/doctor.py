"""fleet doctor: deterministic checks over the driver, each worker, and the local logs.

Every finding has a severity, the evidence, and a fix. Doctor never changes anything
(`--fix` and `--pin` are fleet_lib/fix.py); it tells you (or an agent) what to run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import config, discover, lanes, logs, mesh, pins, place, probe, queue, remote, versions
from . import specs as sp
from . import worker_setup as ws

SEVERITY = {"error": 0, "warn": 1, "info": 2}
AUTH_RE = re.compile(
    r"not logged in|please run /login|invalid api key|authentication (failed|error)|unauthorized|\b401\b|"
    r"keychain|oauth token|credentials? (not found|expired)",
    re.I,
)

WORKER_SNAPSHOT = r"""
L=.fleet/bin/lane
echo "## host"; hostname; sw_vers 2>/dev/null; uptime
echo "## disk"; df -h / | tail -n 1
echo "## power"; pmset -g batt 2>/dev/null | head -n 2; pmset -g therm 2>/dev/null | grep -i limit
echo "## lane runner"; ls -l "$L" 2>&1; (shasum -a 256 "$L" 2>/dev/null || sha256sum "$L" 2>/dev/null)
echo "## lanes"; [ -x "$L" ] && "$L" status
echo "## slots"; ls -l .fleet/slots/*/ 2>/dev/null
echo "## tmux"; tmux ls 2>&1
echo "## git identity"; git config --global user.name; git config --global user.email
echo "## tools"; for t in claude codex docker uv git tmux; do printf "%s: " "$t"; command -v "$t" >/dev/null 2>&1 && ("$t" --version 2>/dev/null | head -n 1) || echo missing; done
echo "## recent failed lanes"
for d in .fleet/lanes/*/; do [ -f "$d/status" ] || continue
  if grep -q "^state=failed" "$d/status"; then echo "--- $(basename "$d")"; tail -n 20 "$d/log" 2>/dev/null; fi
done 2>/dev/null | tail -n 120
"""


@dataclass
class Finding:
    severity: str  # error | warn | info
    area: str  # driver | host | lanes | notify
    check: str
    detail: str
    fix: str = ""
    host: str | None = None
    step: str | None = None  # a hands-on step `fleet update` can walk the user through (update.STEPS)


def _iso_to_ts(s: str) -> float:
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return 0


def check_driver(cfg: config.Config) -> list[Finding]:
    out: list[Finding] = []
    ts = probe._tailscale()
    if not ts:
        out.append(Finding("error", "driver", "tailscale", "Tailscale CLI not found on this Mac",
                           "Install Tailscale and log in; fleet finds workers through it"))
    elif not remote._local():
        try:
            st = discover.tailscale_status()
            if st.get("BackendState") not in (None, "Running"):
                out.append(Finding("error", "driver", "tailscale", f"Tailscale is {st.get('BackendState')}",
                                   "Open Tailscale and connect"))
        except (subprocess.CalledProcessError, ValueError, SystemExit) as e:
            out.append(Finding("error", "driver", "tailscale", f"`tailscale status` failed: {e}", "Open Tailscale and log in"))
    if not config.ADMIN_KEY.exists():
        out.append(Finding("warn", "driver", "admin key", "No admin key yet", "Run `fleet init`, then `fleet up`"))
    elif stat.S_IMODE(config.ADMIN_KEY.stat().st_mode) & 0o077:
        out.append(Finding("error", "driver", "admin key", f"{config.ADMIN_KEY} is readable by other users",
                           f"chmod 600 {config.ADMIN_KEY}"))
    if config.HOME.mode == "checkout":
        out.append(Finding("info", "driver", "fleet home", f"state and fleet.toml are still in the checkout ({config.STATE.parent}); "
                           "the plugin's fleet won't see them without it",
                           "`fleet migrate-home --dry-run`, then `fleet migrate-home`"))
    if (config.ROOT / ".git").exists() and config.ROOT in config.STATE.resolve().parents:
        rel = config.ADMIN_KEY.resolve().relative_to(config.ROOT)
        ignored = subprocess.run(["git", "-C", str(config.ROOT), "check-ignore", "-q", str(rel)]).returncode == 0
        if not ignored:
            out.append(Finding("error", "driver", "state ignored by git", "state/ is not gitignored; private keys could be committed",
                               "Add `state/` to .gitignore"))
    ssh_cfg = Path(os.environ.get("FLEET_SSH_DIR", Path.home() / ".ssh")) / "config"
    if mesh.load_known() and (not ssh_cfg.exists() or mesh.INCLUDE not in ssh_cfg.read_text()):
        out.append(Finding("warn", "driver", "ssh config", "~/.ssh/config doesn't include ~/.ssh/config.d/*",
                           "Run `fleet up`; it adds the Include line"))
    hosts = [json.loads(p.read_text()) for p in config.HOSTS.glob("*.json")] if config.HOSTS.exists() else []
    if any("orbstack" in (h.get("profile") or {}).get("casks", []) for h in hosts) and not shutil.which("docker"):
        out.append(Finding("info", "driver", "docker cli", "No docker CLI here, so no Docker contexts for workers",
                           "Install OrbStack here (it includes the docker CLI) or `brew install docker`, then `fleet up`"))
    return out


def check_notify(cfg: config.Config, since: float) -> list[Finding]:
    out: list[Finding] = []
    for cmd in cfg.notify:
        exe = cmd.split()[0]
        path = exe if os.path.isabs(exe) else str(config.ROOT / exe)
        if not os.access(path, os.X_OK) and not shutil.which(exe):
            out.append(Finding("warn", "notify", "notifier", f"{cmd} isn't executable", f"chmod +x {path} or remove it from [notify]"))
    if config.NOTIFY_LOG.exists():
        recent = [line for line in config.NOTIFY_LOG.read_text().splitlines()[-200:] if _iso_to_ts(line.split(" ")[0]) >= since]
        if recent:
            out.append(Finding("warn", "notify", "notifier errors", f"{len(recent)} failed notifier call(s); last: {recent[-1][:200]}",
                               f"See {config.NOTIFY_LOG}"))
    cmux_log = config.LOGS / "cmux.log"
    if cmux_log.exists():
        fails = [line for line in cmux_log.read_text().splitlines()[-300:] if " rc=" in line and " rc=0 " not in line]
        if fails:
            out.append(Finding("warn", "notify", "cmux calls failing", f"{len(fails)} recent cmux call(s) failed; last: {fails[-1][:200]}",
                               "Run `adapters/cmux/fleet-cmux doctor` to see which calls your cmux version supports"))
    return out


def check_hosts(cfg: config.Config, views: list[dict], since: float) -> list[Finding]:
    out: list[Finding] = []
    history = logs.read_jsonl(config.PROBE_HISTORY, since)
    for v in views:
        n = v["name"]

        def add(sev: str, check: str, detail: str, fix: str = "") -> None:
            out.append(Finding(sev, "host", check, detail, fix, n))

        if not v.get("provisioned"):
            add("warn", "provisioned", "Known on the tailnet but never provisioned", f"fleet up --only {n}")
        if not v.get("reachable"):
            add("error", "reachable", f"Can't reach it: {v.get('error', 'no answer')}",
                "Wake the Mac, check it's on Tailscale (`tailscale status`), and that Remote Login is on")
            continue
        if not v.get("lane_runner"):
            add("warn", "lane runner", "Lane runner isn't installed", f"fleet up --only {n}")
        if not v.get("on_ac", True):
            add("warn", "power", "On battery; placement skips it", "Plug it in")
        if v.get("cpu_speed_limit", 100) < 100:
            add("warn", "thermal", f"CPU limited to {v['cpu_speed_limit']:.0f}% (thermal throttling)",
                "Give it airflow or a stand; lanes will run slower here")
        if v.get("disk_free_gb", 999) < 20:
            add("warn", "disk", f"{v['disk_free_gb']} GB free", "Clear space; worktrees and Docker images need room")
        if v.get("mem_free_pct", 100) < 10:
            add("warn", "memory", f"{v['mem_free_pct']:.0f}% memory free", "Check running lanes and containers")
        prof_casks = []
        hp = config.HOSTS / f"{n}.json"
        if hp.exists():
            h = json.loads(hp.read_text())
            prof = h.get("profile") or {}
            prof_casks = prof.get("casks", [])
            if h.get("error"):
                add("error", "provisioning", h["error"], "Fix that, then `fleet up`")
            for w in prof.get("warnings", []):
                add("info", "provisioning", w)
            for m in prof.get("manual", []):
                add("info", "manual step", m)
            for r in prof.get("setup", []):
                if r.get("ok"):
                    continue
                if r.get("error"):
                    add("warn", "worker setup", f"{r['repo']}: not run: {r['error']}", f"Fix that, then `fleet up --only {n}`")
                else:
                    last = (r.get("output") or [""])[-1][:160]
                    add("warn", "worker setup", f"{r['repo']}'s {ws.SCRIPT} failed (exit {r.get('rc')})" + (f": {last}" if last else ""),
                        f"Read {r.get('log')}, fix the script in {r['repo']}, commit it, then `fleet up --only {n}`")
        why = place.docker_reason(v)
        if not v.get("docker") and why:
            add("warn", "docker", f"Docker down: {why}",
                "Open OrbStack once on that Mac, or fix its Docker context. A repository whose tests dial Docker should "
                "declare `test_needs = {docker = true}` ([repos.<name>] in fleet.toml), or a shard can still land here")
        elif "orbstack" in prof_casks and not v.get("docker"):
            add("warn", "docker", "OrbStack is installed but not running, so there's no Docker engine", "Open OrbStack once on that Mac")
        no = place.claude_reason(v)
        if no and no[1] == "misfit":
            add("warn", "claude limit", no[0], "Claude jobs go elsewhere until it resets or can be read; other work still runs here")
        if (v.get("link") or {}).get("class") == "relay":
            add("info", "link", "Traffic is relayed through Tailscale's servers, not direct",
                "Put it on the same network or check the firewall; heavy-data jobs won't be placed here")
        missing = [t for t, ok in (v.get("tools") or {}).items() if not ok]
        if missing:
            add("info", "tools", f"Not installed: {', '.join(missing)}", "Jobs that need these won't be placed here")
        flips = 0
        prev = None
        for row in history:
            hv = next((x for x in row.get("hosts", []) if x.get("name") == n), None)
            if hv is None:
                continue
            if prev is not None and hv.get("reachable") != prev:
                flips += 1
            prev = hv.get("reachable")
        if flips >= 3:
            add("warn", "flapping", f"Went up and down {flips} times in the probe history", "Check sleep settings and Wi-Fi vs Ethernet")
    return out


def check_lanes(cfg: config.Config, since: float) -> list[Finding]:
    out: list[Finding] = []
    leases = lanes.all_leases()
    now = time.time()
    active = [x for x in leases if x["state"] in lanes.ACTIVE]
    if active and not lanes.watcher_alive():
        out.append(Finding("warn", "lanes", "watcher", f"{len(active)} active lane(s) but no watcher; events won't fire",
                           "Run `fleet lanes` (or `fleet watch`) to reconcile"))
    for x in active:
        if x["state"] == "starting" and now - x["created_ts"] > 300:
            out.append(Finding("warn", "lanes", "stuck starting", f"Lane {x['id']} has been starting for {int((now - x['created_ts']) / 60)} min",
                               f"fleet logs {x['id']}; fleet stop {x['id']} if it's wedged", x["host"]))
    per_host: dict[str, dict[str, int]] = {}
    for x in leases:
        if x["created_ts"] < since:
            continue
        s = x.get("outcome") or x["state"]
        per_host.setdefault(x["host"], {}).setdefault(s, 0)
        per_host[x["host"]][s] += 1
        log = config.LANE_LOGS / f"{x['id']}.log"
        if s == "failed" and log.exists():
            m = AUTH_RE.search(log.read_text()[-20000:])
            if m:
                out.append(Finding("error", "lanes", "harness auth", f"Lane {x['id']} failed with “{m.group(0)}”",
                                   "Log the agent CLI in on that Mac (run it there once, then /login or set its API key)", x["host"]))
        if s == "failed" and x.get("started") and x.get("ended"):
            dur = _iso_to_ts(x["ended"]) - _iso_to_ts(x["started"])
            if 0 <= dur < 20:
                out.append(Finding("info", "lanes", "fast failure", f"Lane {x['id']} failed after {dur:.0f}s (rc={x.get('rc')})",
                                   f"fleet logs {x['id']}: usually a missing tool, auth, or a bad command", x["host"]))
    for host, counts in per_host.items():
        failed, lost = counts.get("failed", 0), counts.get("lost", 0)
        total = sum(counts.values())
        if failed >= 2 and failed / total > 0.5:
            out.append(Finding("warn", "lanes", "failure rate", f"{failed} of {total} lanes failed here in the window",
                               "Read the lane logs in state/logs/lanes/", host))
        if lost:
            out.append(Finding("warn", "lanes", "lost lanes", f"{lost} lane(s) lost here in the window",
                               "The Mac slept, rebooted or dropped off; check pmset and FileVault", host))
    waiting = [x for x in leases if x["state"] in ("done", "failed") and now - x["created_ts"] > 3 * 86400]
    if waiting:
        out.append(Finding("info", "lanes", "uncollected", f"{len(waiting)} finished lane(s) older than 3 days not collected",
                           "fleet collect <id> --clean"))
    return out


def check_engines(cfg: config.Config, views: list[dict]) -> list[Finding]:
    """Docker Desktop vs OrbStack on this Mac and every reachable worker."""
    from . import engines
    out: list[Finding] = []
    hosts = [config.DRIVER] + [v["name"] for v in views if v.get("reachable")]
    for s in remote.parallel(engines.status, hosts):
        if not s.get("reachable"):
            continue
        h = s["host"]
        flag = f" --host {h}" if h != config.DRIVER else ""
        phase = s.get("phase")
        state = engines.load(h)
        if s["verdict"] == "both engines running":
            fix = (f"fleet engines retire{flag}" if phase == "migrated"
                   else f"fleet engines plan{flag}, then each repo hands off, then `fleet engines migrate{flag}`")
            out.append(Finding("warn", "engines", "two docker engines", "Docker Desktop and OrbStack are both running; "
                               "they split containers and memory between them", fix, h))
        elif s["verdict"] == "docker desktop only":
            out.append(Finding("info", "engines", "docker desktop", "Still on Docker Desktop",
                               f"Install OrbStack, then `fleet engines plan{flag}`", h))
        if s["orbstack"]["running"] and s.get("context") == engines.DESKTOP_CTX:
            out.append(Finding("warn", "engines", "docker context", "docker commands still go to Docker Desktop (context desktop-linux)",
                               "docker context use orbstack" + (f" (on {h})" if h != config.DRIVER else ""), h))
        pending = [v.get("repo") or k for k, v in state.get("stacks", {}).items() if v["status"] == "pending"]
        if state.get("phase") in ("handoff", "ready") and pending:
            out.append(Finding("info", "engines", "migration waiting", f"Waiting on handoff from {', '.join(pending)}",
                               "In each of those repos: `fleet engines handoff <repo>` at a safe point", h))
        unresumed = [v.get("repo") or k for k, v in state.get("stacks", {}).items()
                     if state.get("phase") == "migrated" and v.get("was_running") and v["status"] != "resumed"]
        if unresumed:
            out.append(Finding("info", "engines", "resume on orbstack", f"Not restarted on OrbStack yet: {', '.join(unresumed)}",
                               "In each of those repos: `fleet engines resume <repo>`", h))
    return out


# Is Claude Code signed in on a worker, as a lane sees it (same login shell, over plain SSH)?
# Only one word per fact comes back: `claude auth status` output stays on the worker, and no
# token or credential file is ever read or printed. Env vars are tested for being set, not echoed.
AGENT_AUTH_SCRIPT = r"""
sh=/bin/zsh; [ -x "$sh" ] || sh=/bin/bash
"$sh" -lc '
if ! command -v claude >/dev/null 2>&1; then echo claude=missing; exit 0; fi
echo claude=present
out=$(claude auth status --json </dev/null 2>/dev/null); echo "status_rc=$?"
case "$out" in
  *\"loggedIn\":\ true*|*\"loggedIn\":true*) echo logged_in=true ;;
  *\"loggedIn\":\ false*|*\"loggedIn\":false*) echo logged_in=false ;;
  *) echo logged_in=unknown ;;
esac
[ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] && echo env_oauth_token=1
[ -n "${ANTHROPIC_API_KEY:-}" ] && echo env_api_key=1
[ -e "$HOME/.claude/.credentials.json" ] && echo cred_file=1
true'
"""

AGENT_AUTH_FIX = (
    "Run `fleet update` in a terminal on the driver; it walks you through it. By hand, without anyone at the worker: "
    "`ssh -t {h} claude` and type /login, then open the link it prints "
    "in your browser here. If it still says signed out over SSH (the login Keychain is locked in SSH sessions), "
    "run `ssh -t {h} claude setup-token` and give lanes the token as CLAUDE_CODE_OAUTH_TOKEN in ~/.fleet/secrets.env on {h}: "
    "`ssh {h} 'umask 077; cat >> ~/.fleet/secrets.env'`, paste `export CLAUDE_CODE_OAUTH_TOKEN=...`, then Ctrl-D "
    "(the same route as every other lane secret; see the README, How do lanes get secrets?)"
)


def parse_agent_auth(text: str) -> dict:
    from .specs import parse_kv
    d = parse_kv(text)
    return {
        "claude": d.get("claude", "unknown"),
        "logged_in": d.get("logged_in", "unknown"),
        "status_rc": d.get("status_rc"),
        "env_token": d.get("env_oauth_token") == "1" or d.get("env_api_key") == "1",
        "cred_file": d.get("cred_file") == "1",
    }


def agent_auth_finding(host: str, a: dict) -> Finding | None:
    """One finding (or none) from parse_agent_auth's result."""
    if a["claude"] == "missing":
        return None  # the tools check already says so, and jobs needing claude won't be placed here
    if a["logged_in"] == "true":
        return None
    fix = AGENT_AUTH_FIX.format(h=host)
    if a["logged_in"] == "false":
        return Finding("warn", "host", "claude signed in", "Claude Code isn't signed in for lanes here (`claude auth status`, "
                       "in the lane's login shell over SSH); [agent] lanes will fail", fix, host, step="claude_token")
    if a["env_token"] or a["cred_file"]:
        return Finding("info", "host", "claude signed in", "`claude auth status` gave no answer; a token variable or "
                       "~/.claude/.credentials.json is present, so lanes probably can sign in (presence only, not checked)",
                       "Update Claude Code on that Mac so `claude auth status` works: `ssh " + host + " claude update`", host)
    return Finding("warn", "host", "claude signed in", "Couldn't tell whether Claude Code is signed in: `claude auth status` "
                   "gave no answer and there's no token variable or credentials file", fix, host, step="claude_token")


def check_leaks(cfg: config.Config, views: list[dict]) -> list[Finding]:
    """What lanes left on each worker: compose projects whose ~/.fleet checkout is gone, old collected lanes."""
    from . import gc
    hosts = [v["name"] for v in views if v.get("reachable") and v.get("lane_runner")]
    leases = {x["id"]: x for x in lanes.all_leases()}
    out = []
    for host, scan in remote.parallel(lambda h: (h, gc.scan_host(h, timeout=20)), hosts):
        if scan is None:
            continue  # unreachable now, or a runner that predates gc (fleet up updates it)
        items = [i for i in gc.plan(host, scan, leases) if i.remove]
        compose = [i.target for i in items if i.kind == "compose"]
        old = [i for i in items if i.kind != "compose"]
        if compose:
            out.append(Finding("warn", "host", "leaked compose stacks",
                               f"{len(compose)} Docker Compose project(s) from removed lane checkouts still exist: "
                               f"{', '.join(compose[:5])}" + (" ..." if len(compose) > 5 else ""),
                               f"fleet gc --host {host} to review, then fleet gc --host {host} --yes", host))
        if old:
            out.append(Finding("info", "host", "old lane leftovers",
                               f"{len(old)} lane worktree(s) or branch(es) older than {gc.DEFAULT_DAYS} days, already collected",
                               f"fleet gc --host {host} --yes", host))
    return out


def check_agent_auth(cfg: config.Config, views: list[dict]) -> list[Finding]:
    """Claude Code sign-in on every reachable worker that has it, the way a lane would see it."""
    if remote._local():
        return []  # simulated workers are this Mac; its own sign-in says nothing about a worker
    hosts = [v["name"] for v in views if v.get("reachable") and (v.get("tools") or {}).get("claude", True)]

    def one(n: str):
        try:
            res = remote.run_script(n, AGENT_AUTH_SCRIPT, timeout=30)
        except (subprocess.TimeoutExpired, OSError):
            return n, None
        return n, parse_agent_auth(res.stdout.decode(errors="replace")) if res.returncode == 0 else None

    out = []
    for n, a in remote.parallel(one, hosts):
        if a is None:
            out.append(Finding("info", "host", "claude signed in", "Couldn't run the sign-in check over SSH (timed out or failed)",
                               f"fleet doctor again, or `ssh {n} claude auth status --text` to look yourself", n))
            continue
        f = agent_auth_finding(n, a)
        if f:
            out.append(f)
    return out


def _pin_finding(repo: str, pin: pins.Pin, host: str, ctxs: list[str], seen: pins.Seen) -> Finding | None:
    where = " and ".join(pins.CONTEXTS[c] for c in ctxs)
    want = f"{pin.tool} {pins.describe(pin)} ({pin.source})"
    script = f"{repo}'s {ws.SCRIPT}"
    if not seen.path:
        return Finding("warn", "pins", "version pins", f"{repo} pins {want}, but {where} there is no {pin.tool} on PATH",
                       f"Install it from {script} (so `fleet up` keeps it pinned), into a folder ~/.zshenv puts on PATH", host)
    ok = pins.satisfies(seen.version, pin)
    if ok:
        return None
    if ok is None:
        return Finding("info", "pins", "version pins", f"{repo} pins {want}; {where} {seen.path} says “{seen.version[:80]}”, "
                       "which fleet can't compare", "", host)
    ver = pins.parse_version(seen.version)
    got = ".".join(map(str, ver)) if ver else seen.version
    good = [p for p, v in seen.alts if pins.satisfies(v, pin)]
    detail = f"{repo} pins {want}, but {where} {seen.path} ({got}) wins"
    others = ", ".join(f"{p} ({'.'.join(map(str, pins.parse_version(v) or ())) or '?'})" for p, v in seen.alts)
    if others:
        detail += f"; also on PATH: {others}"
    if good:
        fix = (f"Put {os.path.dirname(good[0])} ahead of {os.path.dirname(seen.path)} on PATH in ~/.zshenv (SSH commands and lanes "
               f"read it; they never read ~/.zshrc), or do that from {script}")
    else:
        fix = f"Install {pin.tool} {pins.describe(pin)} from {script}, into a folder that comes first on PATH in ~/.zshenv"
    return Finding("warn", "pins", "version pins", detail, fix, host)


def check_pins(cfg: config.Config, views: list[dict]) -> list[Finding]:
    """Each configured repo's tool pins against what each worker's SSH and lane shells find first on PATH."""
    out: list[Finding] = []
    repo_pins: list[tuple[str, pins.Pin]] = []
    for r in ws.configured(cfg):
        if r.path is None:
            continue
        if not r.path.is_dir():
            out.append(Finding("warn", "driver", "repo path", f"[repos.{r.name}] path {r.raw_path} doesn't exist on this Mac",
                               "Fix the path in fleet.toml"))
            continue
        repo_pins += [(r.name, p) for p in pins.read_pins(r.path)]
    hosts = [v["name"] for v in views if v.get("reachable")]
    if not repo_pins or not hosts:
        return out
    tools = sorted({p.tool for _, p in repo_pins})
    script = pins.probe_script(tools)

    def ask(h: str) -> tuple[str, dict | None]:
        try:
            res = remote.run_script(h, script, timeout=45)
        except (subprocess.TimeoutExpired, OSError):
            return h, None
        return h, pins.parse_probe(res.stdout.decode(errors="replace"))

    for h, seen in remote.parallel(ask, hosts):
        if seen is None:
            continue
        for repo, pin in repo_pins:
            groups: dict[tuple[str, str], tuple[list[str], pins.Seen]] = {}
            for ctx in pins.CONTEXTS:
                sv = seen.get(ctx, {}).get(pin.tool)
                if sv is None:
                    continue
                groups.setdefault((sv.path, sv.version), ([], sv))[0].append(ctx)
            for ctxs, sv in groups.values():
                f = _pin_finding(repo, pin, h, ctxs, sv)
                if f:
                    out.append(f)
    return out


def secret_wants(cfg: config.Config, jobs: list[dict] | None = None) -> list[tuple[str, list[str]]]:
    """(what wants them, secret names): [secrets] names, each open queue item, and job files given to doctor."""
    wants: list[tuple[str, list[str]]] = []
    if cfg.secrets.names:
        wants.append(("[secrets] names in fleet.toml", list(cfg.secrets.names)))
    for p in queue.all_proposals(queue.OPEN):
        names = list(((p.get("job") or {}).get("needs") or {}).get("secrets") or [])
        if names:
            wants.append((f"queued job {p['id']} ({p['job'].get('title', '')[:50]})", names))
    for j in jobs or []:
        names = list((j.get("needs") or {}).get("secrets") or [])
        if names:
            wants.append((f"job {j.get('_path') or j.get('title') or j['command'][:40]}", names))
    return wants


def check_secrets(cfg: config.Config, views: list[dict], jobs: list[dict] | None = None) -> list[Finding]:
    """Per job and worker: can the worker hand the named secrets to a lane over plain SSH? Names only, never values."""
    out: list[Finding] = []
    wants = secret_wants(cfg, jobs)
    provider = cfg.secrets.provider
    for v in views:
        if not v.get("reachable") or not v.get("provisioned", True):
            continue
        n = v["name"]
        have = v.get("secrets") or {}
        mode = v.get("secrets_file_mode") or ""
        if mode and re.fullmatch(r"[0-7]{3,4}", mode) and int(mode, 8) & 0o077:
            out.append(Finding("warn", "secrets", "secrets file mode", f"~/.fleet/secrets.env is mode {mode}; other users can read it",
                               f"ssh {n} chmod 600 .fleet/secrets.env", n))
        if provider == "doppler" and wants:
            state = v.get("secrets_provider")
            if state == "missing":
                out.append(Finding("warn", "secrets", "secrets provider", "The doppler CLI isn't installed here",
                                   "Install the doppler CLI on that Mac (Homebrew: `brew install dopplerhq/cli/doppler`, or Doppler's install script into ~/.local/bin)", n))
            elif state == "failed":
                out.append(Finding("warn", "secrets", "secrets provider",
                                   "doppler couldn't list secret names over SSH (no DOPPLER_TOKEN, or the token can't read this project/config)",
                                   "Put a service token in ~/.fleet/secrets.env on that Mac: see the README, Secrets", n))
        for who, names in wants:
            missing = [s for s in names if s in have and not have[s]]
            unchecked = [s for s in names if s not in have]
            if missing:
                out.append(Finding("warn", "secrets", "secret not readable over SSH",
                                   f"{who} needs {', '.join(missing)}; this Mac can't provide {'it' if len(missing) == 1 else 'them'} "
                                   "without a login session, so placement skips it",
                                   "Add `export NAME=...` to ~/.fleet/secrets.env on that Mac (mode 600)"
                                   + (", or add the name to Doppler" if provider else ", or set [secrets] provider = \"doppler\"")
                                   + ". The login Keychain is locked over SSH, so Keychain items don't count", n))
            if unchecked:
                out.append(Finding("info", "secrets", "secret not checked", f"{who} needs {', '.join(unchecked)}; the last probe didn't check",
                                   "Run `fleet doctor` without --no-probe", n))
    return out


def check_reboot(cfg: config.Config, views: list[dict]) -> list[Finding]:
    """Does each reachable worker come back by itself after a reboot? One SSH round trip each, read-only."""
    out: list[Finding] = []
    hosts = [v for v in views if v.get("reachable")]

    def one(v: dict) -> tuple[dict, str | None]:
        try:
            res = remote.run_script(v["name"], sp.REBOOT_SCRIPT, timeout=20)
            return v, res.stdout.decode(errors="replace") if res.returncode == 0 else None
        except (subprocess.TimeoutExpired, OSError):
            return v, None

    for v, text in remote.parallel(one, hosts):
        n = v["name"]
        if text is None:
            out.append(Finding("info", "host", "unattended reboot", "Couldn't read FileVault, pmset and Tailscale settings", "", n))
            continue
        r = sp.parse_reboot(text)
        prof = {}
        hp = config.HOSTS / f"{n}.json"
        if hp.exists():
            prof = json.loads(hp.read_text()).get("profile") or {}
        verdict = sp.reboot_verdict(r, v.get("hostname") or n, docker="orbstack" in prof.get("casks", []))
        if verdict["unattended"]:
            out.append(Finding("info", "host", "unattended reboot", "Comes back unattended after reboot: yes "
                               "(FileVault off, boot-time Tailscale daemon running)", "", n))
        else:
            fixes = verdict["fixes"] + (["`fleet update` in a terminal explains the tradeoff and offers "
                                         f"`ssh -t {n} sudo fdesetup disable`"] if r["filevault"] else [])
            out.append(Finding("warn", "host", "unattended reboot",
                               "Comes back unattended after reboot: no. " + "; ".join(verdict["reasons"]),
                               "; ".join(fixes), n, step="filevault_off" if r["filevault"] else None))
        for note in verdict["notes"]:
            out.append(Finding("info", "host", "unattended reboot", note, "", n))
    return out


# Is the screen lock on? `sysadminctl -screenLock status` needs no password and prints to stderr, e.g.
# "screenLock delay is immediate", "screenLock delay is 300 seconds" or "screenLock is off".
SCREEN_LOCK_SCRIPT = r"""
out=$(sysadminctl -screenLock status </dev/null 2>&1)
case "$out" in
  *"screenLock is off"*) echo screenlock=off ;;
  *"screenLock delay"*) echo screenlock=on ;;
  *) echo screenlock=unknown ;;
esac
"""


def parse_screen_lock(text: str) -> str:
    from .specs import parse_kv
    v = parse_kv(text).get("screenlock", "unknown")
    return v if v in ("on", "off") else "unknown"


SCREEN_LOCK_FIX = ("Run `fleet update` in a terminal on the driver; it asks first. By hand: "
                   "`ssh -t {h} 'sysadminctl -screenLock off -password -'` and type that Mac's password at its prompt")


def check_screen_lock(cfg: config.Config, views: list[dict]) -> list[Finding]:
    """Is the lock screen on for the worker's user? Read-only; only "on" is reported."""
    if remote._local():
        return []  # simulated workers are this Mac; its own lock screen says nothing about a worker
    hosts = [v["name"] for v in views if v.get("reachable")]

    def one(n: str):
        try:
            res = remote.run_script(n, SCREEN_LOCK_SCRIPT, timeout=20)
        except (subprocess.TimeoutExpired, OSError):
            return n, "unknown"
        return n, parse_screen_lock(res.stdout.decode(errors="replace")) if res.returncode == 0 else "unknown"

    out = []
    for n, state in remote.parallel(one, hosts):
        if state == "on":
            out.append(Finding("info", "host", "screen lock",
                               "The screen locks when idle. Nobody sits at a worker, so each hands-on visit (opening "
                               "OrbStack, approving a helper) starts at a password prompt",
                               SCREEN_LOCK_FIX.format(h=n), n, step="screen_lock_off"))
    return out


def check_versions(cfg: config.Config, views: list[dict]) -> tuple[list[dict], list[Finding]]:
    """The version rows, and a note for each one that couldn't be judged."""
    offline = {v["name"]: v.get("error", "no answer") for v in views if not v.get("reachable")}
    rows = versions.gather(cfg, [v["name"] for v in views], offline)
    by_name = {v["name"]: v for v in views}
    for r in rows:
        if r.item == "lane-runner" and r.state == "pinned":
            gap = versions.lacking(r, by_name.get(r.mac))
            r.reason += f"; {gap}" if gap else ""
    notes = [Finding("info", "versions", "version unknown", f"{versions.NAMES[r.item]}: {r.reason}", "",
                     None if r.mac == config.DRIVER else r.mac) for r in rows if r.state == "unknown"]
    return versions.as_dicts(rows), notes


def run(cfg: config.Config, hours: float = 24 * 7, fresh: bool = True, engines_check: bool = True,
        jobs: list[dict] | None = None, reboot_check: bool = True) -> dict:
    since = time.time() - hours * 3600
    extra = [s for j in (jobs or []) for s in ((j.get("needs") or {}).get("secrets") or [])]
    views = probe.probe_all(cfg, secrets=extra) if fresh else (probe.cached(cfg, 10**9) or [])
    findings = check_driver(cfg) + check_notify(cfg, since) + check_hosts(cfg, views, since) + check_lanes(cfg, since)
    findings += check_agent_auth(cfg, views)
    findings += check_leaks(cfg, views)
    findings += check_screen_lock(cfg, views)
    findings += check_secrets(cfg, views, jobs)
    if reboot_check:
        findings += check_reboot(cfg, views)
    if engines_check:
        findings += check_engines(cfg, views)
    findings += check_pins(cfg, views)
    version_rows, unknown = check_versions(cfg, views)
    findings += unknown
    findings.sort(key=lambda f: (SEVERITY[f.severity], f.host or "", f.check))
    counts = {s: sum(f.severity == s for f in findings) for s in SEVERITY}
    report = {"ts": int(time.time()), "window_hours": hours, "counts": counts,
              "hosts": [{"name": v["name"], "reachable": v.get("reachable")} for v in views],
              "findings": [asdict(f) for f in findings], "versions": version_rows}
    config.LOGS.mkdir(parents=True, exist_ok=True)
    (config.LOGS / "doctor-last.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def render(r: dict) -> list[str]:
    """Human-readable lines for a run() report: a summary line, then each finding with its fix."""
    c = r["counts"]
    hosts = ", ".join(f"{h['name']} {'up' if h['reachable'] else 'DOWN'}" for h in r["hosts"]) or "no machines yet"
    lines = [f"{c['error']} error(s), {c['warn']} warning(s), {c['info']} note(s) · {hosts}"]
    for f in r["findings"]:
        where = f" [{f['host']}]" if f["host"] else ""
        lines.append(f"\n{f['severity'].upper():<5} {f['check']}{where}: {f['detail']}")
        if f["fix"]:
            lines.append(f"      fix: {f['fix']}")
    return lines + versions.render(r.get("versions", []))


def collect_workers(names: list[str] | None = None) -> dict[str, str]:
    """Snapshot each worker's lanes, tmux, disk, power, tools and recent failures into state/logs/workers/."""
    names = names or sorted(mesh.load_known())
    config.WORKER_LOGS.mkdir(parents=True, exist_ok=True)

    def one(n: str) -> tuple[str, str]:
        try:
            res = remote.run_script(n, WORKER_SNAPSHOT, timeout=30)
            text = res.stdout.decode(errors="replace") + (res.stderr.decode(errors="replace") if res.returncode else "")
        except (subprocess.TimeoutExpired, OSError) as e:
            text = f"unreachable: {e}\n"
        path = config.WORKER_LOGS / f"{n}.txt"
        path.write_text(f"# {datetime.now().isoformat(timespec='seconds')}\n{text}")
        return n, str(path)

    return dict(remote.parallel(one, names))


def bundle() -> Path:
    """Tarball of logs and state for sharing, without keys. Lane logs can contain secrets a command printed; read before sharing."""
    out = config.LOGS / f"doctor-bundle-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    with tarfile.open(out, "w:gz") as tar:
        for p in [config.LOGS, config.LANES, config.HOSTS, config.PROBE, config.KNOWN, config.EVENTS, config.CONFIG]:
            if p.exists():
                tar.add(p, arcname=str(p.relative_to(config.STATE)) if config.STATE in p.parents or p == config.STATE else p.name,
                        filter=lambda ti: None if ("keys" in Path(ti.name).parts or ti.name.endswith(".tar.gz")) else ti)
    return out
