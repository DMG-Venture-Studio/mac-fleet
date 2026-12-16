"""fleet roles: a short paragraph for a repo's CLAUDE.md saying who does what.

Agent sessions follow what they read. If nothing in a repo says the driver is the only
seat, a session may treat a worker as a place to open another session. This prints the
paragraph; it never writes into another repo. Paste or include it yourself.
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


def report(cfg: config.Config) -> dict:
    m = machines(cfg)
    return {"driver": driver_name(cfg), "workers": m["workers"], "other": m["other"],
            "markdown": paragraph(cfg, True), "plain": paragraph(cfg, False)}
