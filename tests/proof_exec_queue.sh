#!/bin/sh
# Live proof for the driver-load-guard gate, against the real fleet: fill every free lane with sleepers, then a
# `fleet exec` waits instead of running here (attached and detached), and both finish on a worker once lanes free up.
# Stops every sleeper and waiter it started on exit.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac
export FLEET_NOTIFY=0
sleepers=""
pids=""
waiters=""
stop_sleepers() { for h in $sleepers; do "$here/fleet" stop "$h" >/dev/null 2>&1; done; sleepers=""; }
cleanup() {
  trap '' EXIT INT TERM
  for p in $pids; do kill -TERM "$p" 2>/dev/null; done
  for h in $waiters; do "$here/fleet" stop "$h" >/dev/null 2>&1; done
  stop_sleepers
  for p in $pids; do wait "$p" 2>/dev/null; done
  rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
fail() { echo "FAIL: $*" >&2; exit 1; }
py() { python3 -I -c "$@"; }

online=$("$here/fleet" status --json | py 'import json, sys; print(json.load(sys.stdin)["totals"]["online"])')
[ "$online" -ge 1 ] || fail "no worker is online; the proof needs one"

mkdir "$tmp/clone"
git -C "$tmp/clone" init -q
git -C "$tmp/clone" config user.email proof@example.invalid
git -C "$tmp/clone" config user.name proof
echo proof >"$tmp/clone/f"
git -C "$tmp/clone" add -A
git -C "$tmp/clone" commit -qm proof || fail "could not make the throwaway clone"
cd "$tmp/clone" || exit 1

saturated() { "$here/fleet" place --fresh --json --needs '{"cpus": 1}' | py 'import json, sys; sys.exit(0 if json.load(sys.stdin)["host"] is None else 1)'; }
figure() { "$here/fleet" status --json | py "import json, sys; print(json.load(sys.stdin)['lanes_for_new_caller']['$1'])"; }

tries=0
while :; do
  free=$(figure free)
  [ "$free" -ge 1 ] || break
  i=0
  while [ "$i" -lt "$free" ]; do
    h=$("$here/fleet" exec --detach -q --cpus 1 -- sleep 600) || fail "could not start sleeper $i: $h"
    sleepers="$sleepers $h"
    i=$((i + 1))
  done
  "$here/fleet" probe >/dev/null 2>&1
  saturated && break
  tries=$((tries + 1))
  [ "$tries" -lt 3 ] || fail "the fleet is still not full after 3 rounds of sleepers"
done
saturated || fail "the fleet is not full"

[ "$(figure free)" = 0 ] || fail "the figure reads $(figure free), want 0"
"$here/fleet" status --brief | grep -q 'may take 0 of 0' || fail "status does not say 'may take 0': $("$here/fleet" status --brief)"

start=$(date +%s)
"$here/fleet" exec --wait-max 0 -- hostname >"$tmp/zero.out" 2>"$tmp/zero.err" && rc=0 || rc=$?
took=$(( $(date +%s) - start ))
[ "$rc" = 120 ] || fail "--wait-max 0: want 120, got $rc"
[ "$took" -le 10 ] || fail "--wait-max 0 took ${took}s"
grep -q 'running here' "$tmp/zero.err" && fail "--wait-max 0 ran here"

"$here/fleet" exec --wait-max 5m -- hostname >"$tmp/att.out" 2>"$tmp/att.err" &
pids="$pids $!"
att=$!
dh=$("$here/fleet" exec --detach --wait-max 5m -- hostname) || fail "the detached exec did not start"
waiters="$waiters $dh"
sleep 6
grep -q 'waiting for a lane' "$tmp/att.err" || fail "no waiting line from the attached exec: $(cat "$tmp/att.err")"
"$here/fleet" wait --timeout 3 "$dh" >/dev/null 2>"$tmp/dw.err"
grep -q 'waiting for a lane' "$tmp/dw.err" || fail "fleet wait does not read the detached one as waiting: $(cat "$tmp/dw.err")"

stop_sleepers
wait "$att" || fail "the attached exec ended with $?: $(cat "$tmp/att.err")"
host=$(cat "$tmp/att.out")
[ -n "$host" ] || fail "the attached exec printed no hostname"
case "$host" in "$(hostname)"*) fail "the attached exec ran on this Mac ($host)" ;; esac
out=$("$here/fleet" wait --timeout 300 "$dh" 2>/dev/null) || fail "the detached exec ended with $?"
[ -n "$out" ] || fail "the detached exec printed no hostname"
case "$out" in "$(hostname)"*) fail "the detached exec ran on this Mac ($out)" ;; esac
waiters=""

end=$(( $(date +%s) + 60 ))
while [ "$(figure free)" -lt 1 ]; do
  [ "$(date +%s)" -lt "$end" ] || fail "no lane is free 60 s after the sleepers stopped"
  sleep 3
  "$here/fleet" probe >/dev/null 2>&1
done
echo "ok: exec queued on a full fleet"
