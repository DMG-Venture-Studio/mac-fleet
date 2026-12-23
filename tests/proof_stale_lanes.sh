#!/bin/sh
# Live proof for the driver-load-guard gate, against a real worker: a lease from before the worker's boot reads
# lost "worker rebooted", a lease the worker does not know reads lost "lane missing on host", a lane folder left
# `running` with no session is not counted, and the main Mac's threads in use on that worker drop by both leases'.
# Stops what it starts and removes the folder it wrote on the worker.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac
export FLEET_NOTIFY=0
handle=""
worker=""
cleanup() {
  trap '' EXIT INT TERM
  [ -z "$handle" ] || "$here/fleet" stop "$handle" >/dev/null 2>&1
  # shellcheck disable=SC2016 # $HOME is the worker's, expanded there
  [ -z "$worker" ] || (cd "$tmp/clone" && "$here/fleet" exec -q --host "$worker" -- 'rm -rf "$HOME/.fleet/lanes/proof-ghost"' >/dev/null 2>&1)
  fpy 'import sys
from fleet_lib import lanes
with lanes.lock():
    for i in ("proof-unknown",):
        lanes._path(i).unlink(missing_ok=True)' "$here" >/dev/null 2>&1
  rm -rf "$tmp"
}
py() { python3 -I -c "$@"; }
fpy() { PYTHONPATH="$here" uv run --quiet --frozen --project "$here" python -c "$@"; } # fleet's own interpreter, as ./fleet uses
trap cleanup EXIT
trap 'exit 1' INT TERM
fail() { echo "FAIL: $*" >&2; exit 1; }

# Other sessions may hold the lanes: wait for a worker with two free ones, as proof_detach.sh does for three.
pick_worker() {
  "$here/fleet" probe >/dev/null 2>&1
  worker=$("$here/fleet" status --json | py 'import json, sys
w = [x["name"] for x in json.load(sys.stdin)["workers"] if x["online"] and x["lanes_free"] > 1]
print(w[0] if w else "")')
  [ -n "$worker" ]
}
give_up=$(( $(date +%s) + 300 ))
until pick_worker; do [ "$(date +%s)" -lt "$give_up" ] || fail "no online worker with two free lanes in 5 minutes"; sleep 10; done
mkdir "$tmp/clone"
git -C "$tmp/clone" init -q
git -C "$tmp/clone" config user.email proof@example.invalid
git -C "$tmp/clone" config user.name proof
echo proof >"$tmp/clone/f"
git -C "$tmp/clone" add -A
git -C "$tmp/clone" commit -qm proof || fail "could not make the throwaway clone"
cd "$tmp/clone" || exit 1

view() { "$here/fleet" probe --json | py "import json, sys
v = [x for x in json.load(sys.stdin) if x['name'] == '$worker'][0]
print(v['$1'])"; }
threads() { fpy 'import sys
from fleet_lib import lanes
print(lanes.cpus_by_host().get(sys.argv[2], 0))' "$here" "$worker"; }

handle=$("$here/fleet" exec --detach -q --cpus 1 --host "$worker" -- sleep 600) || fail "could not start the sleeper"
boot=$(view boot_ts)
[ "$boot" -gt 1000000000 ] || fail "the worker's boot time is '$boot'"

# A lease that began an hour before the worker booted, and one the worker never heard of.
fpy 'import sys, time
from fleet_lib import lanes
with lanes.lock():
    a = lanes.get(sys.argv[2]); a["created_ts"] = int(sys.argv[3]) - 3600; lanes.save(a)
    b = dict(a); b.update(id="proof-unknown", created_ts=time.time(), state="running"); b.pop("lost_why", None); lanes.save(b)' \
  "$here" "$handle" "$boot"
before=$(threads)

ghost_on() {
  # shellcheck disable=SC2016 # $HOME is the worker's, expanded there
  "$here/fleet" exec -q --host "$worker" -- 'mkdir -p "$HOME/.fleet/lanes/proof-ghost" && printf "state=running\n" >"$HOME/.fleet/lanes/proof-ghost/status"' ||
    fail "could not write the session-less lane folder on $worker"
}
ghost_off() {
  # shellcheck disable=SC2016 # $HOME is the worker's, expanded there
  "$here/fleet" exec -q --host "$worker" -- 'rm -rf "$HOME/.fleet/lanes/proof-ghost"' || fail "could not remove the session-less lane folder"
}
ghost_on
"$here/fleet" probe >/dev/null || fail "fleet probe failed"
"$here/fleet" lanes --all --json >"$tmp/lanes.json"
py 'import json, sys
by = {l["id"]: l for l in json.load(open(sys.argv[1]))}
a, b = by[sys.argv[2]], by["proof-unknown"]
assert a["state"] == "lost" and a.get("lost_why") == "worker rebooted", a
assert b["state"] == "lost" and b.get("lost_why") == "lane missing on host", b' "$tmp/lanes.json" "$handle" || fail "the leases did not read lost for the right reasons"
after=$(threads)
[ $((before - after)) -ge 2 ] || fail "threads in use on $worker went $before -> $after, want a drop of at least 2"
# Counted with the folder, without it, and with it again: other sessions' lanes come and go on the worker, so only
# a try whose first and last counts agree says anything about the folder.
try=0
while :; do
  try=$((try + 1)); [ "$try" -le 8 ] || fail "lanes on $worker kept changing; no steady count in 8 tries"
  with=$(view lanes_running); ghost_off; without=$(view lanes_running); ghost_on
  [ "$(view lanes_running)" = "$with" ] || continue
  [ "$with" = "$without" ] || fail "lanes_running is $with with the session-less folder and $without without it (it is not a lane)"
  break
done
echo "ok: stale lanes after a reboot"
