"""How much of a Claude plan's weekly (and, where the plan has one, 5-hour) limit is used.

The only documented source is the JSON Claude Code hands its status line command: `rate_limits.five_hour` and
`rate_limits.seven_day`, each with `used_percentage` (0-100) and `resets_at` (Unix seconds). Either may be
missing. `fleet usage record` is that status line command: it keeps the reading and prints one short line.
`fleet usage` reads what was kept; it asks nobody.

A session left idle repeats the reading of its last answer, so a later line can be an older truth. Within one
window use only grows, so the highest reading of the newest window counts. If Anthropic lowers someone's use
partway through a window, this shows too much until that window ends, never too little.
"""

from __future__ import annotations

import fcntl
import json
import math
import re
import time
from pathlib import Path

from . import config

WINDOWS = {"seven_day": ("week", 7 * 86400), "five_hour": ("5-hour", 5 * 3600)}
SAME_WINDOW_S = 1800  # two readings whose reset times are this close are of one window
PACE_AFTER_S = {"seven_day": 6 * 3600, "five_hour": 900}  # too early in a window, a pace says nothing
KEEP_S = 35 * 86400
REPEAT_S = 600  # an unchanged reading is kept again after this long, to show it is still true
PRUNE_BYTES = 1_000_000
ACCOUNT = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def _dir() -> Path:
    return config.STATE / "usage"


def _file(account: str) -> Path:
    if not ACCOUNT.fullmatch(account):
        raise ValueError(f"bad account name {account!r}: use lowercase letters, digits and dashes")
    return _dir() / f"{account}.jsonl"


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse(payload) -> dict:
    """{window: {"pct", "resets_at"}} from a status line payload; {} when it has no limits (yet)."""
    limits = payload.get("rate_limits") if isinstance(payload, dict) else None
    found = {}
    for key in WINDOWS:
        w = limits.get(key) if isinstance(limits, dict) else None
        if isinstance(w, dict) and _number(w.get("used_percentage")) and _number(w.get("resets_at")):
            found[key] = {"pct": float(w["used_percentage"]), "resets_at": int(w["resets_at"])}
    return found


def readings(account: str) -> list[dict]:
    try:
        lines = _file(account).read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue  # a line cut off by a crash
        if isinstance(r, dict) and _number(r.get("ts")) and isinstance(r.get("windows"), dict):
            rows.append(r)
    return rows


def record(payload, account: str = "me", now: float | None = None) -> dict:
    """Keep the reading in this payload; returns its windows. Several sessions may do this at once."""
    now = time.time() if now is None else now
    windows = parse(payload)
    path = _file(account)
    if not windows:
        return windows
    path.parent.mkdir(parents=True, exist_ok=True)
    with (path.parent / f"{account}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = readings(account)
        if any(r["windows"] == windows and now - r["ts"] < REPEAT_S for r in rows[-20:]):
            return windows
        row = {"ts": round(now, 1), "windows": windows}
        if path.exists() and path.stat().st_size > PRUNE_BYTES:
            keep = [r for r in rows if now - r["ts"] < KEEP_S] + [row]
            tmp = path.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(r) + "\n" for r in keep))
            tmp.replace(path)
        else:
            torn = path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n")
            with path.open("a") as f:
                f.write(("\n" if torn else "") + json.dumps(row) + "\n")
    return windows


def _window(rows: list[dict], key: str, now: float) -> dict | None:
    seen = [(r["ts"], r["windows"][key]) for r in rows if isinstance(r["windows"].get(key), dict)
            and _number(r["windows"][key].get("pct")) and _number(r["windows"][key].get("resets_at"))]
    if not seen:
        return None
    resets = max(w["resets_at"] for _, w in seen)
    mine = [(ts, w["pct"]) for ts, w in seen if resets - w["resets_at"] <= SAME_WINDOW_S]
    pct = max(p for _, p in mine)
    at = max(ts for ts, p in mine if p == pct)
    label, length = WINDOWS[key]
    out = {"window": label, "used_pct": pct, "left_pct": max(0.0, 100 - pct), "resets_at": resets, "read_at": at,
           "age_s": max(0, round(now - at)), "ended": now >= resets, "pct_per_day": None, "at_reset_pct": None,
           "runs_out_at": None}
    elapsed = at - (resets - length)
    if not out["ended"] and elapsed >= PACE_AFTER_S[key]:
        rate = pct / elapsed
        out["pct_per_day"] = round(rate * 86400, 1)
        out["at_reset_pct"] = round(rate * length, 1)
        if rate and out["at_reset_pct"] > 100:
            out["runs_out_at"] = round(at + (100 - min(pct, 100)) / rate)
    return out


def accounts() -> list[str]:
    return sorted(p.stem for p in _dir().glob("*.jsonl") if ACCOUNT.fullmatch(p.stem)) if _dir().is_dir() else []


def report(account: str | None = None, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    out = []
    for name in [account] if account else accounts():
        rows = readings(name)
        out.append({"account": name, "windows": {k: _window(rows, k, now) for k in WINDOWS}})
    return out


def _when(ts: float) -> str:
    t = time.localtime(ts)
    return f"{time.strftime('%a %b', t)} {t.tm_mday} {time.strftime('%H:%M', t)}"


def _ago(s: float) -> str:
    return "just now" if s < 90 else f"{s / 60:.0f} min ago" if s < 5400 else f"{s / 3600:.0f} h ago" if s < 172800 \
        else f"{s / 86400:.0f} days ago"


def status_line(windows: dict) -> str:
    return " · ".join(f"{WINDOWS[k][0]} {windows[k]['pct']:.0f}% (resets {_when(windows[k]['resets_at'])})"
                      for k in WINDOWS if k in windows)


def text(found: list[dict]) -> str:
    lines = []
    for a in found:
        shown = [w for w in a["windows"].values() if w]
        lines.append(a["account"] + ("" if shown else "  no readings yet"))
        for w in shown:
            if w["ended"]:
                lines.append(f"  {w['window']:<7} reset {_when(w['resets_at'])}; no reading since "
                             f"(was {w['used_pct']:.0f}%)")
                continue
            lines.append(f"  {w['window']:<7} {w['used_pct']:.0f}% used, {w['left_pct']:.0f}% left · resets "
                         f"{_when(w['resets_at'])} · read {_ago(w['age_s'])}")
            if w["runs_out_at"]:
                lines.append(f"          at this pace it runs out {_when(w['runs_out_at'])}, before the reset")
            elif w["at_reset_pct"] is not None:
                pace = f"{w['pct_per_day']:.0f}% a day, " if w["window"] == "week" else ""
                lines.append(f"          pace: {pace}about {w['at_reset_pct']:.0f}% by the reset")
    return "\n".join(lines)
