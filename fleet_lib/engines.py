"""fleet engines: move every machine from Docker Desktop to OrbStack without pulling the rug out from running sessions.

The copy itself is one command per machine (`orb docker migrate`, which copies
containers, images and volumes and leaves Docker Desktop's data in place). The hard
part is that several agent sessions may each own compose stacks on Docker Desktop.
So the migration is a checklist on the board, per machine:

  plan     inventory Docker Desktop's stacks and map each one to its repo
  handoff  each repo's session stops its own stack at a safe point (containers and volumes are kept)
  migrate  once every stack is handed off, copy everything into OrbStack and switch the docker context
  resume   each session starts its stack again, now on OrbStack
  retire   quit Docker Desktop; doctor flags it if it comes back

State lives in state/engines/<host>.json, so any session can read where things stand.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path

from . import config, events, lanes, local, remote

DESKTOP_CTX = "desktop-linux"
ORB_CTX = "orbstack"
SEP = "|~|"

STATUS_SCRIPT = r"""
A="${FLEET_APPS_DIR:-/Applications}"
echo "desktop_installed=$([ -d "$A/Docker.app" ] && echo 1 || echo 0)"
echo "desktop_running=$(pgrep -f 'Docker.app/Contents/MacOS|com.docker.backend' >/dev/null 2>&1 && echo 1 || echo 0)"
echo "orb_installed=$([ -d "$A/OrbStack.app" ] && echo 1 || echo 0)"
echo "orb_running=$([ -S "$HOME/.orbstack/run/docker.sock" ] && echo 1 || echo 0)"
echo "has_docker=$(command -v docker >/dev/null 2>&1 && echo 1 || echo 0)"
echo "context=$(docker context show 2>/dev/null </dev/null)"
for ctx in desktop-linux orbstack; do
  if docker --context "$ctx" info >/dev/null 2>&1; then
    echo "reach_$ctx=1"
    docker --context "$ctx" ps -a --format '@@ctr '"$ctx"'|~|{{.Names}}|~|{{.State}}|~|{{.Label "com.docker.compose.project"}}|~|{{.Label "com.docker.compose.project.working_dir"}}'
    echo "volumes_$ctx=$(docker --context "$ctx" volume ls -q | wc -l | tr -d ' ')"
    echo "images_$ctx=$(docker --context "$ctx" image ls -q | sort -u | wc -l | tr -d ' ')"
  else
    echo "reach_$ctx=0"
  fi
