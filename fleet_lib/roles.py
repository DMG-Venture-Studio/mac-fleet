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
from pathlib import Path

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
        f"{c('fleet exec -q -- <command>')}, run from any git repo, sends the working tree as it is "
        "(uncommitted and untracked files included), streams the output and exits with the command's status, "
        "like running it here. When no worker can take it, it runs it here instead and says so in one line.",
        f"Reach for it for full test suites and anything likely to take more than {threshold} minutes, "
        f"Docker and compose builds (it sets {c('needs.docker')} itself), and long suites that split: "
        f"for a pytest suite, {c('fleet test -q -- <pytest args>')} shards it by test id across every free lane and "
        "gives back one summary and one junit; for other work, start several "
        f"{c('fleet exec')} calls in parallel, one per shard, instead of one long local run. "
        f"{c('-q')} keeps fleet's own progress lines out of the output (warnings and failures still show). "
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


# ---------- the agent policy in effect for a repo ----------

def policy_report(cfg: config.Config, path: str | None = None) -> dict | None:
    """The agent policy in effect for the repo at `path` (default: the cwd), or None outside a git repo."""
    from . import agents, lanes
    try:
        root, name = lanes.repo_info(path)
    except lanes.LaneError:
        return None
    known = agents.known_models(cfg)
    out = {"repo": name, "root": root, "file": agents.POLICY_FILE, "committed": False, "uncommitted_changes": False,
           "driver_allow_bypass": cfg.agent_allow_bypass, "error": None}
    try:
        pol = agents.load(root, "HEAD", known)
    except agents.PolicyError as e:
        out["error"] = str(e)
        pol = None
    if pol is not None:
        out["committed"] = True
    local = Path(root) / agents.POLICY_FILE
    committed = agents.committed_text(root)
    if local.exists() and local.read_text() != (committed or ""):
        out["uncommitted_changes"] = True
    out["policy"] = (pol or agents.builtin(known)).to_dict()
    return out


def policy_text(r: dict) -> str:
    """`fleet roles --policy`: one line per role, what a headless lane of that role gets."""
    p = r["policy"]
    lines = []
    if r.get("error"):
        lines.append(f"fleet: {r['error']}")
    if r["committed"]:
        lines.append(f"Agent policy for {r['repo']}: {p['source']}")
    else:
        lines.append(f"Agent policy for {r['repo']}: no {r['file']} committed; jobs that name a role get the built-in "
                     "policy below, [agent] jobs with no role run as before. `fleet audit` drafts one.")
    if r["uncommitted_changes"]:
        lines.append(f"  ({r['file']} has uncommitted changes; lanes use the committed version)")
    lines.append(f"  default role: {p['default_role']}")
    for name, role in p["roles"].items():
        if role["run"] == "fleet-test":
            what = "no Claude: fleet test / fleet exec" + (f" (runner: {role['runner']})" if role.get("runner") else "")
            if role.get("needs"):
                what += f", needs {json.dumps(role['needs'])}"
        elif role["run"] == "chair":
            what = "stays in the driver session (the chair); refused as a lane"
        else:
            models = role["models"] or ([role["model"]] if role["model"] else [])
            what = (f"lane, {role['model'] or 'the worker default model'}"
                    + (f" (may pick {', '.join(m for m in models if m != role['model'])})"
                       if len(models) > 1 else "")
                    + f", {role['permission_mode']}"
                    + (f", ${role['max_budget_usd']:g} cap" if role.get("max_budget_usd") is not None else ", no budget cap")
                    + (f", {role['max_turns']} turns" if role.get("max_turns") else "")
                    + (f", secrets {', '.join(role['secrets'])}" if role.get("secrets") else ", no secrets"))
            if role.get("disallowed_tools"):
                what += f", never {', '.join(role['disallowed_tools'])}"
        lines.append(f"  {name}: {what}" + (f". {role['description']}" if role.get("description") else ""))
    bypass = p.get("allow_bypass")
    lines.append("  bypassPermissions: " + ("forbidden by the policy" if bypass is False else
                                            "allowed for every job (fleet.toml [agent] allow_bypass)" if r["driver_allow_bypass"]
                                            else "only for jobs with allow_bypass = true"))
    lines.append("  Agent lanes see only the secrets their job names, plus CLAUDE_CODE_OAUTH_TOKEN.")
    return "\n".join(lines) + "\n"
