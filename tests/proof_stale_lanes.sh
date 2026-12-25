#!/bin/sh
# Live proof for the driver-load-guard gate, against a real worker: a lease from before the worker's boot reads
# lost "worker rebooted", a lease the worker does not know reads lost "lane missing on host", a lane folder left
# `running` with no session is not counted and a stopped one with a session is, and the main Mac's threads in use
# on that worker drop by both leases'. Stops what it starts; writes nothing into the worker's lanes folder.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac
export FLEET_NOTIFY=0
handle=""
# The sleeper and its leases live in a state folder of this script's own, so no other session's probe or watcher
# moves them on; it copies what names the workers, never the keys.
# In a subshell: macOS sh would keep `VAR=x a_function` set after the function returns.
mine() { (export FLEET_STATE="$tmp/state" FLEET_NO_WATCH=1; "$@"); }
py() { python3 -I -c "$@"; }
fpy() { PYTHONPATH="$here" uv run --quiet --frozen --project "$here" python -c "$@"; } # fleet's own interpreter, as ./fleet uses
fail() { echo "FAIL: $*" >&2; exit 1; }
cleanup() {
  trap '' HUP INT QUIT TERM # a second signal must not cut the cleanup short
  if [ -n "$handle" ]; then
    mine "$here/fleet" stop "$handle" >/dev/null 2>&1
    mine "$here/fleet" collect "$handle" --clean >/dev/null 2>&1
  fi
  rm -rf "$tmp"
}
trap cleanup EXIT
# The shell runs a trap as soon as a start returns, before its handle is recorded, so a signal during a start
# only leaves a note, and the script ends once the cleanup knows the handle.
starting=""
interrupted=""
trap 'interrupted=1; [ -n "$starting" ] || exit 130' HUP INT QUIT TERM
started() { # after a start whose handle is recorded: act on a signal that came meanwhile
  starting=""
  [ -z "$interrupted" ] || exit 130
}
# A start runs in a session of its own, where a signal to this process group does not reach it.
apart() { python3 -I -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@"; }

# Other sessions may hold the lanes: wait for a worker with two free ones, as proof_detach.sh does for three.
pick_worker() {
  "$here/fleet" probe >/dev/null 2>&1
  worker=$("$here/fleet" status --json | py 'import json, sys
w = [x["name"] for x in json.load(sys.stdin)["workers"] if x["online"] and x["lanes_free"] > 1]
print(w[0] if w else "")')
  [ -n "$worker" ]
}
give_up=$(($(date +%s) + 1800))
until pick_worker; do [ "$(date +%s)" -lt "$give_up" ] || fail "no online worker with two free lanes in 30 minutes"; sleep 10; done
mkdir "$tmp/clone" "$tmp/state"
git -C "$tmp/clone" init -q
git -C "$tmp/clone" config user.email proof@example.invalid
git -C "$tmp/clone" config user.name proof
echo proof >"$tmp/clone/f"
# The count check: the probe's own script, run on the worker against a lanes folder of its own.
fpy 'import sys
from fleet_lib import probe
open(sys.argv[1], "w").write(probe.PROBE_SCRIPT.replace("__TOOLS__", "true"))' "$tmp/clone/probe.sh" || fail "could not write the probe script"
cat >"$tmp/clone/count.sh" <<'COUNT'
set -eu
h=$(mktemp -d)
trap 'rm -rf "$h"' EXIT
count() { (cd "$h" && HOME="$h" sh "$FLEET_WORKTREE/probe.sh" | sed -n 's/^lanes_running=/'"$1"' /p'); }
mkdir -p "$h/.fleet/lanes/proof-ghost"
printf 'state=running\n' >"$h/.fleet/lanes/proof-ghost/status"
count no-session
# This lane's own folder, under its own id: its session is alive.
mkdir "$h/.fleet/lanes/$FLEET_LANE"
cp "$FLEET_LANE_DIR/status" "$h/.fleet/lanes/$FLEET_LANE/status"
count alive
sed 's/^state=.*/state=stopped/' "$FLEET_LANE_DIR/status" >"$h/.fleet/lanes/$FLEET_LANE/status"
count stopped
COUNT
git -C "$tmp/clone" add -A
git -C "$tmp/clone" commit -qm proof || fail "could not make the throwaway clone"
state=$(fpy 'from fleet_lib import config; print(config.STATE)') || fail "could not find fleet's state folder"
mkdir "$tmp/state/hosts"
cp "$state/known.json" "$tmp/state/known.json" || fail "no known workers in $state"
cp "$state"/hosts/*.json "$tmp/state/hosts/" || fail "no worker profiles in $state"
cd "$tmp/clone" || exit 1

view() { mine "$here/fleet" probe --json | py "import json, sys
v = [x for x in json.load(sys.stdin) if x['name'] == '$worker'][0]
print(v['$1'])"; }
threads() { mine fpy 'import sys
from fleet_lib import lanes
print(lanes.cpus_by_host().get(sys.argv[1], 0))' "$worker"; }

starting=1
handle=$(mine apart "$here/fleet" exec --detach -q --remote-only --cpus 1 --host "$worker" -- sleep 600 2>"$tmp/sleeper.err") && rc=0 || rc=$?
started
[ "$rc" = 0 ] && [ -n "$handle" ] || fail "could not start the sleeper: $(cat "$tmp/sleeper.err")"
boot=$(view boot_ts)
[ "$boot" -gt 1000000000 ] || fail "the worker's boot time is '$boot'"

# A lease that began an hour before the worker booted, and one the worker never heard of.
mine fpy 'import sys, time
from fleet_lib import lanes
with lanes.lock():
    a = lanes.get(sys.argv[1]); a["created_ts"] = int(sys.argv[2]) - 3600; lanes.save(a)
    b = dict(a); b.update(id="proof-unknown", created_ts=time.time(), state="running"); b.pop("lost_why", None); lanes.save(b)' \
  "$handle" "$boot"
before=$(threads)
[ "$before" = 2 ] || fail "threads in use on $worker read $before before the probe, want 2"
mine "$here/fleet" probe >/dev/null || fail "fleet probe failed"
mine "$here/fleet" lanes --all --json >"$tmp/lanes.json"
py 'import json, sys
by = {l["id"]: l for l in json.load(open(sys.argv[1]))}
a, b = by[sys.argv[2]], by["proof-unknown"]
assert a["state"] == "lost" and a.get("lost_why") == "worker rebooted", a
assert b["state"] == "lost" and b.get("lost_why") == "lane missing on host", b' "$tmp/lanes.json" "$handle" || fail "the leases did not read lost for the right reasons"
after=$(threads)
[ "$after" = 0 ] || fail "threads in use on $worker read $after after the probe, want 0"

# Attached, so it cleans its own lane: an interrupt waits for it to end.
starting=1
counts=$(apart "$here/fleet" exec -q --remote-only --host "$worker" --cpus 1 -- 'sh count.sh') && rc=0 || rc=$?
started
[ "$rc" = 0 ] || fail "the count did not run on $worker: $counts"
[ "$counts" = "no-session 0
alive 1
stopped 1" ] || fail "the probe counted, on $worker: $counts"
echo "ok: stale lanes after a reboot"