done
"""


def _run(host: str, script: str, timeout: float = 60) -> subprocess.CompletedProcess:
    if host == config.DRIVER:
        return subprocess.run(["sh", "-s"], input=script.encode(), capture_output=True, timeout=timeout)
    return remote.run_script(host, script, timeout=timeout)


def parse_status(text: str) -> dict:
    kv, ctrs = {}, []
    for line in text.splitlines():
        if line.startswith("@@ctr "):
            parts = line[6:].split(SEP)
            if len(parts) == 5:
                ctrs.append(dict(zip(("context", "name", "state", "project", "working_dir"), parts)))
        elif "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    stacks: dict[tuple[str, str], dict] = {}
    for c in ctrs:
        key = (c["context"], c["project"] or f"(container) {c['name']}")
        s = stacks.setdefault(key, {"engine": "desktop" if c["context"] == DESKTOP_CTX else "orbstack",
                                    "project": c["project"] or None, "working_dir": c["working_dir"] or None,
                                    "containers": [], "running": 0})
        s["containers"].append(c["name"])
        s["running"] += c["state"] == "running"
    return {
        "desktop": {"installed": kv.get("desktop_installed") == "1", "running": kv.get("desktop_running") == "1",
                    "reachable": kv.get(f"reach_{DESKTOP_CTX}") == "1",
                    "volumes": int(kv.get(f"volumes_{DESKTOP_CTX}") or 0), "images": int(kv.get(f"images_{DESKTOP_CTX}") or 0)},
        "orbstack": {"installed": kv.get("orb_installed") == "1", "running": kv.get("orb_running") == "1",
                     "reachable": kv.get(f"reach_{ORB_CTX}") == "1",
                     "volumes": int(kv.get(f"volumes_{ORB_CTX}") or 0), "images": int(kv.get(f"images_{ORB_CTX}") or 0)},
        "context": kv.get("context") or None,
        "has_docker": kv.get("has_docker") == "1",
        "stacks": list(stacks.values()),
    }


def _key(stack: dict) -> str:
    return stack["project"] or stack["containers"][0]


def _repo_for(host: str, working_dir: str | None) -> str | None:
    if not working_dir:
        return None
    if host == config.DRIVER:
        r = local.repo_of(working_dir)
        return r[0] if r else Path(working_dir).name
    return Path(working_dir).name


def status(host: str) -> dict:
    try:
        res = _run(host, STATUS_SCRIPT)
        ok = res.returncode == 0
    except (subprocess.TimeoutExpired, OSError) as e:
        return {"host": host, "reachable": False, "error": str(e)}
    if not ok:
        return {"host": host, "reachable": False, "error": res.stderr.decode(errors="replace").strip()[-200:]}
    s = parse_status(res.stdout.decode(errors="replace"))
    for st in s["stacks"]:
        st["key"] = _key(st)
        st["repo"] = _repo_for(host, st["working_dir"])
    s.update(host=host, reachable=True, phase=load(host).get("phase"))
    s["verdict"] = verdict(s)
    return s


def verdict(s: dict) -> str:
    d, o = s["desktop"], s["orbstack"]
    if not d["installed"] and not d["running"]:
        return "orbstack only" if o["installed"] else "no engine"
    if d["running"] and o["running"]:
        return "both engines running"
    if d["running"]:
        return "docker desktop only"
    return "docker desktop installed, not running"


# ---------- checklist state ----------

def _path(host: str) -> Path:
    return config.STATE / "engines" / f"{host}.json"


def load(host: str) -> dict:
    p = _path(host)
    return json.loads(p.read_text()) if p.exists() else {}


def save(state: dict) -> None:
    p = _path(state["host"])
    p.parent.mkdir(parents=True, exist_ok=True)
    state["updated"] = events.now_iso()
    p.write_text(json.dumps(state, indent=2) + "\n")


def all_states() -> list[dict]:
    d = config.STATE / "engines"
    return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []


def _emit(cfg: config.Config, kind: str, state: dict, text: str, key: str | None = None) -> None:
    events.emit(cfg, f"engine.{kind}", {"id": f"engines-{state['host']}", "host": state["host"],
                                         "title": text, "stack": key}, text)


def plan(cfg: config.Config, host: str) -> dict:
    s = status(host)
    if not s.get("reachable"):
        raise lanes.LaneError(f"{host}: {s.get('error')}")
    if not s["desktop"]["reachable"] and s["desktop"]["installed"]:
        raise lanes.LaneError(f"{host}: Docker Desktop isn't running, so its stacks can't be listed. Open Docker Desktop, then plan again.")
    old = load(host)
    stacks = {}
    for st in s["stacks"]:
        if st["engine"] != "desktop":
            continue
        prev = (old.get("stacks") or {}).get(st["key"], {})
        stacks[st["key"]] = {"project": st["project"], "repo": st["repo"], "working_dir": st["working_dir"],
                             "containers": st["containers"], "was_running": st["running"] > 0 or prev.get("was_running", False),
                             "status": prev.get("status", "pending"), "by": prev.get("by")}
    state = {"host": host, "phase": old.get("phase") if old.get("phase") in ("migrated", "retired") else "handoff",
             "stacks": stacks, "created": old.get("created") or events.now_iso(),
             "desktop": s["desktop"], "orbstack": s["orbstack"]}
    if not stacks and state["phase"] == "handoff":
        state["phase"] = "ready"
    save(state)
    pending = [k for k, v in stacks.items() if v["status"] == "pending"]
    _emit(cfg, "planned", state, f"{host}: OrbStack migration planned, {len(pending)} stack(s) to hand off"
          + (f" ({', '.join(stacks[k]['repo'] or k for k in pending)})" if pending else ""))
    return state


def _find(state: dict, target: str) -> list[str]:
    keys = [k for k, v in state.get("stacks", {}).items() if target in (k, v.get("repo"), v.get("project"))]
    if not keys:
        raise lanes.LaneError(f"no Docker Desktop stack matches {target!r} on {state.get('host')}; run `fleet engines plan` first")
    return keys


def handoff(cfg: config.Config, host: str, target: str, by: str | None = None) -> list[str]:
    """Stop this repo's stack on Docker Desktop. Containers and volumes stay for the copy."""
    state = load(host)
    done = []
    for k in _find(state, target):
        st = state["stacks"][k]
        if st["project"]:
            cmd = f"docker --context {DESKTOP_CTX} compose -p {shlex.quote(st['project'])} stop </dev/null"
        else:
            cmd = f"docker --context {DESKTOP_CTX} stop " + " ".join(shlex.quote(c) for c in st["containers"]) + " </dev/null"
        res = _run(host, cmd, timeout=180)
        if res.returncode != 0:
            raise lanes.LaneError(f"{host}: stopping {k} failed: {res.stderr.decode(errors='replace').strip()[-300:]}")
        st["status"], st["by"], st["handed_off"] = "stopped", by, events.now_iso()
        done.append(k)
        _emit(cfg, "handoff", state, f"{host}: {st['repo'] or k} stopped on Docker Desktop, ready to move", k)
    if all(v["status"] != "pending" for v in state["stacks"].values()):
        state["phase"] = "ready"
        _emit(cfg, "ready", state, f"{host}: every stack is handed off; run `fleet engines migrate --host {host}`")
    save(state)
    return done


