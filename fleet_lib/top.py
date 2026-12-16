"""fleet top: a live, interactive board across every repo and machine.

Keys: ↑/↓ or j/k select · enter attach to a lane / approve a proposal · a approve all
d drain now · A toggle auto-drain · c collect lane · x stop lane · X reject proposal
i insights on/off · r refresh · q quit
"""

from __future__ import annotations

import os
import select
import sys
import threading
import time

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import board, config, drain, lanes, queue

HELP = "↑↓ select · enter attach/approve · a approve all · d drain · A auto-drain · c collect · x stop · X reject · i insights · r refresh · q quit"
STATE_STYLE = {"running": "cyan", "starting": "blue", "done": "green", "failed": "red", "lost": "yellow",
               "stopped": "grey50", "proposed": "magenta", "approved": "bold magenta", "collected": "grey50"}


def bar(used: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "·" * width
    filled = min(width, round(width * used / total))
    return "█" * filled + "░" * (width - filled)


def _age(ts: float | None) -> str:
    if not ts:
        return ""
    s = int(time.time() - ts)
    return f"{s // 60}m" if s < 3600 else f"{s // 3600}h{(s % 3600) // 60:02d}"


def rows(snap: dict) -> list[dict]:
    out = []
    for x in snap["lanes"]:
        out.append({"kind": "lane", "id": x["id"], "repo": x["repo_name"], "where": x["host"], "state": x["state"],
                    "age": _age(x.get("created_ts")), "title": x["title"]})
    for p in snap["queue"]:
        out.append({"kind": "proposal", "id": p["id"], "repo": p["repo_name"], "where": f"p{p['priority']}",
                    "state": p["state"], "age": _age(p.get("created_ts")), "title": p["job"]["title"], "note": p.get("note", "")})
    for x in snap.get("recent", [])[-6:]:
        out.append({"kind": "lane", "id": x["id"], "repo": x["repo_name"], "where": x["host"],
                    "state": x["state"] if x["state"] != "collected" else f"collected:{x.get('outcome', '')}",
                    "age": _age(x.get("created_ts")), "title": x["title"]})
    return out


def render(snap: dict, sel: int = 0, msg: str = "", show_insights: bool = True, auto: bool = False) -> Group:
    t = snap["totals"]
    d = snap["driver"]
    head = Text.assemble(
        ("mac-fleet ", "bold"),
        f"· {len([w for w in snap['workers'] if w['reachable']])}/{len(snap['workers'])} workers up · ",
        (f"{t['running']}/{t['capacity']} lanes ", "bold"), f"{bar(t['running'], t['capacity'])} · ",
        f"{t['approved']} approved, {t['proposed']} proposed · auto-drain ",
        ("ON" if auto else "off", "bold green" if auto else "grey50"),
        f" · {time.strftime('%H:%M:%S')}",
    )
    sess = ", ".join(f"{r} {n}" for r, n in sorted(d["sessions_by_repo"].items(), key=lambda kv: -kv[1])) or "none"
    load_style = "red" if d["load_ratio"] >= 0.8 or d["mem_free_pct"] <= 15 else "green"
    this_mac = Text.assemble(("This Mac  ", "bold"), (f"load {d['load_ratio']:.2f}×cpus · {d['mem_free_pct']:.0f}% mem free", load_style),
                             f" · agent sessions: {sess}")

    wt = Table(expand=True, box=None, pad_edge=False, header_style="bold")
    for col in ("WORKER", "LANES", "", "MEM FREE", "LOAD", "LINK", "POWER", "CPU", "ORBSTACK"):
        wt.add_column(col)
    for w in snap["workers"]:
        if not w["reachable"]:
            wt.add_row(Text(w["name"], "red"), "down", "", "", "", "", "", "", Text((w.get("error") or "")[:30], "red"))
            continue
        wt.add_row(w["name"], f"{w['lanes_running']}/{w['lanes_capacity']}", bar(w["lanes_running"], w["lanes_capacity"]),
                   f"{w['mem_free_pct'] or 0:.0f}%", f"{w['load1'] or 0:.1f}", w["link"] or "?",
                   "AC" if w["on_ac"] else Text("battery", "yellow"),
                   f"{w['cpu_speed_limit'] or 100:.0f}%" if (w["cpu_speed_limit"] or 100) >= 100 else Text(f"{w['cpu_speed_limit']:.0f}%", "yellow"),
                   "up" if w["docker"] else Text("down", "grey50"))

    rt = Table(expand=True, box=None, pad_edge=False, header_style="bold")
    for col in ("REPO", "SESSIONS HERE", "LANES", "APPROVED", "PROPOSED", "CAP", "PRIORITY"):
        rt.add_column(col)
    for r in snap["repos"]:
        rt.add_row(r["repo"], str(r["sessions_here"] or ""), str(r["lanes_running"] or ""), str(r["approved"] or ""),
                   str(r["proposed"] or ""), str(r["max_lanes"] or "–"), str(r["priority"]))

    items = rows(snap)
    sel = max(0, min(sel, len(items) - 1)) if items else 0
    jt = Table(expand=True, box=None, pad_edge=False, header_style="bold")
    for col in ("", "ID", "REPO", "WHERE", "STATE", "AGE", "WHAT"):
        jt.add_column(col)
    for i, r in enumerate(items):
        style = "reverse" if i == sel else ""
        what = r["title"][:56] + (f"  [{r['note'][:40]}]" if r.get("note") else "")
        jt.add_row("›" if i == sel else " ", r["id"], r["repo"], r["where"],
                   Text(r["state"], STATE_STYLE.get(r["state"].split(":")[0], "")), r["age"], what, style=style)
    if not items:
        jt.add_row("", "", "", "", "", "", Text("No lanes or proposals. `fleet audit --propose` in a repo to add some.", "grey50"))

    parts = [head, Panel(this_mac, padding=(0, 1)), Panel(wt, title="Workers", title_align="left"),
             Panel(rt, title="Repos", title_align="left"), Panel(jt, title="Lanes and queue", title_align="left")]
    if snap.get("engines"):
        mt = Text()
        for e in snap["engines"]:
            mt.append(f"{e['host']}: {e['phase']}", "bold")
            if e["waiting_handoff"]:
                mt.append(f" · waiting on handoff from {', '.join(e['waiting_handoff'])}", "yellow")
            if e["waiting_resume"]:
                mt.append(f" · resume on OrbStack: {', '.join(e['waiting_resume'])}", "cyan")
            mt.append("\n")
        parts.insert(2, Panel(mt, title="Docker Desktop → OrbStack", title_align="left"))
    if show_insights and snap.get("insights"):
        it = Text()
        for ins in snap["insights"][:4]:
            it.append(("▲ " if ins["severity"] == "warn" else "· "), "yellow" if ins["severity"] == "warn" else "grey50")
            it.append(f"{ins['title']}: ", "bold")
            it.append(f"{ins['evidence']}\n  → {ins['suggestion']}\n")
        parts.append(Panel(it, title="Parallelism insights (24h)", title_align="left"))
    parts.append(Text(msg, "bold yellow") if msg else Text(HELP, "grey50"))
    return Group(*parts)


def _cols(rows: list[tuple]) -> list[str]:
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return ["  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows]


def plain(snap: dict) -> str:
    """The board as plain text for pipes, files and agents: same facts as render(), no boxes, bars, colour or keys."""
    t, d = snap["totals"], snap["driver"]
    up = [w for w in snap["workers"] if w["reachable"]]
    lines = [f"mac-fleet: {len(up)}/{len(snap['workers'])} workers up, {t['running']}/{t['capacity']} lanes running, "
             f"{t['approved']} approved, {t['proposed']} proposed, auto-drain {'on' if snap.get('auto_drain') else 'off'}"]
    sess = ", ".join(f"{r} {n}" for r, n in sorted(d["sessions_by_repo"].items(), key=lambda kv: -kv[1])) or "none"
    lines.append(f"this Mac: load {d['load_ratio']:.2f}x cpus, {d['mem_free_pct']:.0f}% mem free, agent sessions: {sess}")
    if snap["workers"]:
        rows_ = [("WORKER", "LANES", "MEM FREE", "LOAD", "LINK", "POWER", "CPU", "ORBSTACK")]
        for w in snap["workers"]:
            if not w["reachable"]:
                rows_.append((w["name"], "down", "", "", "", "", "", (w.get("error") or "")[:40]))
                continue
            rows_.append((w["name"], f"{w['lanes_running']}/{w['lanes_capacity']}", f"{w['mem_free_pct'] or 0:.0f}%",
                          f"{w['load1'] or 0:.1f}", w["link"] or "?", "AC" if w["on_ac"] else "battery",
                          f"{w['cpu_speed_limit'] or 100:.0f}%", "up" if w["docker"] else "down"))
        lines += [""] + _cols(rows_)
    if snap["repos"]:
        rows_ = [("REPO", "SESSIONS", "LANES", "APPROVED", "PROPOSED", "CAP", "PRIORITY")]
        for r in snap["repos"]:
            rows_.append((r["repo"], r["sessions_here"] or "", r["lanes_running"] or "", r["approved"] or "",
                          r["proposed"] or "", r["max_lanes"] or "-", r["priority"]))
        lines += [""] + _cols(rows_)
    items = rows(snap)
    if items:
        rows_ = [("ID", "REPO", "WHERE", "STATE", "AGE", "WHAT")]
        for r in items:
            rows_.append((r["id"], r["repo"], r["where"], r["state"], r["age"],
                          r["title"][:56] + (f"  [{r['note'][:40]}]" if r.get("note") else "")))
        lines += [""] + _cols(rows_)
    else:
        lines += ["", "No lanes or proposals. `fleet audit --propose` in a repo to add some."]
    for e in snap.get("engines") or []:
        extra = ([f"waiting on handoff from {', '.join(e['waiting_handoff'])}"] if e["waiting_handoff"] else []) + \
                ([f"resume on OrbStack: {', '.join(e['waiting_resume'])}"] if e["waiting_resume"] else [])
        lines.append(f"Docker Desktop -> OrbStack on {e['host']}: {e['phase']}" + (f"; {'; '.join(extra)}" if extra else ""))
    if snap.get("insights"):
        lines.append("")
        for ins in snap["insights"][:4]:
            lines.append(f"{'WARN' if ins['severity'] == 'warn' else 'info'} {ins['title']}: {ins['evidence']}")
            lines.append(f"  -> {ins['suggestion']}")
    return "\n".join(lines)


def action_for(key: str, row: dict | None) -> str | None:
    """Pure key → action mapping, so it can be tested without a terminal."""
    simple = {"q": "quit", "k": "up", "UP": "up", "j": "down", "DOWN": "down", "a": "approve_all", "d": "drain",
              "A": "toggle_auto", "i": "toggle_insights", "r": "refresh"}
    if key in simple:
        return simple[key]
    if row is None:
        return None
    if key == "ENTER":
        if row["kind"] == "lane":
            return "attach"
        return "approve" if row["state"] == "proposed" else None
    if key == "c" and row["kind"] == "lane" and row["state"] in ("done", "failed", "stopped", "lost"):
        return "collect"
    if key == "x" and row["kind"] == "lane" and row["state"] in lanes.ACTIVE:
        return "confirm_stop"
    if key == "X" and row["kind"] == "proposal":
        return "confirm_reject"
    return None


class App:
    def __init__(self, cfg: config.Config, interval: float = 5, probe_every: float = 20):
        self.cfg, self.interval, self.probe_every = cfg, interval, probe_every
        self.auto, self.show_insights = cfg.auto_drain, True
        self.sel, self.msg, self.confirm = 0, "", None
        self.snap = board.snapshot(cfg, fresh=False, with_insights=True)
        self.last_probe = time.time()
        self.stop_flag = threading.Event()
        self.busy = threading.Lock()

    # background refresh + optional auto-drain
    def refresher(self) -> None:
        while not self.stop_flag.wait(self.interval):
            self.refresh(fresh=time.time() - self.last_probe >= self.probe_every)

    def refresh(self, fresh: bool = False) -> None:
        with self.busy:
            try:
                if self.auto and self.snap["totals"]["approved"] and self.snap["totals"]["free"]:
                    rep = drain.drain(self.cfg)
                    if rep["dispatched"]:
                        self.msg = f"auto-drain started {len(rep['dispatched'])} lane(s)"
                    fresh = False  # drain just probed
                self.snap = board.snapshot(self.cfg, fresh=fresh, with_insights=self.show_insights)
                if fresh:
                    self.last_probe = time.time()
            except Exception as e:  # keep the board alive; show the error
                self.msg = f"refresh failed: {e}"

    def do(self, action: str, live: Live) -> bool:
        items = rows(self.snap)
        row = items[self.sel] if items and self.sel < len(items) else None
        try:
            if action == "quit":
                return False
            if action == "up":
                self.sel = max(0, self.sel - 1)
            elif action == "down":
                self.sel = min(max(0, len(items) - 1), self.sel + 1)
            elif action == "refresh":
                self.msg = "refreshing…"
                threading.Thread(target=self.refresh, kwargs={"fresh": True}, daemon=True).start()
            elif action == "toggle_auto":
                self.auto = not self.auto
                self.msg = f"auto-drain {'on' if self.auto else 'off'} (this session; set auto_drain in fleet.toml to keep it)"
            elif action == "toggle_insights":
                self.show_insights = not self.show_insights
            elif action == "approve_all":
                n = len(queue.approve_ids(self.cfg))
                self.msg = f"approved {n} proposal(s)"
            elif action == "approve":
                queue.approve_ids(self.cfg, [row["id"]])
                self.msg = f"approved {row['id']}"
            elif action == "drain":
                self.msg = "draining…"

                def run_drain():
                    with self.busy:
                        rep = drain.drain(self.cfg)
                    self.msg = f"drain: started {len(rep['dispatched'])}, held {len(rep['held'])}, skipped {len(rep['skipped'])}"
                    self.refresh()
                threading.Thread(target=run_drain, daemon=True).start()
            elif action == "collect":
                res = lanes.collect(self.cfg, row["id"])
                self.msg = f"{res['branch']}: {len(res['commits'])} commit(s), {res['diffstat'] or 'no changes'}"
            elif action == "confirm_stop":
                self.confirm = ("stop", row["id"])
                self.msg = f"Stop lane {row['id']}? y/n"
            elif action == "confirm_reject":
                self.confirm = ("reject", row["id"])
                self.msg = f"Reject {row['id']}? y/n"
            elif action == "attach":
                live.stop()
                _restore()
                lanes.attach(row["id"])
                _cbreak()
                live.start(refresh=True)
                self.msg = f"detached from {row['id']}"
            if action in ("approve_all", "approve", "collect"):
                self.refresh()
        except Exception as e:  # noqa: BLE001
            self.msg = f"{action} failed: {e}"
        return True

    def answer(self, key: str) -> None:
        kind, target = self.confirm
        self.confirm = None
        if key not in ("y", "Y"):
            self.msg = "cancelled"
            return
        try:
            if kind == "stop":
                lanes.stop(self.cfg, target)
                self.msg = f"stopped {target}"
            else:
                queue.reject(self.cfg, target, "rejected from fleet top")
                self.msg = f"rejected {target}"
            self.refresh()
        except Exception as e:  # noqa: BLE001
            self.msg = f"{kind} failed: {e}"


_saved = None


def _cbreak() -> None:
    import termios
    import tty
    global _saved
    fd = sys.stdin.fileno()
    _saved = termios.tcgetattr(fd)
    tty.setcbreak(fd)


def _restore() -> None:
    import termios
    if _saved is not None:
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _saved)


def _read_key(timeout: float) -> str | None:
    r, _, _ = select.select([sys.stdin], [], [], timeout)
    if not r:
        return None
    ch = os.read(sys.stdin.fileno(), 1).decode(errors="ignore")
    if ch == "\x1b":
        seq = os.read(sys.stdin.fileno(), 2).decode(errors="ignore") if select.select([sys.stdin], [], [], 0.05)[0] else ""
        return {"[A": "UP", "[B": "DOWN"}.get(seq, "ESC")
    if ch in ("\r", "\n"):
        return "ENTER"
    return ch


def run(cfg: config.Config, once: bool = False, interval: float = 5) -> int:
    from . import out
    console = Console(no_color=out.no_color() or None)
    if once or not sys.stdin.isatty() or out.plain():
        snap = board.snapshot(cfg, fresh=False, with_insights=True)
        if out.plain():
            print(plain(snap))
        else:
            console.print(render(snap, auto=cfg.auto_drain))
        return 0
    app = App(cfg, interval=interval)
    threading.Thread(target=app.refresher, daemon=True).start()
    _cbreak()
    try:
        with Live(render(app.snap, app.sel, app.msg, app.show_insights, app.auto), console=console,
                  screen=True, auto_refresh=False) as live:
            while True:
                key = _read_key(1.0)
                if key:
                    if app.confirm:
                        app.answer(key)
                    else:
                        items = rows(app.snap)
                        row = items[app.sel] if items and app.sel < len(items) else None
                        action = action_for(key, row)
                        if action and not app.do(action, live):
                            break
                live.update(render(app.snap, app.sel, app.msg, app.show_insights, app.auto), refresh=True)
    finally:
        app.stop_flag.set()
        _restore()
    return 0
