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
  trap '' EXIT INT TERM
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
trap 'exit 1' INT TERM
fail() { echo "FAIL: $*" >&2; exit 1; }
py() { python3 -I -c "$@"; }

cpus=2
free=$("$here/fleet" status --json | py '
import json, sys
w = json.load(sys.stdin)["workers"]
print(sum(max(0, x["cpu_threads"] - x["lanes_running"]) for x in w if x["online"]))')
total=$("$here/fleet" status --json | py 'import json, sys; print(json.load(sys.stdin)["totals"]["cpu_threads"])')
[ "$free" -ge 4 ] || fail "the fleet has only $free free threads; the proof needs 4"
k=$((free / cpus)); [ "$k" -le 14 ] || k=14

# A throwaway repository of sleep tests; each run below is a clone of it.
mkdir -p "$tmp/base/tests"
git -C "$tmp/base" init -q
git -C "$tmp/base" config user.email proof@example.invalid
git -C "$tmp/base" config user.name proof
printf '[pytest]\naddopts = -p no:cacheprovider\n' >"$tmp/base/pytest.ini"
py 'import sys
k = int(sys.argv[1])
open(sys.argv[2] + "/tests/test_sleep.py", "w").write(
    "import time, pytest\n\n@pytest.mark.parametrize(\"n\", range(%d))\ndef test_s(n):\n    time.sleep(5)\n" % (4 * k))
open(sys.argv[2] + "/tests/test_hold.py", "w").write(
    "import time, pytest\n\n@pytest.mark.parametrize(\"n\", range(60))\ndef test_h(n):\n    time.sleep(45)\n")
open(sys.argv[2] + "/tests/test_quick.py", "w").write(
    "import pytest\n\n@pytest.mark.parametrize(\"n\", range(8))\ndef test_q(n):\n    pass\n")' "$k" "$tmp/base"
git -C "$tmp/base" add -A
git -C "$tmp/base" commit -qm proof
for c in A B C; do git clone -q "$tmp/base" "$tmp/$c"; done

# (1) Two runs started in the same second, together wanting twice the free threads.
for c in A B; do
  (cd "$tmp/$c" && exec "$here/fleet" test -q --json --shards "$k" --cpus "$cpus" --runner "$runner" -- tests/test_sleep.py \
     >"$tmp/$c.json" 2>"$tmp/$c.err") &
  pids="$pids $!"
done
for p in $pids; do wait "$p" || fail "(1) a run exited $?: $(tail -3 "$tmp/A.err" "$tmp/B.err")"; done
pids=""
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
  cp "$here/fleet.toml" "$2/fleet.toml"
  printf '\n[local]\nload_max_per_core = 1000\n' >>"$2/fleet.toml" # a busy main Mac must not hang a run-here step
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
(cd "$tmp/A" && exec "$here/fleet" test -q --shards "$k" --cpus "$cpus" --runner "$runner" -- tests/test_hold.py >/dev/null 2>&1) &
pids="$pids $!"
attempt=0
ok=""
while [ "$attempt" -lt 3 ]; do
  attempt=$((attempt + 1))
  t=0
  until [ "$(running_of "$tmp/A")" -ge 1 ]; do t=$((t + 1)); [ "$t" -le 60 ] || fail "(3) the holding run never had a shard running"; sleep 2; done
  if ! saturated; then
    n=$(free_now)
    [ "$n" -ge 1 ] || n=1
    (cd "$tmp/B" && exec "$here/fleet" test -q --shards "$n" --cpus 1 --runner "$runner" -- tests/test_hold.py >/dev/null 2>&1) &
    pids="$pids $!"
    sleep 20
  fi
  (cd "$tmp/C" && "$here/fleet" test -q --json --wait-max 0 --shards 2 --cpus 2 --runner "$runner" -- tests/test_quick.py \
     >"$tmp/zero.json" 2>"$tmp/zero.err")
  rc=$?
  if [ "$rc" = 120 ]; then ok=yes; break; fi
done
[ -n "$ok" ] || fail "(3) fleet not saturated: --wait-max 0 found room on $attempt tries"
grep -q 'fleet: FLEET-ERROR 120 nothing_fits' "$tmp/zero.err" || fail "(3) no FLEET-ERROR 120 line: $(tail -2 "$tmp/zero.err")"
grep -q 'running here' "$tmp/zero.err" && fail "(3) the run went here"
py 'import json, sys; r = json.load(open(sys.argv[1])); sys.exit(1 if r.get("shards") else 0)' "$tmp/zero.json" || fail "(3) shards ran"

echo "proof_fair_placement: ok"