# Scripts arrive on stdin, so every command reads from /dev/null instead and can't eat the script.
MIGRATE_SCRIPT = r"""
set -e
command -v orb >/dev/null 2>&1 </dev/null || { echo "orb CLI not found; open OrbStack once" >&2; exit 3; }
if orb docker migrate --help >/dev/null 2>&1 </dev/null; then orb docker migrate </dev/null 2>&1; else orb migrate docker </dev/null 2>&1; fi
docker context use orbstack >/dev/null </dev/null
"""


def migrate(cfg: config.Config, host: str, force: bool = False) -> dict:
    state = load(host) or plan(cfg, host)
    pending = [k for k, v in state.get("stacks", {}).items() if v["status"] == "pending"]
    if pending and not force:
        raise lanes.LaneError(f"{host}: still waiting on {', '.join(state['stacks'][k]['repo'] or k for k in pending)}. "
                              "Each session runs `fleet engines handoff <repo>` first (or use --force).")
    s = status(host)
    if not s["orbstack"]["installed"]:
        raise lanes.LaneError(f"{host}: OrbStack isn't installed (`fleet up` installs it on workers; `brew install --cask orbstack` here)")
    if not s["desktop"]["reachable"]:
        raise lanes.LaneError(f"{host}: Docker Desktop must be running for the copy; open it and retry")
    res = _run(host, MIGRATE_SCRIPT, timeout=3600)
    if res.returncode != 0:
        raise lanes.LaneError(f"{host}: migration failed: {res.stderr.decode(errors='replace').strip()[-400:]}")
    state.update(phase="migrated", migrated=events.now_iso())
    save(state)
    _emit(cfg, "migrated", state, f"{host}: Docker Desktop data copied into OrbStack; sessions can resume their stacks")
    return {"host": host, "output": res.stdout.decode(errors="replace")[-2000:], "state": state}


def resume(cfg: config.Config, host: str, target: str) -> list[str]:
    """Start this repo's stack again, on OrbStack."""
    state = load(host)
    if state.get("phase") not in ("migrated", "retired"):
        raise lanes.LaneError(f"{host}: not migrated yet (phase {state.get('phase')}); wait for `fleet engines migrate`")
    done = []
    for k in _find(state, target):
        st = state["stacks"][k]
        if not st.get("was_running"):
            st["status"] = "resumed"
            done.append(k)
            continue
        if st["project"]:
            cmd = f"docker --context {ORB_CTX} compose -p {shlex.quote(st['project'])} start </dev/null"
        else:
            cmd = f"docker --context {ORB_CTX} start " + " ".join(shlex.quote(c) for c in st["containers"]) + " </dev/null"
        res = _run(host, cmd, timeout=300)
        if res.returncode != 0:
            hint = f" Try: cd {st['working_dir']} && docker --context orbstack compose up -d" if st.get("working_dir") else ""
            raise lanes.LaneError(f"{host}: starting {k} on OrbStack failed: {res.stderr.decode(errors='replace').strip()[-300:]}.{hint}")
        st["status"], st["resumed"] = "resumed", events.now_iso()
        done.append(k)
        _emit(cfg, "resumed", state, f"{host}: {st['repo'] or k} running on OrbStack", k)
    save(state)
    return done


RETIRE_SCRIPT = r"""
docker context use orbstack >/dev/null 2>&1 </dev/null || true
osascript -e 'quit app "Docker"' >/dev/null 2>&1 </dev/null || true
sleep 3
pkill -f 'Docker.app/Contents/MacOS' >/dev/null 2>&1 </dev/null || true
"""


def retire(cfg: config.Config, host: str, force: bool = False) -> dict:
    state = load(host)
    if state.get("phase") not in ("migrated", "retired") and not force:
        raise lanes.LaneError(f"{host}: migrate first (or --force)")
    waiting = [k for k, v in state.get("stacks", {}).items() if v["status"] != "resumed" and v.get("was_running")]
    if waiting and not force:
        raise lanes.LaneError(f"{host}: these stacks haven't been resumed on OrbStack yet: {', '.join(waiting)} (or --force)")
    _run(host, RETIRE_SCRIPT, timeout=60)
    state.update(phase="retired", retired=events.now_iso())
    state.setdefault("host", host)
    save(state)
    _emit(cfg, "retired", state, f"{host}: Docker Desktop quit; OrbStack is the engine")
    return {"host": host, "state": state, "manual": [
        "In Docker Desktop settings, turn off 'Start Docker Desktop when you sign in' (or uninstall it).",
        "Once you're sure everything runs on OrbStack, reset or delete Docker Desktop's data to get the disk back.",
    ]}
