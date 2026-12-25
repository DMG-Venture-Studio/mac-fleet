#!/bin/sh
# Live proof for the driver-load-guard gate, against the real fleet: with every lane full, the figure reads 0,
# `--wait-max 0` refuses, and `fleet exec` (attached, detached) and `fleet test` wait and finish on a worker.
# It fills the whole fleet, so other sessions' new runs wait meanwhile (at most 20 minutes).
# Stops every sleeper and waiter it started on exit.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac
export FLEET_NOTIFY=0
runner="uv run --no-project --with pytest --with pytest-xdist pytest"
sleepers=""
started_count=0
begun=0
pids=""
waiters=""
fail() { echo "FAIL: $*" >&2; exit 1; }
py() { python3 -I -c "$@"; }

# A closed terminal, Ctrl-C or a kill of the process group signals every process in it. Every start runs in a
# session of its own, where none of them reaches it, so once begun it always ends with a handle or a known pid.
SETSID='import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])'
apart() { python3 -I -c "$SETSID" "$@"; }

stop_sleepers() { # in parallel: one by one, a full fleet takes minutes to stop
  stopping=""
  for h in $sleepers; do "$here/fleet" stop "$h" >/dev/null 2>&1 & stopping="$stopping $!"; done
  for p in $stopping; do wait "$p" 2>/dev/null; done
  sleepers=""
}
stop_waiters() {
  for p in $pids; do kill -TERM "$p" 2>/dev/null; done
  for h in $waiters; do "$here/fleet" stop "$h" >/dev/null 2>&1; done
  for p in $pids; do wait "$p" 2>/dev/null; done
  pids=""
  waiters=""
}
cleanup() {
  trap '' HUP INT QUIT TERM # a second signal must not cut the cleanup short
  stop_waiters
  stop_sleepers
  rm -rf "$tmp"
}
trap cleanup EXIT
# The shell runs a trap as soon as a start returns, before what it started is recorded, so a signal during a
# start only leaves a note, and the script ends once the cleanup knows it.
starting=""
interrupted=""
trap 'interrupted=1; [ -n "$starting" ] || exit 130' HUP INT QUIT TERM
started() { # after a start that is recorded: act on a signal that came meanwhile
  starting=""
  [ -z "$interrupted" ] || exit 130
}

online=$("$here/fleet" status --json | py 'import json, sys; print(json.load(sys.stdin)["totals"]["online"])')
[ "$online" -ge 1 ] || fail "no worker is online; the proof needs one"
workers=$("$here/fleet" status --json | py 'import json, sys; print("|".join(x["name"] for x in json.load(sys.stdin)["workers"]))')

mkdir "$tmp/clone"
git -C "$tmp/clone" init -q
git -C "$tmp/clone" config user.email proof@example.invalid
git -C "$tmp/clone" config user.name proof
printf '[pytest]\naddopts = -p no:cacheprovider\n' >"$tmp/clone/pytest.ini"
printf 'def test_a():\n    pass\n\ndef test_b():\n    pass\n' >"$tmp/clone/test_q.py"
git -C "$tmp/clone" add -A
git -C "$tmp/clone" commit -qm proof || fail "could not make the throwaway clone"
cd "$tmp/clone" || exit 1

