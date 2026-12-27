"""`fleet doctor --fix`, `--pin` and `--unpin`: the only parts of the doctor that change anything.

Every change waits its turn: one fix at a time (the fix lock), no worker with a lane on it (its update
lock, which placement reads), nothing under a running serial-build driver. One child process does all
of a worker's steps and holds the worker's lock, so killing the fix never frees a worker mid-change.
Each previous version is written to <state>/versions/history.jsonl before it is replaced.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import config, fairshare, lanes, local, mesh, probe, remote, semver, update, versions, waitroom
from .wait import parse_duration
from .versions import NAMES, Row

# The child that changes one worker; tests put a harness here.
CHILD = [sys.executable, "-c", "import sys; from fleet_lib import fix; sys.exit(fix.child(sys.argv[1]))"]
REEXEC = "FLEET_FIX_RESTARTED"  # set once, so a fix never restarts twice on new code
PIN_NAMES = {"lane": "lane-runner", "lane-runner": "lane-runner", "claude-code": "claude-code",
             "fleet-plugin": "fleet-plugin", "serial-build": "serial-build", "fleet": "fleet"}
SHOWN = {"lane-runner": "lane"}  # the name `--pin` takes, where it differs from the row's
NOAUTO = "env.DISABLE_AUTOUPDATER in ~/.claude/settings.json"

# Headless `claude -p` processes and the folder each works in: how a running serial-build driver is seen.
DRIVERS_PL = r"""
use strict; use warnings;
my @ps = qx(ps -axo pid=,args=);
exit 3 if $? != 0;
for (@ps) {
  my ($pid, $args) = /^\s*(\d+)\s+(.*)$/ or next;
  my ($exe) = split /\s+/, $args;
  next unless $exe =~ m{(?:^|/)claude$} || $exe =~ m{/claude/versions/};
  next unless $args =~ /\s(?:-p|--print)(?:\s|$)/;
  my ($cwd) = map { /^n(.*)/ ? $1 : () } split /\n/, qx(LC_ALL=en_US.UTF-8 lsof -a -d cwd -p $pid -Fn 2>/dev/null);
  $cwd =~ s/\\x([0-9a-f]{2})/chr hex $1/ge if defined $cwd;  # how lsof writes an accent without that locale
  print "driver\t", (defined $cwd ? $cwd : ""), "\n";
}
"""

# Edits one JSON file in place, keeping everything else: argv[0] is the file, then an operation.
EDIT_PL = r"""
use strict; use warnings; use JSON::PP; use File::Basename; use File::Path qw(make_path);
my ($file, $op, $name, $value) = @ARGV;
exit 0 if $op eq "market" && !-e $file;
make_path(dirname($file));
my $j = {};
if (open(my $f, "<", $file)) { local $/; $j = JSON::PP->new->utf8->decode(<$f>) }
if ($op eq "noauto") { if ($value) { $j->{env}{DISABLE_AUTOUPDATER} = "1" } else { delete $j->{env}{DISABLE_AUTOUPDATER} } }
elsif ($op eq "market") {
  my $v = $value ? JSON::PP::true : JSON::PP::false;
  if ($j->{extraKnownMarketplaces}) { $j->{extraKnownMarketplaces}{$name}{autoUpdate} = $v if $j->{extraKnownMarketplaces}{$name} }
  elsif ($j->{$name}) { $j->{$name}{autoUpdate} = $v }
}
open(my $o, ">", "$file.fleet-tmp") or die "can't write $file: $!";
print $o JSON::PP->new->utf8->pretty->canonical->encode($j) or die "can't write $file: $!";
close $o or die "can't write $file: $!";
chmod((stat($file))[2] & 07777, "$file.fleet-tmp") if -e $file;
rename("$file.fleet-tmp", $file) or die "can't replace $file: $!";
"""

# Works on a marketplace's clone, which Claude Code keeps on its branch and installs from. MODE:
#   find     only see that the commit `put` needs is there
#   put      check out the commit whose plugin.json has version $WANT, install the plugin from it, go back
#   restore  only put the clone back where it was, when an earlier run was cut off
# Where the clone was is written into its .git folder before anything moves, and every run starts by going back there,
# so a run cut off at any point (a restart, a lost connection) is repaired by the next. Git only ever runs in $CLONE.
CLONE_SH = r"""
set -e
[ -e "$CLONE/.git" ] || { [ "$MODE" = restore ] && exit 0; echo "this marketplace has no git history to take $WANT from" >&2; exit 1; }
g() { git -C "$CLONE" "$@"; }
dir=$(g rev-parse --absolute-git-dir)
mark="$dir/fleet-put-back"
if [ -s "$mark" ]; then
  rm -f "$dir/index.lock" "$dir/HEAD.lock" "$dir/shallow.lock"
  g checkout -q -f "$(cat "$mark")" --
  rm -f "$mark"
