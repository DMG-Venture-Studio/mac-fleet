"""How fleet writes: JSON for agents (--json, --fields, --envelope), quiet progress notes, plain text off a terminal.

Every command with --json also takes:
  --fields a,b,lane.id   keep only these keys (of the object, or of each item of a list); implies --json
  --envelope             wrap the output as {"schema_version", "command", "ok", "exit", "data"}; implies --json

Plain --json output keeps the shape each command always had (skills and the SessionStart hook read it).
The envelope is the same for every command, so a caller can parse it once. When a command fails with an
error instead of a result, --json prints {"schema_version", "command", "ok": false, "exit", "error": {code,
message, fix}} on stdout, and the usual `fleet: ...` line still goes to stderr.

Progress notes (`fleet: lane ... -> host; waiting`) go to stderr; -q/--quiet or FLEET_QUIET=1 drops them.
Warnings, errors, fallbacks and `fleet: FLEET-ERROR` lines are never dropped.
"""

from __future__ import annotations

import json
import os
import sys

SCHEMA_VERSION = 1

_state: dict = {"command": None, "fields": None, "envelope": False, "quiet": False, "emitted": False, "payload": None,
                "json": False}


def configure(command: str | None, fields: str | None = None, envelope: bool = False, quiet: bool = False,
              wants_json: bool = False) -> None:
    _state.update(command=command, fields=[f.strip() for f in fields.split(",") if f.strip()] if fields else None,
                  envelope=envelope, quiet=quiet, emitted=False, payload=None, json=wants_json or envelope)


def command() -> str | None:
    return _state["command"]


def wants_json() -> bool:
    """The caller asked for JSON (so even a usage error answers in JSON)."""
    return bool(_state["json"])


def add_json_args(p) -> None:
    """--json, --fields and --envelope on a subcommand's parser."""
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--fields", metavar="A,B", help="with --json: keep only these keys (dotted for nested, e.g. lane.id); "
                   "implies --json")
    p.add_argument("--envelope", action="store_true",
                   help="--json wrapped as {schema_version, command, ok, exit, data}; implies --json")


def setup_from_args(args, command: str) -> None:
    """Apply --fields / --envelope / --quiet from parsed args; --fields and --envelope imply --json."""
    fields, envelope = getattr(args, "fields", None), getattr(args, "envelope", False)
    if (fields or envelope) and hasattr(args, "json"):
        args.json = True
    configure(command, fields, envelope, getattr(args, "quiet", False), bool(getattr(args, "json", False)))


# ---------- notes on stderr ----------

def quiet() -> bool:
    return bool(_state["quiet"]) or os.environ.get("FLEET_QUIET", "") not in ("", "0")


def note(msg: str) -> None:
    """A line that always shows: a warning, a fallback, an error, something left to clean up."""
    print(f"fleet: {msg}", file=sys.stderr, flush=True)


def info(msg: str) -> None:
    """A progress line (what fleet is doing); -q/--quiet and FLEET_QUIET=1 drop it."""
    if not quiet():
        note(msg)


# ---------- terminal ----------

def plain() -> bool:
    """Not a terminal (a pipe, a file, an agent's shell) or TERM=dumb: no boxes, no colour, no key legends."""
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    return not tty or os.environ.get("TERM") == "dumb"


def no_color() -> bool:
    return bool(os.environ.get("NO_COLOR")) or os.environ.get("TERM") == "dumb"


# ---------- JSON ----------

def _pick(obj, path: list[str]):
    for key in path:
        if not isinstance(obj, dict) or key not in obj:
            return _MISSING
        obj = obj[key]
    return obj


_MISSING = object()


def _select_one(obj: dict, fields: list[str], missing: set[str]) -> dict:
    out: dict = {}
    for f in fields:
        path = f.split(".")
        val = _pick(obj, path)
        if val is _MISSING:
            missing.add(f)
            continue
        cur = out
        for key in path[:-1]:
            cur = cur.setdefault(key, {})
        cur[path[-1]] = val
    return out


def select(obj, fields: list[str] | None):
    """Keep only `fields` of a dict, or of each dict in a list. Says on stderr which names matched nothing."""
    if not fields or not isinstance(obj, (dict, list)):
        return obj
    missing: set[str] = set()
    if isinstance(obj, dict):
        res = _select_one(obj, fields, missing)
        keys = set(obj)
    else:
        items = [x for x in obj if isinstance(x, dict)]
        res = [_select_one(x, fields, set()) if isinstance(x, dict) else x for x in obj]
        keys = {k for x in items for k in x}
        missing = {f for f in fields if items and all(_pick(x, f.split(".")) is _MISSING for x in items)}
    if missing:
        avail = ", ".join(sorted(keys)[:40]) or "none"
        note(f"--fields: no {', '.join(sorted(missing))} here (fields: {avail})")
    return res


def emit_json(obj) -> None:
    """Print a command's JSON result (with --fields applied). With --envelope it's held until the exit code is known."""
    obj = select(obj, _state["fields"])
    _state["emitted"] = True
    if _state["envelope"]:
        _state["payload"] = obj
        return
    print(json.dumps(obj, indent=2, default=str), flush=True)


_TRANSIENT_STATES = {"nothing_fits", "timeout"}


def finish(rc: int) -> None:
    """With --envelope, print the envelope now that the exit code is known."""
    if not _state["envelope"]:
        return
    payload = _state["payload"]
    env = {"schema_version": SCHEMA_VERSION, "command": _state["command"], "ok": rc == 0, "exit": rc, "data": payload}
    if isinstance(payload, dict) and payload.get("fleet_error"):
        state = payload.get("state") if isinstance(payload.get("state"), str) else str(payload.get("fleet_error"))
        why = payload.get("why") or payload.get("error") or payload.get("reason") or state
        env["error"] = {"code": f"FLEET_{str(state).upper()}", "message": str(why).strip().splitlines()[0] if str(why).strip() else state,
                        "fix": "run the command locally; the fleet is optional", "transient": state in _TRANSIENT_STATES}
    print(json.dumps(env, indent=2, default=str), flush=True)
    _state["envelope"] = False  # once


def error_json(rc: int, code: str, message: str, fix: str | None) -> None:
    """A command failed before it had a result: the same error object, envelope or not."""
    print(json.dumps({"schema_version": SCHEMA_VERSION, "command": _state["command"], "ok": False, "exit": rc,
                      "error": {"code": code, "message": message, "fix": fix, "transient": False}},
                     indent=2, default=str), flush=True)
    _state["envelope"] = False