saturated() { "$here/fleet" place --fresh --json --needs '{"cpus": 1}' | py 'import json, sys; sys.exit(0 if json.load(sys.stdin)["host"] is None else 1)'; }
figure() { "$here/fleet" status --json | py "import json, sys; print(json.load(sys.stdin)['lanes_for_new_caller']['$1'])"; }
in_time() {
  [ "$begun" = 0 ] || [ $(($(date +%s) - begun)) -le 1200 ] ||
    fail "over 20 minutes since the first sleeper: $started_count sleepers started, $(($(date +%s) - begun)) s ago"
}
sleeper() { # cpus -> 0: one more sleeper holds them; 1: no worker has room
  starting=1
  h=$(apart "$here/fleet" exec --detach -q --remote-only --wait-max 0 --cpus "$1" -- sleep 1500 2>"$tmp/sleeper.err") && rc=0 || rc=$?
  sleepers="$sleepers $h"
  started
  [ "$rc" != 120 ] || return 1
  [ "$rc" = 0 ] && [ -n "$h" ] || fail "could not start a sleeper ($rc): $(cat "$tmp/sleeper.err")"
  started_count=$((started_count + 1))
}
fill() { # every lane or thread taken, by 4-thread sleepers while one fits, then 1-thread ones
  [ "$begun" != 0 ] || begun=$(date +%s)
  while :; do
    for cpus in 4 1; do while sleeper "$cpus"; do in_time; done; done
    ! saturated || return 0
    in_time
  done
}
this_mac() { case "$1" in "$(hostname)"*) return 0 ;; esac; return 1; }

# (1) The figure reads 0 on a full fleet. A lane that frees up between the two placements spoils the try.
try=0
while :; do
  try=$((try + 1)); [ "$try" -le 10 ] || fail "(figure) no try with the fleet full before and after, in 10"
  fill
  saturated || continue
  f=$(figure free)
  brief=$("$here/fleet" status --brief)
  saturated || continue
  [ "$f" = 0 ] || fail "the figure reads $f on a full fleet, want 0"
  case "$brief" in *'may take 0 of 0'*) break ;; *) fail "status does not say 'may take 0 of 0': $brief" ;; esac
done

# (2) --wait-max 0 on a full fleet refuses, attached and detached. Not --remote-only: a run that tried to
# start here must be seen.
for mode in attached detached; do
  try=0
  while :; do
    try=$((try + 1)); [ "$try" -le 5 ] || fail "($mode refusal) a lane was free on every one of 5 tries"
    fill
    flag=""
    [ "$mode" = attached ] || flag=--detach
    began=$(date +%s)
    starting=1
    # shellcheck disable=SC2086 # $flag is one word or none
    out=$(apart "$here/fleet" exec $flag --wait-max 0 --cpus 1 -- hostname 2>"$tmp/zero.err") && rc=0 || rc=$?
    [ "$mode" = attached ] || waiters="$waiters $out"
    started
    took=$(($(date +%s) - began))
    grep -q 'running here' "$tmp/zero.err" && fail "($mode refusal) ran here: $(cat "$tmp/zero.err")"
    if [ "$rc" = 0 ]; then # a lane was free: it went to a worker
      if [ "$mode" = attached ]; then this_mac "$out" && fail "($mode refusal) ran on this Mac"; fi
      stop_waiters
      continue
    fi
    [ "$rc" = 120 ] || fail "($mode refusal) want 120, got $rc: $(cat "$tmp/zero.err")"
    grep -q 'FLEET-ERROR 120 nothing_fits' "$tmp/zero.err" || fail "($mode refusal) not nothing_fits: $(cat "$tmp/zero.err")"
    grep -q 'waiting for' "$tmp/zero.err" && fail "($mode refusal) it waited: $(cat "$tmp/zero.err")"
    [ "$took" -lt 120 ] || fail "($mode refusal) took ${took}s"
    [ -z "$out" ] || fail "($mode refusal) printed: $out"
    waiters=""
    break
  done
done

