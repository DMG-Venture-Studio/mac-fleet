"""fleet insights: read the local logs and say where parallelism is being lost.

Every insight has evidence (numbers from the logs, with sample sizes) and one
suggestion. Inputs, all on the driver:
  logs/probe.jsonl       capacity, running lanes, main-Mac load and sessions, queue depth over time
  logs/placements.jsonl  every placement decision and why hosts were rejected or work was held
  lanes/*.json           lane durations, outcomes, repos, hosts
  queue/*.json           proposal, approval and start times
"""

from __future__ import annotations

import re
import statistics
import time
from collections import Counter
from dataclasses import asdict, dataclass

from . import config, lanes, logs, queue
from .doctor import _iso_to_ts


@dataclass
class Insight:
    id: str
    severity: str  # warn | info
    title: str
    evidence: str
    suggestion: str
    metric: float | None = None


def _pct(n: int, d: int) -> float:
    return round(100 * n / d, 1) if d else 0.0


def _fmt_min(m: float) -> str:
    return f"{m:.0f} min" if m < 120 else f"{m / 60:.1f} h"


def _reason_class(r: str) -> str:
    r = re.sub(r"\d+(\.\d+)?", "N", r)
    return r.split(" (")[0][:60]


def analyze(cfg: config.Config, hours: float = 24 * 7) -> list[dict]:
    since = time.time() - hours * 3600
    out: list[Insight] = []
    samples = [s for s in logs.read_jsonl(config.PROBE_HISTORY, since) if s.get("hosts") is not None]

    # ----- capacity over time -----
    def cap(s): return sum((h.get("lanes_capacity") or 0) for h in s["hosts"] if h.get("reachable"))
    def run(s): return sum((h.get("lanes_running") or 0) for h in s["hosts"] if h.get("reachable"))
    def free(s): return max(0, cap(s) - run(s))
    def waiting(s): return sum((s.get("queue") or {}).values())

    usable = [s for s in samples if cap(s) > 0]
    if usable:
        util = statistics.mean(run(s) / cap(s) for s in usable)
        out.append(Insight("utilization", "info", "Fleet utilization",
                           f"{util * 100:.0f}% of lane capacity in use on average over {len(usable)} probes",
                           "Below ~30% with work waiting on your main Mac means you can offload more; above ~80% means you need capacity.",
                           round(util * 100, 1)))

        sat = [s for s in usable if s.get("driver") and ((s["driver"].get("load_ratio") or 0) >= 0.8
                                                          or (s["driver"].get("mem_free_pct") or 100) <= 15)]
        idle_sat = [s for s in sat if free(s) >= 2]
        if len(idle_sat) >= 3 and _pct(len(idle_sat), len(usable)) >= 15:
            repos = Counter()
            for s in idle_sat:
                repos.update({r: n for r, n in (s["driver"].get("sessions_by_repo") or {}).items() if r != "(no repo)"})
            top = ", ".join(r for r, _ in repos.most_common(3)) or "the repos you're working in"
            out.append(Insight("main-mac-saturated", "warn", "Main Mac saturated while workers sat idle",
                               f"In {_pct(len(idle_sat), len(usable))}% of probes ({len(idle_sat)}/{len(usable)}) this Mac was "
                               f"over 80% load or under 15% free memory with {statistics.median(free(s) for s in idle_sat):.0f}+ lanes free",
                               f"Run `fleet audit --propose` in {top}; their sessions were running here at those times.",
                               _pct(len(idle_sat), len(usable))))

        # Count only stalls that last from one probe to the next; drain's own probe always sees work about to start.
        stalled = [b for a, b in zip(usable, usable[1:]) if b["ts"] - a["ts"] >= 30
                   and waiting(a) > 0 and free(a) > 0 and waiting(b) > 0 and free(b) > 0]
        if len(stalled) >= 2:
            out.append(Insight("queue-not-draining", "warn", "Approved work waited while lanes were free",
                               f"{len(stalled)} probe intervals had approved work queued and {statistics.median(free(s) for s in stalled):.0f} lanes free",
                               "Turn on auto_drain in fleet.toml, keep `fleet top` open with auto-drain on (A), or run `fleet drain`. "
                               "If it still waits, `fleet drain --dry` shows why each item is held.",
                               len(stalled)))

        bound = [s for s in usable if waiting(s) > 0 and free(s) == 0]
        if len(bound) >= 2:
            mem = [h.get("mem_free_pct") for s in bound for h in s["hosts"] if h.get("reachable") and h.get("mem_free_pct") is not None]
            spare = statistics.mean(mem) if mem else 0
            tip = (f"Workers still had {spare:.0f}% memory free while full, so lanes reserve more than they use: "
                   f"lower per_lane_gb in fleet.toml (now {cfg.per_lane_gb}).") if spare >= 45 else \
                  "Add a worker, or cap busy repos with [repos.<name>] max_lanes so the important work goes first."
            out.append(Insight("capacity-bound", "warn" if _pct(len(bound), len(usable)) >= 20 else "info",
                               "Capacity-bound", f"All lanes full with work waiting in {_pct(len(bound), len(usable))}% of probes "
                               f"({len(bound)}/{len(usable)})", tip, _pct(len(bound), len(usable))))

        sess = Counter()
        for s in samples:
            for r, n in ((s.get("driver") or {}).get("sessions_by_repo") or {}).items():
                if r != "(no repo)":
                    sess[r] += 1
        offloaded = {x["repo_name"] for x in lanes.all_leases() if x["created_ts"] >= since}
        never = [(r, c) for r, c in sess.most_common() if r not in offloaded and _pct(c, len(samples)) >= 25]
        if never:
            names = ", ".join(r for r, _ in never[:4])
            out.append(Insight("local-only-repos", "info", "Busy repos that never offload",
                               f"Agent sessions ran in {names} in at least a quarter of probes, with no lanes from them",
                               f"Run `fleet audit --propose` in {never[0][0]} to see what could move.", len(never)))

    # ----- lanes -----
    leases = [x for x in lanes.all_leases() if x["created_ts"] >= since]
    done = []
    for x in leases:
        if x.get("started") and x.get("ended"):
            mins = (_iso_to_ts(x["ended"]) - _iso_to_ts(x["started"])) / 60
            if mins >= 0:
                done.append((x, mins))
    tiny = [(x, m) for x, m in done if m < max(2 * cfg.local_below_min, 2)]
    if len(tiny) >= 3:
        cmds = Counter(x["title"] for x, _ in tiny).most_common(3)
        out.append(Insight("tiny-lanes", "info", "Lanes too short to be worth the hand-off",
                           f"{len(tiny)} of {len(done)} lanes ran under {max(2 * cfg.local_below_min, 2):g} min "
                           f"(most often: {', '.join(c for c, _ in cmds)})",
                           "Batch quick checks into one job (lint + typecheck + unit tests), or let them run locally.", len(tiny)))
    mins_by_repo = Counter()
    for x, m in done:
        mins_by_repo[x["repo_name"]] += m
    total = sum(mins_by_repo.values())
    if total and len(mins_by_repo) >= 1:
        repo, used = mins_by_repo.most_common(1)[0]
        others_waited = [p for p in queue.all_proposals(("approved", "dispatched")) if p["repo_name"] != repo
                         and p.get("dispatched_ts") and p.get("approved_ts") and p["dispatched_ts"] - p["approved_ts"] > 600]
        if _pct(int(used), int(total)) >= 60 and others_waited:
            out.append(Insight("hot-repo", "warn", f"{repo} is taking most of the fleet",
                               f"{repo} used {_pct(int(used), int(total))}% of {total:.0f} lane-minutes; "
                               f"{len(others_waited)} job(s) from other repos waited over 10 min",
                               f"Set [repos.{repo}] max_lanes, or raise priority on the repos that waited.", _pct(int(used), int(total))))
    by_host = Counter((x["host"], x.get("outcome") or x["state"]) for x in leases)
    for host in {x["host"] for x in leases}:
        lost, n = by_host[(host, "lost")], sum(v for (h, _), v in by_host.items() if h == host)
        if lost >= 2:
            out.append(Insight(f"lost-{host}", "warn", f"{host} keeps losing lanes",
                               f"{lost} of {n} lanes on {host} were lost", "Run `fleet doctor --collect`; usually sleep, reboots or Wi-Fi.", lost))

    # ----- queue latency -----
    props = [p for p in queue.all_proposals() if p["created_ts"] >= since]
    appr = [(p["approved_ts"] - p["created_ts"]) / 60 for p in props if p.get("approved_ts")]
    if len(appr) >= 3 and statistics.median(appr) > 30:
        out.append(Insight("approval-wait", "info", "Proposals wait on approval",
                           f"Median {_fmt_min(statistics.median(appr))} from proposed to approved ({len(appr)} proposals)",
                           "Approve at proposal time for routine work (`fleet propose --approve`, `fleet audit --propose --approve`), "
                           "and keep review for agent tasks.", round(statistics.median(appr), 1)))
    starts = [(p["dispatched_ts"] - p["approved_ts"]) / 60 for p in props if p.get("dispatched_ts") and p.get("approved_ts")]
    if len(starts) >= 3 and statistics.median(starts) > 10:
        out.append(Insight("start-wait", "info", "Approved work waits to start",
                           f"Median {_fmt_min(statistics.median(starts))} from approved to running ({len(starts)} jobs)",
                           "See the capacity-bound and queue-not-draining insights for which it is.", round(statistics.median(starts), 1)))

    # ----- placement decisions -----
    decisions = logs.read_jsonl(config.PLACEMENTS, since)
    rejections = Counter()
    for d in decisions:
        for host, why in (d.get("rejected") or {}).items():
            rejections[(host, _reason_class(why))] += 1
    for (host, why), n in rejections.most_common(5):
        if n < 3 or why.startswith(("no free lanes", "not provisioned")):
            continue
        out.append(Insight(f"rejected-{host}-{re.sub(r'[^a-z]+', '-', why.lower())[:30]}", "warn",
                           f"{host} keeps being skipped: {why}",
                           f"{n} placement decisions skipped {host} for this reason",
                           {"on battery": f"Plug {host} in.", "OrbStack (Docker engine) isn't running": f"Open OrbStack on {host}."}.get(
                               why, f"Fix it on {host} (see `fleet doctor`), or stop requiring it in those jobs."), n))
    held = Counter(d["held"].split(" (")[0] for d in decisions if d.get("held"))
    overlap_holds = sum(n for k, n in held.items() if k.startswith("overlaps"))
    if overlap_holds >= 3:
        out.append(Insight("overlap-holds", "info", "Work held back by overlapping paths",
                           f"{overlap_holds} drain decisions waited because `touches` overlapped a running lane",
                           "Split those jobs by directory, or narrow their `touches`.", overlap_holds))
    cap_holds = sum(n for k, n in held.items() if "max_lanes" in k)
    if cap_holds >= 3:
        out.append(Insight("cap-holds", "info", "Repo caps are holding work",
                           f"{cap_holds} drain decisions waited on a repo's max_lanes", "Raise the cap if the fleet had free lanes then.", cap_holds))

    order = {"warn": 0, "info": 1}
    out.sort(key=lambda i: (order[i.severity], i.id != "utilization"))
    return [asdict(i) for i in out]
