"""Placement: a pure function from (what the job needs, what each host has) to a host.

The model, or a person, writes the needs. This code picks the host. Every decision
comes with one line saying why, and every rejected host says why not.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

LINK_POINTS = {"lan": 10, "direct": 5, "unknown": 3, "relay": 0}


@dataclass
class Needs:
    ram_gb: float = 0
    arch: str = "any"  # any | x86_64 | arm64
    docker: bool = False
    tools: list[str] = field(default_factory=list)
    data: str = "light"  # light | heavy  (heavy never goes over a relayed link)
    est_min: float | None = None
    interactive: bool = False
    repo: str | None = None  # repo name, used to prefer hosts that already have it

    @classmethod
    def from_dict(cls, d: dict | None) -> "Needs":
        d = dict(d or {})
        known = {k: d.pop(k) for k in list(d) if k in cls.__dataclass_fields__}
        if d:
            raise ValueError(f"unknown needs: {', '.join(sorted(d))}")
        n = cls(**known)
        if n.arch not in ("any", "x86_64", "arm64"):
            raise ValueError(f"needs.arch must be any, x86_64 or arm64, not {n.arch!r}")
        if n.data not in ("light", "heavy"):
            raise ValueError(f"needs.data must be light or heavy, not {n.data!r}")
        return n


@dataclass
class Decision:
    host: str | None  # a host name, "local", or None when nothing fits
    reason: str
    ranked: list[dict] = field(default_factory=list)
    rejected: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _reject(view: dict, needs: Needs, pending: int) -> str | None:
    if not view.get("provisioned"):
        return "not provisioned; run `fleet up`"
    if not view.get("reachable"):
        return f"unreachable ({view.get('error', 'no answer')})"
    if not view.get("lane_runner"):
        return "lane runner missing; run `fleet up`"
    if needs.arch != "any" and view.get("arch") != needs.arch:
        return f"arch is {view.get('arch')}, job needs {needs.arch}"
    if not view.get("on_ac", True):
        return "on battery"
    if needs.docker and not view.get("docker"):
        return "OrbStack (Docker engine) isn't running"
    missing = [t for t in needs.tools if not view.get("tools", {}).get(t)]
    if missing:
        return f"missing {', '.join(missing)}"
    free_lanes = view.get("lanes_capacity", 0) - view.get("lanes_running", 0) - pending
    if free_lanes < 1:
        return f"no free lanes ({view.get('lanes_running', 0)} running, {pending} starting, capacity {view.get('lanes_capacity', 0)})"
    free_gb = view.get("mem_total_gb", 0) * view.get("mem_free_pct", 0) / 100
    if needs.ram_gb and free_gb < needs.ram_gb:
        return f"{free_gb:.0f} GB free, job needs {needs.ram_gb:g}"
    if needs.data == "heavy" and view.get("link", {}).get("class") == "relay":
        return "relayed link; heavy-data jobs need a direct path"
    return None


def score(view: dict, needs: Needs, pending: int) -> tuple[float, str]:
    cap = max(1, view.get("lanes_capacity", 1))
    free = cap - view.get("lanes_running", 0) - pending
    mem = view.get("mem_free_pct", 0) / 100
    warm = bool(needs.repo and needs.repo in view.get("repos", []))
    link = view.get("link", {}) or {}
    load = min(1.0, view.get("load1", 0) / max(1, view.get("cpus", 1)))
    speed = view.get("cpu_speed_limit", 100) / 100
    s = 40 * free / cap + 20 * mem + (15 if warm else 0) + LINK_POINTS.get(link.get("class", "unknown"), 3) + 10 * speed - 15 * load
    ms = f" {link['ms']:g}ms" if link.get("ms") is not None else ""
    why = (
        f"{free}/{cap} lanes free, {view.get('mem_free_pct', 0):.0f}% mem free, "
        f"{'repo warm, ' if warm else ''}{link.get('class', 'unknown')}{ms}, load {view.get('load1', 0):.1f}"
        + (f", CPU limited to {view.get('cpu_speed_limit'):.0f}%" if speed < 1 else "")
    )
    return round(s, 1), why


def place(needs: Needs, views: list[dict], pending: dict[str, int] | None = None, local_below_min: float = 3) -> Decision:
    pending = pending or {}
    if needs.interactive:
        return Decision("local", "interactive work stays on this machine")
    if needs.est_min is not None and needs.est_min < local_below_min:
        return Decision("local", f"estimated {needs.est_min:g} min; under {local_below_min:g} min the hand-off costs more than it saves")
    ranked, rejected = [], {}
    for v in views:
        why_not = _reject(v, needs, pending.get(v["name"], 0))
        if why_not:
            rejected[v["name"]] = why_not
            continue
        s, why = score(v, needs, pending.get(v["name"], 0))
        ranked.append({"host": v["name"], "score": s, "why": why})
    ranked.sort(key=lambda r: (-r["score"], r["host"]))
    if not ranked:
        return Decision(None, "no host fits; run it here or wait", ranked, rejected)
    top = ranked[0]
    return Decision(top["host"], top["why"], ranked, rejected)
