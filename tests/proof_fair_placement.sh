#!/bin/sh
# Live proof for the fair-test-placement gate, against the real fleet: two runs started together share it,
# a run that must run here says so and splits, and --wait-max 0 on a full fleet exits 120 with nothing here.
# Leaves the tree and the fleet as it found them: every process and lane it starts is stopped on exit.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
# A temp folder that failed to appear must stop the proof: its cleanup deletes "$tmp".
# (An empty mktemp once made `cd ""` stay in the repo, and the cleanup deleted the whole checkout.)
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac # the real path: lanes record the repository by it
pids=""
runner="uv run --no-project --with pytest --with pytest-xdist pytest"
cleanup() {
  trap '' HUP INT QUIT TERM # a second signal must not cut the cleanup short
  for p in $pids; do kill -TERM "$p" 2>/dev/null; done
  for p in $pids; do wait "$p" 2>/dev/null; done
  # Any lane of a throwaway checkout that is still going (a killed run cannot be trusted to have stopped it).
  "$here/fleet" lanes --json 2>/dev/null | python3 -I -c '
import json, sys
for l in json.load(sys.stdin):
    if l["state"] in ("reserved", "dispatched", "starting", "running") and (l.get("repo_path") or "").startswith(sys.argv[1]):
        print(l["id"])' "$tmp" | while read -r id; do "$here/fleet" stop "$id" >/dev/null 2>&1; done
  rm -rf "$tmp"
}
trap cleanup EXIT
# The shell runs a trap between commands, so a signal that lands between a start and the note of its pid only
# leaves a note, and the script ends once the cleanup knows the pid.
starting=""
interrupted=""
trap 'interrupted=1; [ -n "$starting" ] || exit 130' HUP INT QUIT TERM
started() { # after a start that is recorded: act on a signal that came meanwhile
  starting=""
  [ -z "$interrupted" ] || exit 130
}
fail() { echo "FAIL: $*" >&2; exit 1; }
py() { python3 -I -c "$@"; }
# A background run goes in a session of its own, where a signal to this process group does not reach it: the
# cleanup stops it. Started as a plain command, so $! is the run's own pid.
SETSID='import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])'
run_bg() { # checkout, output file, stderr file, fleet test arguments...
  dir=$1 out=$2 err=$3
  shift 3
  starting=1
  cd "$dir" || fail "no checkout $dir"
  python3 -I -c "$SETSID" "$here/fleet" test "$@" >"$out" 2>"$err" &
  bg=$!
  pids="$pids $bg"
  cd "$here" || exit 1
  started
}

cpus=2
# What a new caller may take, in one-thread lanes: each run below asks for this many 2-thread shards, so the two
# always want at least all the room, and a run that ignores its share leaves the other waiting.
room() {
  "$here/fleet" probe >/dev/null 2>&1
  k=$("$here/fleet" status --json | py 'import json, sys; print(json.load(sys.stdin)["lanes_for_new_caller"]["free"])')
  [ "$k" -ge 8 ]
}
wait_room() {
  give_up=$(($(date +%s) + 1800))
  until room; do [ "$(date +%s)" -lt "$give_up" ] || fail "a new caller could never take 8 lanes in 30 minutes"; sleep 10; done
  [ "$k" -le 14 ] || k=14
}
total=$("$here/fleet" status --json | py 'import json, sys; print(json.load(sys.stdin)["totals"]["cpu_threads"])')
wait_room

# A throwaway repository of sleep tests; each run below is a clone of it.
mkdir -p "$tmp/base/tests"
git -C "$tmp/base" init -q
git -C "$tmp/base" config user.email proof@example.invalid
git -C "$tmp/base" config user.name proof
printf '[pytest]\naddopts = -p no:cacheprovider\n' >"$tmp/base/pytest.ini"
py 'import sys
k = int(sys.argv[1])
open(sys.argv[2] + "/tests/test_sleep.py", "w").write(
    "import time, pytest\n\n@pytest.mark.parametrize(\"n\", range(%d))\ndef test_s(n):\n    time.sleep(20)\n" % (4 * k))
open(sys.argv[2] + "/tests/test_hold.py", "w").write(
    "import time, pytest\n\n@pytest.mark.parametrize(\"n\", range(60))\ndef test_h(n):\n    time.sleep(600)\n")
