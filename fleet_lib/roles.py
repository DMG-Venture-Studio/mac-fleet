"""fleet roles: a short paragraph for a repo's CLAUDE.md saying who does what.

Agent sessions follow what they read. If nothing in a repo says the driver is the only
seat, a session may treat a worker as a place to open another session. This prints the
paragraph; it never writes into another repo. Paste or include it yourself.

`fleet roles --user` prints the user-level version for ~/.claude/CLAUDE.md: when any session,
in any repo, should reach for `fleet exec` and when to stay local. It never writes it either.
"""

from __future__ import annotations

import json
import socket

from . import config, mesh


def driver_name(cfg: config.Config) -> str:
    return cfg.driver_name or socket.gethostname().split(".")[0] or "this Mac"


def machines(cfg: config.Config) -> dict[str, list[str]]:
    """Known machines grouped as workers (run lanes) and other (no lanes, e.g. infra), by their role."""
    out: dict[str, list[str]] = {"workers": [], "other": []}
    for name in sorted(mesh.load_known()):
        role, has_lanes = None, None
        hp = config.HOSTS / f"{name}.json"
        if hp.exists():
            prof = json.loads(hp.read_text()).get("profile") or {}
            role = prof.get("role")
            if "lanes" in prof:
                has_lanes = bool(prof["lanes"])
        role = role or (cfg.machines.get(name) or {}).get("role") or "worker"
        if has_lanes is None:
            has_lanes = bool((cfg.roles.get(role) or {}).get("lanes", True))
        out["workers" if has_lanes else "other"].append(name)
    return out


def paragraph(cfg: config.Config, markdown: bool = True) -> str:
    m = machines(cfg)
    b = (lambda s: f"**{s}**") if markdown else (lambda s: s)
    c = (lambda s: f"`{s}`") if markdown else (lambda s: s)
    driver = driver_name(cfg)
    workers = ", ".join(b(n) for n in m["workers"]) or "none yet"
    lines = [
        f"The driver Mac ({b(driver)}) is the only seat: interactive agent sessions run there and nowhere else.",
        f"Workers ({workers}) run fleet lanes only: no interactive sessions, no unique state, nobody at the keyboard.",
    ]
    if m["other"]:
        lines.append(f"{', '.join(b(n) for n in m['other'])} run services only, no lanes.")
    lines += [
        f"Full-suite, Docker and long-running work goes through the fleet ({c('fleet run --wait <job.toml>')}), not SSH by hand.",
        f"Agent work on a worker is a headless lane with its permissions in the job's {c('[agent]')} table; "
        "never start a session on a worker or relay requests to one.",
    ]
    text = " ".join(lines)
    return f"## Machines\n\n{text}\n" if markdown else text + "\n"


def lane_counts() -> dict[str, int]:
    """Lanes per machine from the last `fleet up`, where known."""
    out: dict[str, int] = {}
    for hp in sorted(config.HOSTS.glob("*.json")) if config.HOSTS.exists() else []:
        try:
            prof = json.loads(hp.read_text()).get("profile") or {}
        except ValueError:
            continue
        if prof.get("lanes"):
            out[hp.stem] = int(prof["lanes"])
    return out


def user_paragraph(cfg: config.Config, markdown: bool = True) -> str:
    """For ~/.claude/CLAUDE.md: the workers are extra compute any session can reach for with `fleet exec`."""
    m = machines(cfg)
    c = (lambda s: f"`{s}`") if markdown else (lambda s: s)
    counts = lane_counts()
    names = [f"{n} ({counts[n]} lanes)" if n in counts else n for n in m["workers"]]
    threshold = f"{cfg.local_below_min:g}"
    if names:
        who = f"{len(names)} worker Mac{'s' if len(names) != 1 else ''}: {', '.join(names)}"
    else:
        who = f"worker Macs (none set up yet; until {c('fleet up')} adds one, {c('fleet exec')} runs commands here)"
    lines = [
        f"This Mac ({driver_name(cfg)}) has {who}. Treat them as extra compute: "
        f"{c('fleet exec -- <command>')}, run from any git repo, sends the working tree as it is "
        "(uncommitted and untracked files included), streams the output and exits with the command's status, "
        "like running it here. When no worker can take it, it runs it here instead and says so in one line.",
        f"Reach for it for full test suites and anything likely to take more than {threshold} minutes, "
        f"Docker and compose builds (it sets {c('needs.docker')} itself), and long suites that split: "
        f"for a pytest suite, {c('fleet test -- <pytest args>')} shards it by test id across every free lane and "
        "gives back one summary and one junit; for other work, start several "
        f"{c('fleet exec')} calls in parallel, one per shard, instead of one long local run. "
        f"Add {c('--pull')} when the command changes files you want back.",
        f"Stay local for quick checks under {threshold} minutes, a single test you are iterating on, interactive "
        "commands, and anything that needs this Mac's screen, Keychain or files outside the repo.",
        f"Secrets go by name ({c('--secret NAME')}), never by value. Only a stderr line starting "
        f"{c('fleet: FLEET-ERROR')} means the fleet failed (an exit code alone is the command's): then run it here.",
        "Never open a session on a worker or SSH there by hand; this Mac is the only seat.",
    ]
    text = " ".join(lines)
    return f"## Extra compute (fleet)\n\n{text}\n" if markdown else text + "\n"


def report(cfg: config.Config, user: bool = False) -> dict:
    m = machines(cfg)
    fn = user_paragraph if user else paragraph
    return {"driver": driver_name(cfg), "workers": m["workers"], "other": m["other"], "scope": "user" if user else "repo",
            "markdown": fn(cfg, True), "plain": fn(cfg, False)}