# (3) With time to wait, all three say they wait for a full worker, then finish on one once the sleepers stop.
waiting_line() { grep -Eq "waiting for a lane \(.*($workers): " "$1"; }
try=0
while :; do
  try=$((try + 1)); [ "$try" -le 5 ] || fail "(wait) a lane was free on every one of 5 tries"
  fill
  : >"$tmp/dw.err"
  starting=1
  python3 -I -c "$SETSID" "$here/fleet" exec --wait-max 30m --cpus 1 -- hostname >"$tmp/att.out" 2>"$tmp/att.err" &
  att=$!
  pids="$pids $att"
  started
  starting=1
  dh=$(apart "$here/fleet" exec --detach --wait-max 30m --cpus 1 -- hostname 2>"$tmp/det.err") && rc=0 || rc=$?
  waiters="$waiters $dh"
  started
  [ "$rc" = 0 ] && [ -n "$dh" ] || fail "(wait) the detached exec did not start ($rc): $(cat "$tmp/det.err")"
  starting=1
  python3 -I -c "$SETSID" "$here/fleet" test --wait-max 30m --cpus 1 --shards 1 --json --runner "$runner" -- test_q.py >"$tmp/t.json" 2>"$tmp/t.err" &
  tp=$!
  pids="$pids $tp"
  started
  spoiled=""
  until_s=$(($(date +%s) + 120))
  while :; do
    "$here/fleet" wait --timeout 1 "$dh" >"$tmp/dw.out" 2>"$tmp/dw.now" && drc=0 || drc=$?
    cat "$tmp/dw.now" >>"$tmp/dw.err"
    grep -q 'running here' "$tmp/att.err" "$tmp/det.err" "$tmp/t.err" "$tmp/dw.err" && fail "(wait) a job went to this Mac"
    if [ "$drc" != 124 ]; then
      this_mac "$(cat "$tmp/dw.out")" && fail "(wait) the detached job ran on this Mac"
      [ "$drc" = 0 ] || fail "(wait) the detached job ended $drc: $(cat "$tmp/dw.err")"
      spoiled=1
    fi
    if [ -s "$tmp/att.out" ]; then this_mac "$(cat "$tmp/att.out")" && fail "(wait) the attached job ran on this Mac"; spoiled=1; fi
    [ ! -s "$tmp/t.json" ] || spoiled=1
    [ -z "$spoiled" ] || break
    kill -0 "$att" 2>/dev/null || fail "(wait) the attached exec ended early: $(cat "$tmp/att.err")"
    kill -0 "$tp" 2>/dev/null || fail "(wait) fleet test ended early: $(cat "$tmp/t.err")"
    if waiting_line "$tmp/att.err" && waiting_line "$tmp/dw.err" && waiting_line "$tmp/t.err"; then break; fi
    [ "$(date +%s)" -lt "$until_s" ] ||
      fail "(wait) not all three name a full worker after 2 minutes: $(cat "$tmp/att.err" "$tmp/dw.err" "$tmp/t.err")"
    sleep 3
  done
  [ -n "$spoiled" ] || break
  stop_waiters
done
grep -q 'this Mac is busy' "$tmp/att.err" "$tmp/dw.err" "$tmp/t.err" && fail "(wait) a job waited on this Mac's load"

stop_sleepers
in_time
wait "$att" || fail "the attached exec ended with $?: $(cat "$tmp/att.err")"
host=$(cat "$tmp/att.out")
[ -n "$host" ] || fail "the attached exec printed no hostname"
this_mac "$host" && fail "the attached exec ran on this Mac ($host)"
out=$("$here/fleet" wait --timeout 35m "$dh" 2>"$tmp/dw.err") || fail "the detached exec ended with $?: $(cat "$tmp/dw.err")"
[ -n "$out" ] || fail "the detached exec printed no hostname"
this_mac "$out" && fail "the detached exec ran on this Mac ($out)"
wait "$tp" || fail "fleet test ended with $?: $(cat "$tmp/t.err")"
py 'import json, sys
r = json.load(open(sys.argv[1]))
assert r["where"] == "workers" and r["shards"] and all(s["host"] != "local" for s in r["shards"]), r' "$tmp/t.json" ||
  fail "fleet test did not run on a worker"
grep -q 'running here' "$tmp/att.err" "$tmp/dw.err" "$tmp/t.err" && fail "a waiting job went to this Mac"
pids=""
waiters=""

end=$(($(date +%s) + 600))
while :; do
  "$here/fleet" probe >/dev/null 2>&1
  [ "$(figure free)" -lt 1 ] || break
  [ "$(date +%s)" -lt "$end" ] || fail "no lane is free 10 minutes after the sleepers stopped"
  sleep 5
done
echo "ok: exec queued on a full fleet"