open(sys.argv[2] + "/tests/test_quick.py", "w").write(
    "import pytest\n\n@pytest.mark.parametrize(\"n\", range(8))\ndef test_q(n):\n    pass\n")' 14 "$tmp/base"
git -C "$tmp/base" add -A
git -C "$tmp/base" commit -qm proof
for c in A B C; do git clone -q "$tmp/base" "$tmp/$c"; done

# (1) Two runs started in the same second, together wanting twice the room. A try in which either waits before
# its first shard starts does not count: other sessions took the room, or one run took it all.
try=0
while :; do
  try=$((try + 1))
  [ "$try" -le 5 ] ||
    fail "(1) a run waited for a lane before its first shard on all 5 tries: other sessions took the room, or one run took it all"
  wait_room
  pids=""
  # Bounded: two runs each holding out for room the other wants must fail here, not wait forever.
  run_bg "$tmp/A" "$tmp/A.json" "$tmp/A.err" --json --wait-max 10m --shards "$k" --cpus "$cpus" --runner "$runner" -- tests/test_sleep.py
  run_bg "$tmp/B" "$tmp/B.json" "$tmp/B.err" --json --wait-max 10m --shards "$k" --cpus "$cpus" --runner "$runner" -- tests/test_sleep.py
  failed=""
  for p in $pids; do wait "$p" || failed=$?; done
  pids=""
  waited=""
  for c in A B; do
    # The first of "waiting" and "shard(s) on" is a waiting line: it waited before anything of it started.
    case "$(grep -Eo 'waiting for a lane|shard\(s\) on' "$tmp/$c.err" | head -n 1)" in waiting*) waited=1 ;; esac
  done
  [ -n "$waited" ] && continue
  [ -z "$failed" ] || fail "(1) a run exited $failed: $(tail -3 "$tmp/A.err" "$tmp/B.err")"
  break
done
"$here/fleet" lanes --all --json >"$tmp/lanes.json" || fail "(1) fleet lanes failed"
py '
import calendar, json, sys, time
tmp, total, cpus = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
lanes = json.load(open(tmp + "/lanes.json"))
def epoch(s):
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))
first_start, first_end = {}, {}
for c in "AB":
    r = json.load(open("%s/%s.json" % (tmp, c)))
    assert r["where"] == "workers" and "fallback" not in r, (c, r.get("where"), r.get("fallback"))
    assert r["exit"] == 0, (c, r["exit"])
    mine = [l for l in lanes if (l.get("test") or {}).get("run") == r["run"] and not l["id"].endswith("-c")]
    assert mine, c + ": no shard lanes named its run"
    share = r["share_shards"]
    spans = [(epoch(l["started"]), float(l["ended_at"]) if l.get("ended_at") else epoch(l["ended"])) for l in mine]
    at_once = max(sum(1 for a, b in spans if a <= t < b) for t, _ in spans)
    assert at_once <= share + 1, "%s held %d shards at once, share %d" % (c, at_once, share)
    assert share <= total // 2 // cpus, "%s share %d above half the fleet" % (c, share)
    first_start[c] = min(epoch(l["started"]) for l in mine)
    first_end[c] = min(float(l["ended_at"]) if l.get("ended_at") else epoch(l["ended"]) for l in mine)
    print("run %s: %d shards on workers, share %d, started %d, first ended %d" % (c, len(mine), share, first_start[c], first_end[c]))
assert max(first_start.values()) < min(first_end.values()), "one run had ended a shard before the other started any: %s %s" % (first_start, first_end)
' "$tmp" "$total" "$cpus" || fail "(1) the two runs did not share the fleet"

# (2) Nothing to run on: an empty home, then a home whose only worker cannot be reached.
two() { # name home
  mkdir -p "$2/state"
  sed 's/^# load_max_per_core = .*/load_max_per_core = 1000/' "$here/fleet.toml" >"$2/fleet.toml" # a busy main Mac must not hang a run-here step
  [ -z "${3:-}" ] || printf '{"%s": {"hostname": "unroutable", "ip": "192.0.2.1", "user": "nobody"}}\n' "$3" >"$2/state/known.json"
  (cd "$tmp/C" && FLEET_HOME="$2" "$here/fleet" test -q --json --shards 4 --cpus 2 --runner "$runner" -- tests/test_quick.py \
     >"$tmp/$1.json" 2>"$tmp/$1.err") || fail "(2) $1: exit $?: $(tail -3 "$tmp/$1.err")"
  head -n 1 "$tmp/$1.err" | grep -q '^fleet: running here: .' || fail "(2) $1: first stderr line is: $(head -n 1 "$tmp/$1.err")"
  py '
import json, sys
r = json.load(open(sys.argv[1]))
n, ncpu = len(r["shards"]), int(sys.argv[2])
assert r["where"] == "here" and r.get("fallback"), r.get("where")
assert all(s["host"] == "local" for s in r["shards"])
assert 2 <= n <= ncpu // 2, "%d shards on %d CPU threads" % (n, ncpu)' "$tmp/$1.json" "$(sysctl -n hw.ncpu)" || fail "(2) $1: summary"
}
two empty "$tmp/home-empty"
two unroutable "$tmp/home-unroutable" ghost