fi
[ "$MODE" != restore ] || exit 0
{ g symbolic-ref -q --short HEAD || g rev-parse HEAD; } >"$mark.new"
mv "$mark.new" "$mark"
back() { rc=$?; trap - EXIT; g checkout -q "$(cat "$mark")" -- && rm -f "$mark" || rc=1; exit "$rc"; }
trap back EXIT
trap 'exit 1' HUP INT TERM
[ "$(g rev-parse --is-shallow-repository)" != true ] || g fetch -q --unshallow
src=$(perl -MJSON::PP -e 'local $/; open F, "<", "$ARGV[0]/.claude-plugin/marketplace.json" or die "no marketplace.json\n";
  my ($p) = grep { $_->{name} eq $ARGV[1] } @{decode_json(<F>)->{plugins}}; die "this marketplace no longer lists $ARGV[1]\n" unless $p;
  my $s = $p->{source}; die "its source is not a folder\n" if ref $s; utf8::encode($s); print $s' "$CLONE" "$NAME")
file="${src#./}"; file="${file%/}/.claude-plugin/plugin.json"; file="${file#/}"
found=
for c in $(g log --format=%H -- "$file"); do
  if g show "$c:$file" 2>/dev/null | perl -MJSON::PP -e 'local $/; my $j = eval { decode_json(<STDIN>) };
    exit(($j && ($j->{version} || "") eq $ENV{WANT}) ? 0 : 1)'; then found=$c; break; fi
done
[ -n "$found" ] || { echo "no commit of this marketplace has version $WANT" >&2; exit 1; }
[ "$MODE" = put ] || exit 0
g checkout -q "$found" --
cd "$PROJECT"
claude plugin update "$ID" -s "$SCOPE" -y --json </dev/null
"""


class Failed(Exception):
    pass


class Skipped(Exception):
    """Nothing was changed, and nothing went wrong."""


def say(msg: str) -> None:
    print(msg, flush=True)


def mac_name(mac: str) -> str:
    return "this Mac" if mac == config.DRIVER else mac


def label(row: Row) -> str:
    folder = f" in {row.project}" if row.project.startswith("/") and row.scope not in versions.PER_MAC else ""
    # Which install, where one plugin can have several.
    which = f" ({row.scope} scope)" if row.item == "serial-build" and row.scope not in ("", "project") else ""
    return f"{NAMES[row.item]}{folder}{which} on {mac_name(row.mac)}"


# ---------- running things on one Mac ----------

def sh(mac: str, script: str, env: dict[str, str] | None = None, timeout: float = 600) -> subprocess.CompletedProcess:
    """A sh script on this Mac or a worker, with claude on PATH."""
    head = 'PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"; export PATH\n'
    head += "".join(f"{k}={shlex.quote(v)}; export {k}\n" for k, v in (env or {}).items())
    if mac == config.DRIVER:
        return subprocess.run(["sh", "-s"], input=(head + script).encode(), capture_output=True, timeout=timeout,
                              cwd=Path.home())
    return remote.run_script(mac, head + script, timeout=timeout)


def check(mac: str, script: str, what: str, env: dict[str, str] | None = None, timeout: float = 600) -> str:
    try:
        res = sh(mac, script, env, timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise Failed(f"{what}: {type(e).__name__}") from e
    if res.returncode != 0:
        tail = (res.stderr.decode(errors="replace").strip() or res.stdout.decode(errors="replace").strip()).splitlines()
        raise Failed(f"{what}: {tail[-1][:200] if tail else f'exit {res.returncode}'}")
    return res.stdout.decode(errors="replace")


def drivers(mac: str) -> list[str] | None:
    """Folders with a headless `claude -p` at work, or None when the processes couldn't be listed."""
    try:
        res = sh(mac, f"perl - <<'FLEET_PERL'\n{DRIVERS_PL}FLEET_PERL\n", timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    return [x.partition("\t")[2] for x in res.stdout.decode(errors="replace").splitlines() if x.startswith("driver\t")]


def driver_in_the_way(row: Row) -> str | None:
    """Why this item waits for a driver, or None. Only plugins and Claude Code do."""
    if row.item not in ("fleet-plugin", "serial-build", "claude-code"):
        return None
    found = drivers(row.mac)
    if found is None:
        return "couldn't list the processes there to see whether a serial-build driver is running"
    if row.scope in ("project", "local") and row.project:
        root = os.path.realpath(row.project)
        found = [d for d in found if not d or os.path.realpath(d) == root or os.path.realpath(d).startswith(root + os.sep)]
    return f"a headless claude session (serial-build driver) is running in {found[0] or 'an unreadable folder'}" \
        if found else None


def fleet_in_use() -> str | None:
    """Why fleet's own code on this Mac must not change now."""
    for f in (config.STATE / "local-jobs").glob("*.json"):
        r = local._read_run(f)
        if r and local._pid_alive(r.get("pid")):
            return "a fleet run is working on this Mac"
    with lanes.lock():
        if fairshare.records():
            return "a `fleet test` run is live"
    for f in (config.STATE / "detached").glob("*/placer.pid"):
        try:
            if local._pid_alive(int(f.read_text())):
                return f"detached job {f.parent.name} is waiting"
        except (OSError, ValueError):
            continue
    return None


# ---------- history and held ----------

def record(entry: dict) -> None:
    versions.state_dir().mkdir(parents=True, exist_ok=True)
    with open(versions.state_dir() / "history.jsonl", "a") as f:
        f.write(json.dumps({"ts": int(time.time()), **entry}) + "\n")


def history() -> list[dict]:
    try:
        lines = (versions.state_dir() / "history.jsonl").read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def save_held(d: dict) -> None:
    versions.state_dir().mkdir(parents=True, exist_ok=True)
    tmp = versions.state_dir() / f".held.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(d, indent=2) + "\n")
    tmp.replace(versions.state_dir() / "held.json")


def set_held(row: Row, value: dict | None) -> None:
    """Under the fix lock, which its child inherits the protection of: one writer at a time."""
    d = versions.held()
    key = versions.row_key(row)
    if value is None:
        d.pop(key, None)
    else:
        d[key] = value
    save_held(d)


# ---------- one change ----------

def checkout_in_the_way() -> str | None:
    """Why fleet's checkout is left where it is: only a clean `main` is ever moved, forward or back."""
    st = update.checkout_state(config.ROOT, fetch=False)
    if st["dirty"]:
        return f"{config.ROOT} has uncommitted changes; left alone"
    if st["branch"] != "main":
        return f"{config.ROOT} is on {st['branch']}, not main; left alone"
    return None


def lane_read(mac: str) -> bytes:
    res = remote.run(mac, ["/bin/sh", "-c", "cat .fleet/bin/lane"], timeout=60)
    if res.returncode != 0:
        raise Failed("couldn't read the lane runner there to keep a copy")
    return res.stdout


def keep_lane(data: bytes) -> str:
    sha = hashlib.sha256(data).hexdigest()
    folder = versions.state_dir() / "lane"
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{sha}.{os.getpid()}"
    tmp.write_bytes(data)
    tmp.replace(folder / sha)
    return sha


def lane_install(mac: str, data: bytes) -> None:
    """Replace the lane runner there in one rename: a copy cut off leaves the old one."""
    script = ('t=.fleet/bin/.lane.new; cat > "$t" && [ "$(wc -c < "$t" | tr -d " ")" = "$1" ] '
              '&& chmod 755 "$t" && mv "$t" .fleet/bin/lane || { rm -f "$t"; exit 1; }')
    try:
        res = remote.run(mac, ["/bin/sh", "-c", script, "sh", str(len(data))], stdin=data, timeout=120)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise Failed(f"copying the lane runner: {type(e).__name__}") from e
    if res.returncode != 0:
        tail = res.stderr.decode(errors="replace").strip().splitlines()
        raise Failed(f"copying the lane runner failed: {tail[-1][:200] if tail else f'exit {res.returncode}'}")


def edit_json(mac: str, file: str, op: str, name: str, on: bool) -> None:
    check(mac, f'perl - "{file}" {op} {shlex.quote(name)} {"1" if on else "0"} <<\'FLEET_PERL\'\n{EDIT_PL}FLEET_PERL\n',
          f"editing {file}", timeout=60)


def look(row: Row) -> versions.Machine:
    """What is on this row's Mac at this moment: Claude Code and plugins update themselves, so a plan goes stale."""
    m = versions.read(row.mac, versions.project_dirs(config.load()) if row.mac == config.DRIVER else ())
    if m.unreachable:
        raise Failed(f"couldn't read what is there: {m.unreachable}")
    return m


def installed(row: Row, m: versions.Machine) -> str:
    if row.item == "claude-code":
        return m.claude
    return next((p.version for p in m.plugins if p.id == plugin_id(row) and (not row.scope or p.scope == row.scope)
                 and (row.scope in versions.PER_MAC or p.project == row.project)), "")


class Moved(Failed):
    """The item is no longer at the version it was just read at."""


def claude_install(mac: str, version: str, now: str) -> str:
    """Install `version` over `now`, unless it isn't `now` any more. Returns the version left there."""
    word = "$(claude --version </dev/null | sed -n '1s/ .*//p')"
    out = check(mac, f'[ "{word}" = "$NOW" ] || {{ echo fleet-moved; exit 0; }}\nclaude install "$V" </dev/null >&2 && '
                     f'echo "{word}"', f"claude install {version}", {"V": version, "NOW": now}).split()
    if out == ["fleet-moved"]:
        raise Moved("Claude Code there keeps changing version")
    return out[-1] if out else ""


def market_of(row: Row) -> dict | None:
    mp = (versions.FLEET_PLUGIN if row.item == "fleet-plugin" else versions.SERIAL_PLUGIN).partition("@")[2]
    return versions.read(row.mac).markets.get(mp)


def plugin_id(row: Row) -> str:
    return versions.FLEET_PLUGIN if row.item == "fleet-plugin" else versions.SERIAL_PLUGIN


def plugin_env(row: Row) -> dict[str, str]:
    return {"ID": plugin_id(row), "SCOPE": row.scope or "user", "PROJECT": row.project or "."}


def cloned(market: dict | None) -> bool:
    """Whether Claude Code made this marketplace's folder itself, by cloning it. Any other source may be a folder the
    user works in, and fleet runs no git there."""
    return bool(market) and market["source"] in ("github", "git")


def on_clone(row: Row, mode: str, market: dict | None, want: str = "") -> None:
    """CLONE_SH on the clone this plugin is installed from. Nothing to do when Claude Code keeps no clone of it."""
    if cloned(market):
        check(row.mac, CLONE_SH, f"putting {plugin_id(row)} {want} back" if mode == "put" else "its marketplace's clone",
              {**plugin_env(row), "MODE": mode, "CLONE": market["clone"], "NAME": plugin_id(row).partition("@")[0], "WANT": want})


def plugin_update(row: Row) -> None:
    mp = plugin_id(row).partition("@")[2]
    check(row.mac, f'cd "$PROJECT" && claude plugin marketplace update {mp} </dev/null && '
                   'claude plugin update "$ID" -s "$SCOPE" -y --json </dev/null',
          "claude plugin update", plugin_env(row))


def apply_fix(row: Row, up) -> str:
    """Bring one item to the latest, keeping what was there first. `row.version` becomes what was really there. Returns
    what its owner has to do before the undo works, or "". An item that could never be put back is left alone."""
    entry = {"mac": row.mac, "item": row.item, "project": row.project, "scope": row.scope, "to": row.latest}
    if row.item == "lane-runner":
        record({**entry, "from": keep_lane(lane_read(row.mac))})
        if up(argparse.Namespace(only=row.mac, plan=False, dry=False)):
            raise Failed("`fleet up` failed there; its output is above")
        return ""
    for last in (False, False, True):
        machine = look(row)
        now = installed(row, machine)
        newer = semver.compare(now, row.latest)
        if newer is None:
            raise Failed(f"its version just before the change couldn't be read ({now or 'nothing'})")
        if newer >= 0:
            raise Skipped(f"it updated itself to {now} meanwhile")
        row.version = now
        market = machine.markets.get(plugin_id(row).partition("@")[2])
        if row.item != "claude-code" and market:  # with no marketplace there is no latest either, so nothing is planned
            why = never_back(row, machine)
            try:
                on_clone(row, "find", market, now)
            except Failed as e:
                why = why or str(e)
            if why:
                raise Skipped(f"left alone, because {now} couldn't be put back: {why}")
        record({**entry, "from": now})
        if row.item != "claude-code":
            plugin_update(row)
            return setting_first(row, machine)
        try:
            left = claude_install(row.mac, row.latest, now)
        except Moved:
            if last:
                raise
            continue
        if not semver.at_least(left, row.latest):
            raise Failed(f"claude install ran, but `claude --version` there says {left or 'nothing'}")
        return setting_first(row, machine)


def apply_pin(row: Row, want: str) -> None:
    """Put `want` back on one Mac and hold it. Whatever refuses it refuses first; then `held.json` says what is held and
    which settings go off for it, before either is touched, so a pin killed midway can be repeated or undone."""
    turned: dict = {}
    if row.item == "lane-runner":
        want, put = lane_pin(row, want)
    elif row.item == "fleet":
        put = fleet_pin(row, want)
    else:
        machine = look(row)
        why = never_back(row, machine) or setting_first(row, machine)
        if why:
            raise Failed(why)
        mp = plugin_id(row).partition("@")[2]
        if row.item == "claude-code":
            turned = {} if machine.noauto else {"set_noauto": True}
        elif machine.markets[mp]["auto"]:
            turned = {"set_market": mp}

        def put() -> None:
            put_back(row, want, machine)

    before = versions.held().get(versions.row_key(row))
    earlier = {k: v for k, v in (before or {}).items() if k.startswith("set_")}  # what an earlier pin turned off
    set_held(row, {**earlier, **turned, "version": want})
    try:
        automatic(row, turned, False)  # first, so no update can land between putting the version back and holding it
        put()
    except Exception as e:
        try:
            automatic(row, turned, True)
        except Exception:  # the Mac is gone: the record stays, so `--unpin` can still turn them back on
            raise e from None
        set_held(row, before)
        raise


def pin_record(row: Row, now: str, to: str, **more) -> None:
    record({"mac": row.mac, "item": row.item, "project": row.project, "scope": row.scope, "from": now, "to": to, **more})


def lane_pin(row: Row, want: str):
    kept = list((versions.state_dir() / "lane").glob(f"{want}*")) if len(want) >= 12 else []
    if row.mac == config.DRIVER or len(kept) != 1:
        raise Failed(f"no lane runner {want[:12]} is kept under {versions.state_dir() / 'lane'}")

    def put() -> None:
        pin_record(row, keep_lane(lane_read(row.mac)), kept[0].name)
        lane_install(row.mac, kept[0].read_bytes())

    return kept[0].name, put


def fleet_pin(row: Row, want: str):
    commit = next((h["commit"] for h in reversed(history())
                   if h.get("item") == "fleet" and h.get("from") == want and h.get("commit")), None)
    if not commit:
        raise Failed(f"fleet doctor --fix never replaced fleet {want} here, so it has no commit to go back to")
    why = checkout_in_the_way()
    if why:
        raise Failed(why)
    own = update._git(config.ROOT, "rev-list", "--count", "@{u}..HEAD")
    if own.returncode != 0 or own.stdout.strip() != "0":
        raise Failed(f"main in {config.ROOT} has commits its upstream doesn't, or no upstream; putting it back would "
                     "take them off the branch, so it is left alone")

    def put() -> None:
        pin_record(row, row.version, want, commit=update._git(config.ROOT, "rev-parse", "HEAD").stdout.strip())
        res = update._git(config.ROOT, "reset", "--keep", commit, timeout=60)
        if res.returncode != 0:
            raise Failed(f"git reset --keep: {res.stderr.strip()[:200]}")

    return put


def put_back(row: Row, want: str, machine: versions.Machine) -> None:
    """Install Claude Code or a plugin at `want`, and see that it is there."""
    market = machine.markets.get(plugin_id(row).partition("@")[2])
    now = installed(row, look(row))
    if now != want:
        pin_record(row, now, want)
        if row.item == "claude-code":
            claude_install(row.mac, want, now)
        else:
            on_clone(row, "put", market, want)
        now = installed(row, look(row))
        if now != want:
            raise Failed(f"{want} was put back, but {now or 'nothing'} is there")
    elif row.item != "claude-code":
        on_clone(row, "restore", market)  # an earlier put-back may have been cut off after installing it


def never_back(row: Row, machine: versions.Machine) -> str:
    """Why no older version of this plugin could be put back there, or ""."""
    if row.item == "claude-code":
        return ""
    mp = plugin_id(row).partition("@")[2]
    market = machine.markets.get(mp)
    if not cloned(market):
        return f"marketplace {mp} there has no git history to take an older version from"
    return ""


def setting_first(row: Row, machine: versions.Machine) -> str:
    """The setting that would undo a pin and that fleet may not change, so its owner has to first, or ""."""
    here = row.mac == config.DRIVER
    if row.item == "claude-code":
        return f"Claude Code would update itself back: set {NOAUTO} to \"1\" yourself first " \
               "(pin-changes-claude-settings)" if here and not machine.noauto else ""
    mp = plugin_id(row).partition("@")[2]
    files = machine.updates.get(mp)
    if files:
        return f"{', '.join(files)} sets autoUpdate for marketplace {mp}, which would undo this, and fleet never " \
               "changes a project's settings: turn it off there first (pin-changes-claude-settings)"
    if here and machine.markets.get(mp, {}).get("auto"):
        return f"marketplace {mp} updates itself and would undo this: turn its autoUpdate off yourself first " \
               "(/plugin, Marketplaces; pin-changes-claude-settings)"
    return ""


def automatic(row: Row, settings: dict, on: bool) -> None:
    """Turn the automatic updates a pin's `settings` name off, or back on. `held.json` names them the whole time they are
    off: written before they go off, cleared after they are back on."""
    word, tail = ("back on", "") if on else ("off", f" (undo: `fleet doctor --unpin {row.item} {where(row)}`)")
    if settings.get("set_noauto"):
        edit_json(row.mac, "$HOME/.claude/settings.json", "noauto", "-", not on)
        say(f"  turned Claude Code's automatic updates {word} on {row.mac}: {NOAUTO}{tail}")
    if settings.get("set_market"):
        for file in ("$HOME/.claude/settings.json", "$HOME/.claude/plugins/known_marketplaces.json"):
            edit_json(row.mac, file, "market", settings["set_market"], on)
        say(f"  turned automatic updates {word} for marketplace {settings['set_market']} on {row.mac}{tail}")


def apply_unpin(row: Row) -> None:
    d, key = versions.held(), versions.row_key(row)
    entry = d.get(key, {})
    if row.item in ("fleet-plugin", "serial-build"):
        on_clone(row, "restore", market_of(row))  # the pin may have been cut off
    # Pins of the same plugin's other installs need its marketplace's updates off too: the last one turns them on.
    others = [k for k in d if k != key and k.startswith(versions.held_key(row.mac, row.item))]
    if entry.get("set_market") and others:
        d[others[0]]["set_market"] = entry["set_market"]
        d.pop(key)
        save_held(d)
        say(f"  automatic updates stay off on {row.mac} while another install of {row.item} is pinned")
        return
    automatic(row, entry, True)
    set_held(row, None)


def attempt(row: dict, change) -> dict:
    """change()'s result; when it raises, a failed one, so one item's trouble never ends the rest."""
    try:
        return change()
    except Skipped as e:
        return {"row": row, "status": "skipped", "why": str(e)}
    except Failed as e:
        return {"row": row, "status": "failed", "why": str(e)}
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        return {"row": row, "status": "failed", "why": f"{type(e).__name__}: {e}"[:200]}


def run_step(step: dict, up) -> dict:
    """One planned change, with its skips: {"row", "status": done|skipped|failed, "why"}."""
    row = Row(**step["row"])

    def change() -> dict:
        out = {"row": step["row"], "status": "done", "why": ""}
        why = driver_in_the_way(row) if step["do"] != "unpin" else None
        if why:
            return {**out, "status": "skipped", "why": why}
        if step["do"] == "fix":
            out["undo_first"] = apply_fix(row, up)
            out["row"] = row.__dict__  # with the version it really had
        elif step["do"] == "pin":
            apply_pin(row, step["want"])
        else:
            apply_unpin(row)
        return out

    return attempt(step["row"], change)


def child(path: str, up=None) -> int:
    """One worker's steps, in the process that holds its update lock. Results go to the file as each ends."""
    if up is None:
        from . import cli
        up = cli.cmd_up
    job = json.loads(Path(path).read_text())
    with open(job["results"], "a") as out:
        for step in job["steps"]:
            out.write(json.dumps(run_step(step, up)) + "\n")
            out.flush()
    return 0


def run_child(host: str, fd: int, steps: list[dict]) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="fleet-fix-") as tmp:
        job, results = Path(tmp) / "job.json", Path(tmp) / "results.jsonl"
        results.touch()
        job.write_text(json.dumps({"steps": steps, "results": str(results)}))
        env = {**os.environ, "FLEET_UPDATE_FD": str(fd),
               "PYTHONPATH": os.pathsep.join(filter(None, [str(config.ROOT), os.environ.get("PYTHONPATH")]))}
        rc = subprocess.run([*CHILD, str(job)], env=env, pass_fds=[fd]).returncode
        done = [json.loads(x) for x in results.read_text().splitlines()]
    for step in steps[len(done):]:
        done.append({"row": step["row"], "status": "failed", "why": f"the updating process ended early (exit {rc})"})
    return done


# ---------- taking turns ----------

def _lane_on(host: str) -> str | None:
    for x in lanes.all_leases():
        if x["host"] == host and x["state"] in lanes.ACTIVE:
            return x["id"]
    return None


def lock_worker(cfg: config.Config, host: str, fresh: bool = False):
    """("ok", fd) with the worker's update lock held and no lane on it, else ("wait" | "offline", why, False)."""
    with lanes.lock():
        lane = _lane_on(host)
        fd = None if lane else lanes.hold_update(host)
    if lane:
        return "wait", f"{host} has lane {lane}", False
    if fd is None:
        return "wait", f"{host} is being updated already", False
    # A lane marked lost, or a start still ending, has no active lease: ask the worker itself.
    view = probe.probe_host(host, cfg)
    view.pop("_listed", None)
    if not view.get("reachable"):
        os.close(fd)
        return "offline", f"{host} is offline: {view.get('error', 'no answer')}", False
    if view.get("lanes_running") or view.get("lane_ids_new") or not view.get("lane_ids_ok", True):
        os.close(fd)
        return "wait", f"{host} still has a lane running or starting", False
    return "ok", fd


class Turns:
    """Runs planned steps in order: this Mac's first, then one worker at a time under its lock."""

    def __init__(self, cfg: config.Config, up, wait_max: float):
        self.cfg, self.up, self.left, self.waited_out = cfg, up, wait_max, False

    def local(self, step: dict) -> dict:
        row = step["row"]
        if step["do"] != "unpin" and row["item"] in ("fleet", "fleet-plugin"):
            why = fleet_in_use()
            if why:
                return {"row": row, "status": "skipped", "why": why}
        return run_step(step, self.up)

    def worker(self, host: str, steps: list[dict]) -> list[dict]:
        def skipped(why: str) -> list[dict]:
            return [{"row": s["row"], "status": "skipped", "why": why} for s in steps]

        try:
            return self._worker(host, steps, skipped)
        except (subprocess.SubprocessError, OSError, ValueError) as e:  # this worker only: the next still gets its turn
            return [{"row": s["row"], "status": "failed", "why": f"{type(e).__name__}: {e}"[:200]} for s in steps]

    def _worker(self, host: str, steps: list[dict], skipped) -> list[dict]:
        try:
            res, waited = waitroom.until_room(lambda _f: lock_worker(self.cfg, host), self.left, 3.0, False,
                                              lambda m: say(f"fleet: {m}"))
        except waitroom.NoRoom as e:
            self.waited_out = self.waited_out or e.waited > 0
            self.left = max(0.0, self.left - e.waited)
            return skipped(f"busy: {e.why}")
        self.left = max(0.0, self.left - waited)
        if res[0] != "ok":
            return skipped(res[1])
        fd = res[1]
        try:
            return run_child(host, fd, steps)
        finally:
            os.close(fd)

    def run(self, steps: list[dict]) -> list[dict]:
        results = [self.local(s) for s in steps if s["row"]["mac"] == config.DRIVER]
        by_host: dict[str, list[dict]] = {}
        for s in steps:
            if s["row"]["mac"] != config.DRIVER:
                by_host.setdefault(s["row"]["mac"], []).append(s)
        for host, todo in by_host.items():
            say(f"\n{host}: {', '.join(NAMES[s['row']['item']] for s in todo)}")
            results += self.worker(host, todo)
        return results


def take_fix_lock() -> int | None:
    """The fleet-wide fix lock. None, after naming its holder, when another fix has it."""
    inherited = os.environ.get("FLEET_FIX_LOCK_FD")
    if inherited:
        return int(inherited)
    fd = lanes.hold_update(".fix")
    if fd is None:
        try:
            who = (lanes.updating_dir() / ".fix").read_text().strip()
        except OSError:
            who = ""
        say(f"fleet: another fix is running ({who or 'its process is unknown'}); nothing changed")
        return None
    os.ftruncate(fd, 0)
    os.write(fd, f"pid {os.getpid()}: fleet doctor {' '.join(sys.argv[2:])}\n".encode())
    return fd


# ---------- reading ----------

def current_rows(cfg: config.Config, only: set[str]) -> list[Row]:
    names = [n for n in sorted(mesh.load_known()) if not only or n in only]
    views = {n: probe.probe_host(n, cfg) for n in names}
    offline = {n: v.get("error", "no answer") for n, v in views.items() if not v.get("reachable")}
    return [r for r in versions.gather(cfg, names, offline) if not only or r.mac in only]


def parse_only(text: str | None) -> set[str]:
    names = {x.strip() for x in (text or "").split(",") if x.strip()}
    if "this-mac" in names:
        names = names - {"this-mac"} | {config.DRIVER}
    unknown = names - set(mesh.load_known()) - {config.DRIVER}
    if unknown:
        raise ValueError(f"--only: not in the fleet: {', '.join(sorted(unknown))}")
    return names


def confirmed(yes: bool) -> bool:
    if yes:
        return True
    if not update.has_tty():
        say("No terminal here and no --yes: nothing changed.")
        return False
    return update.ask("Make these changes?")


def where(row: Row) -> str:
    """The options that name just this row's install."""
    text = f"--only {'this-mac' if row.mac == config.DRIVER else row.mac}"
    if row.project and row.scope not in versions.PER_MAC:
        text += f" --project {shlex.quote(row.project)}"
    return text + (f" --scope {shlex.quote(row.scope)}" if row.scope else "")


def undo(row: Row, old: str) -> str:
    return f"fleet doctor --pin {SHOWN.get(row.item, row.item)}={old} {where(row)}"


# ---------- --fix ----------

def pull_fleet(row: Row) -> dict:
    """The main Mac's checkout: fast-forward only, and only when it is clean and on main."""
    out = {"row": row.__dict__, "status": "skipped", "why": ""}
    why = checkout_in_the_way() or fleet_in_use()
    if why:
        return {**out, "why": why}
    head = update._git(config.ROOT, "rev-parse", "HEAD").stdout.strip()
    record({"mac": row.mac, "item": "fleet", "project": "", "from": row.version, "to": row.latest, "commit": head})
    why = update.pull(config.ROOT)
    return {**out, "status": "failed" if why else "done", "why": why}


def restart(exe: str, args: argparse.Namespace, fd: int, done: list[dict], planned: list[Row]) -> None:
    """Carry on in the new code, still holding the fix lock, without asking again."""
    argv = [exe, "doctor", "--fix", "--yes"] + (["--only", args.only] if args.only else []) \
        + (["--wait-max", args.wait_max] if args.wait_max else [])
    os.set_inheritable(fd, True)
    os.environ.update({REEXEC: json.dumps({"done": done, "planned": [r.__dict__ for r in planned]}),
                       "FLEET_FIX_LOCK_FD": str(fd)})
    sys.stdout.flush()
    os.execv(exe, argv)


def new_plugin_cli() -> str | None:
    """fleet's own code after its plugin was updated, when that plugin copy is what is running."""
    if (config.ROOT / ".git").exists():
        return None
    for p in versions.read(config.DRIVER).plugins:
        exe = Path(p.path) / "cli" / "fleet"
        if p.id == versions.FLEET_PLUGIN and p.scope == "user" and exe.is_file():
            return str(exe) if exe.parent.resolve() != config.ROOT else None
    return None


def one_each(rows: list[Row]) -> list[Row]:
    """One row per install: an account-wide plugin has a row in each project that enables it."""
    return list({versions.row_key(r): r for r in reversed(rows)}.values())[::-1]


def report(results: list[dict], after: list[Row]) -> int:
    now = {versions.row_key(r): r for r in after}
    failed = updated = 0
    say("\nResult:")
    for res in results:
        row = Row(**res["row"])
        fresh = now.get(versions.row_key(row))
        status, why = res["status"], res["why"]
        # A newer latest may be out by now: what counts is that the planned one, or a later one, is there.
        there = fresh and (fresh.state in ("current", "ahead") or
                           (row.item != "lane-runner" and semver.at_least(fresh.version, row.latest)))
        if status == "done" and not there:
            status, why = "failed", f"it ran, but the check still reads {fresh.state if fresh else 'nothing'}" \
                + (f" ({fresh.version})" if fresh and fresh.version else "")
        if status == "done":
            updated += 1
            old = row.version
            if row.item == "lane-runner":
                old = next((h["from"] for h in reversed(history())
                            if h["mac"] == row.mac and h["item"] == row.item), row.version)
            say(f"  updated  {label(row)}: {row.version} → {fresh.version}   undo: {undo(row, old)}")
            if res.get("undo_first"):
                say(f"           before that undo: {res['undo_first']}")
        else:
            failed += status == "failed"
            say(f"  {status:<8} {label(row)}: {why}")
    if any(r["status"] == "done" and r["row"]["item"] == "lane-runner" for r in results):
        say("The undo covers that item only, not the settings `fleet up` applies again.")
    return 1 if failed else 0 if updated else -1


def fix(args: argparse.Namespace, up) -> int:
    cfg = config.load()
    only = parse_only(args.only)
    wait_max = parse_duration(args.wait_max) if args.wait_max else 0.0
    fd = take_fix_lock()
    if fd is None:
        return 1
    try:
        before = json.loads(os.environ.pop(REEXEC, "null") or "null")
        restarted = before is not None
        done, planned = (before["done"], [Row(**r) for r in before["planned"]]) if restarted else ([], [])
        os.environ.pop("FLEET_FIX_LOCK_FD", None)
        rows = current_rows(cfg, only)
        finished = {versions.row_key(Row(**d["row"])) for d in done}
        plan = one_each([r for r in rows if r.state == "behind" and versions.row_key(r) not in finished])
        for r in rows:
            if r.state == "pinned":
                say(f"Left alone: {label(r)} is {r.reason}" + (f" at {r.version}." if r.reason == versions.PINNED else "."))
            elif r.state == "unknown":
                say(f"Left alone: {label(r)}: {r.reason}")
        if not plan and not done:
            say("Nothing is behind that fleet can tell; nothing to change.")
            return 0
        if plan and not restarted:
            say("Plan:")
            for r in plan:
                say(f"  {label(r)}: {r.version} → {r.latest}")
            if not confirmed(args.yes):
                return 0
        results = list(done)
        # What the plan listed before the restart gets a result too, when there is nothing left to do for it.
        left = {versions.row_key(r) for r in plan} | finished
        now = {versions.row_key(r): r for r in rows}
        for r in planned:
            if versions.row_key(r) not in left:
                fresh = now.get(versions.row_key(r))
                results.append({"row": r.__dict__, "status": "skipped", "why":
                                f"after the restart it reads {fresh.state} {fresh.version}".strip()
                                + (f" ({fresh.reason})" if fresh.reason else "") if fresh else
                                "after the restart it is no longer there"})
        # fleet first: everything after it runs on the new code.
        mine = [r for r in plan if r.mac == config.DRIVER and r.item in ("fleet", "fleet-plugin")]
        mine.sort(key=lambda r: r.item != "fleet")
        turns = Turns(cfg, up, wait_max)
        for r in mine:
            res = attempt(r.__dict__, lambda: pull_fleet(r)) if r.item == "fleet" else turns.local({"do": "fix", "row": r.__dict__})
            results.append(res)
            if res["status"] == "done" and not restarted:
                exe = str(config.ROOT / "fleet") if r.item == "fleet" else new_plugin_cli()
                if exe:
                    say("fleet itself changed; restarting on the new code.")
                    restart(exe, args, fd, results, plan)
        results += turns.run([{"do": "fix", "row": r.__dict__} for r in plan if r not in mine])
        rc = report(results, current_rows(cfg, only))
        if rc < 0:
            return 120 if turns.waited_out else 0
        return rc
    finally:
        os.close(fd)


# ---------- --pin and --unpin ----------

def pin(args: argparse.Namespace, up) -> int:
    cfg = config.load()
    only = parse_only(args.only)
    name, sep, want = (args.pin or args.unpin or "").partition("=")
    if name not in PIN_NAMES or (args.pin and not (sep and want)) or (args.unpin and sep):
        raise ValueError(f"--pin takes <item>=<version> and --unpin <item>, with item one of "
                         f"{', '.join(k for k in PIN_NAMES if k != 'lane-runner')}")
    if args.pin and not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+-]*", want):
        raise ValueError(f"bad version {want!r}")
    item = PIN_NAMES[name]
    project = str(Path(args.project).expanduser()) if getattr(args, "project", None) else None
    scope = getattr(args, "scope", None)
    fd = take_fix_lock()
    if fd is None:
        return 1
    try:
        rows = one_each([r for r in current_rows(cfg, only) if r.item == item and r.project != "(deleted)"
                         and scope in (None, r.scope)
                         and (project is None or (r.project == project and r.scope not in versions.PER_MAC))])
        held = versions.held()
        if args.unpin:
            steps = []
            for key in held:
                mac, held_item, folder, held_scope = versions.key_parts(key)
                if held_item == item and (not only or mac in only) and project in (None, folder) \
                        and scope in (None, held_scope):
                    row = next((r for r in rows if versions.row_key(r) == key),
                               Row(mac, item, folder, "", "", "pinned", scope=held_scope))
                    steps.append({"do": "unpin", "row": row.__dict__})
            if not steps:
                say(f"Nothing of {name} is pinned there.")
                return 0
        else:
            if not rows:
                say(f"No Mac here has {name}; nothing changed.")
                return 1
            steps = [{"do": "pin", "row": r.__dict__, "want": want} for r in rows]
            say("Plan:")
            for r in rows:
                say(f"  {label(r)}: {r.version or '?'} → {want}, and held there")
            if not confirmed(args.yes):
                return 0
        turns = Turns(cfg, up, parse_duration(args.wait_max) if args.wait_max else 0.0)
        results = turns.run(steps)
        say("\nResult:")
        for res in results:
            row = Row(**res["row"])
            verb = ("unpinned" if args.unpin else "pinned") if res["status"] == "done" else res["status"]
            say(f"  {verb:<8} {label(row)}" + (f": {res['why']}" if res["why"] else ""))
        if any(r["status"] == "failed" for r in results):
            return 1
        if all(r["status"] == "skipped" for r in results):
            return 120 if turns.waited_out else 0
        return 0
    finally:
        os.close(fd)


def run(args: argparse.Namespace, up) -> int:
    """`fleet doctor --fix | --pin | --unpin`. `up` is `fleet up` (cli.cmd_up), so the lane runner's rollout is
    that exact code path."""
    return pin(args, up) if args.pin or args.unpin else fix(args, up)