# (3) A saturated fleet and --wait-max 0.
saturated() { "$here/fleet" place --fresh --json --needs '{"cpus": 1}' | py 'import json, sys; sys.exit(0 if json.load(sys.stdin)["host"] is None else 1)'; }
running_of() { "$here/fleet" lanes --json | py '
import json, sys
print(sum(1 for l in json.load(sys.stdin) if l["state"] == "running" and (l.get("repo_path") or "").startswith(sys.argv[1])))' "$1"; }
free_now() { "$here/fleet" status --json | py '
import json, sys
w = json.load(sys.stdin)["workers"]
print(sum(max(0, x["cpu_threads"] - x["lanes_running"]) for x in w if x["online"]))'; }
# The holding run's tests take 600 s each, so it lasts 20 minutes or more at any share.
hold() { run_bg "$tmp/A" "$tmp/hold.out" "$tmp/hold.err" --shards "$k" --cpus "$cpus" --runner "$runner" -- tests/test_hold.py; holder=$bg; }
filler=""
hold
attempt=0
ok=""
while [ "$attempt" -lt 6 ]; do
  attempt=$((attempt + 1))
  kill -0 "$holder" 2>/dev/null || hold
  give_up=$(($(date +%s) + 600))
  until [ "$(running_of "$tmp/A")" -ge 1 ]; do
    [ "$(date +%s)" -lt "$give_up" ] || fail "(3) the holding run had no shard running after 10 minutes: $(tail -3 "$tmp/hold.err")"
    kill -0 "$holder" 2>/dev/null || hold
    sleep 5
  done
  if ! saturated && ! { [ -n "$filler" ] && kill -0 "$filler" 2>/dev/null; }; then
    n=$(free_now)
    [ "$n" -ge 1 ] || n=1
    run_bg "$tmp/B" "$tmp/fill.out" "$tmp/fill.err" --shards "$n" --cpus 1 --runner "$runner" -- tests/test_hold.py
    filler=$bg
    sleep 20
  fi
  (cd "$tmp/C" && "$here/fleet" test -q --json --wait-max 0 --shards 2 --cpus 2 --runner "$runner" -- tests/test_quick.py \
     >"$tmp/zero.json" 2>"$tmp/zero.err") && rc=0 || rc=$?
  grep -q 'running here\|runs here\|run here:' "$tmp/zero.err" "$tmp/hold.err" ${filler:+"$tmp/fill.err"} && fail "(3) a run went here"
  [ "$rc" = 0 ] || [ "$rc" = 120 ] || fail "(3) --wait-max 0 exited $rc: $(tail -3 "$tmp/zero.err")"
  py 'import json, sys
r = json.load(open(sys.argv[1]))
shards = r.get("shards") or []
assert all(s["host"] != "local" for s in shards), r
assert sys.argv[2] == "120" or shards, r' "$tmp/zero.json" "$rc" || fail "(3) a shard on this Mac, or exit 0 with none on a worker"
  if [ "$rc" = 120 ]; then ok=yes; break; fi
done
[ -n "$ok" ] || fail "(3) fleet not saturated: --wait-max 0 found room on $attempt tries"
grep -q 'fleet: FLEET-ERROR 120 nothing_fits' "$tmp/zero.err" || fail "(3) no FLEET-ERROR 120 line: $(tail -2 "$tmp/zero.err")"
grep -q 'running here' "$tmp/zero.err" && fail "(3) the run went here"
py 'import json, sys; r = json.load(open(sys.argv[1])); sys.exit(1 if r.get("shards") else 0)' "$tmp/zero.json" || fail "(3) shards ran"

echo "proof_fair_placement: ok"
