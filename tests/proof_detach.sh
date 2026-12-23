#!/bin/sh
# Proof for the detach-and-fast-tests gate: detached jobs come back in the order they end, a made-up
# handle is refused by name beside a real one, and a job no worker can take still runs and is waitable.
# Needs the real fleet. Leaves the tree and the fleet as it found them.
set -u
cd "$(dirname "$0")/.." || exit 1
# A temp folder that failed to appear must stop the proof: its cleanup deletes "$tmp".
tmp=$(mktemp -d) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
handles=""
fail() { echo "FAIL: $*" >&2; exit 1; }

cleanup() {
  for h in $handles; do
    ./fleet stop "$h" >/dev/null 2>&1
    ./fleet collect "$h" --clean >/dev/null 2>&1
    git branch -D "lane/$h" >/dev/null 2>&1
  done
  rm -rf "$tmp"
}
trap cleanup EXIT INT TERM

detach() { # command -> sets $handle (not a subshell, so the cleanup knows every handle)
  handle=$(./fleet exec --detach -q --cpus 1 -- "$1" 2>"$tmp/exec.err") || fail "fleet exec --detach failed: $(cat "$tmp/exec.err")"
  [ -n "$handle" ] || fail "no handle printed"
  handles="$handles $handle"
}

wait_any() { # handles... ; sets out, rc; stderr in $tmp/err
  out=$(./fleet wait --any "$@" 2>"$tmp/err") && rc=0 || rc=$?
}

# The three must start at once: on a fleet other sessions have filled, one is queued and ends late, rightly.
room() { ./fleet probe >/dev/null 2>&1; ./fleet status --json | python3 -I -c '
import json, sys
sys.exit(0 if json.load(sys.stdin)["lanes_for_new_caller"]["free"] >= 3 else 1)'; }
give_up=$(( $(date +%s) + 300 ))
until room; do [ "$(date +%s)" -lt "$give_up" ] || fail "other sessions kept the fleet full: never 3 free lanes in 5 minutes"; sleep 10; done

detach 'sleep 30; echo long'; long=$handle
detach 'sleep 15; echo medium; exit 7'; medium=$handle
detach 'sleep 2; echo short'; short=$handle

wait_any not-a-handle "$long" "$medium" "$short"
[ "$out" = short ] && [ "$rc" = 0 ] || fail "first: want short/0, got '$out'/$rc"
grep -q 'unknown handle not-a-handle' "$tmp/err" || fail "stderr did not name not-a-handle: $(cat "$tmp/err")"
grep -q "unknown handle $long" "$tmp/err" && fail "a real handle was called unknown"

wait_any "$long" "$medium"
[ "$out" = medium ] && [ "$rc" = 7 ] || fail "second: want medium/7, got '$out'/$rc"

wait_any "$long"
[ "$out" = long ] && [ "$rc" = 0 ] || fail "third: want long/0, got '$out'/$rc"

wait_any "$short"
[ "$out" = short ] && [ "$rc" = 0 ] || fail "short again: want short/0, got '$out'/$rc"

out=$(./fleet wait not-a-handle 2>"$tmp/err") && rc=0 || rc=$?
[ "$rc" = 125 ] || fail "only an unknown handle: want 125, got $rc"
grep -q 'FLEET-ERROR' "$tmp/err" || fail "no FLEET-ERROR line for an unknown handle"

# No worker at all (an empty home): it runs here, in the background, and is still waitable.
home="$tmp/home"
mkdir "$home"
printf '[local]\nload_max_per_core = 1000\n' >"$home/fleet.toml" # a busy main Mac must not hang the run-here step
start=$(date +%s)
lh=$(env -u FLEET_STATE -u FLEET_CONFIG FLEET_HOME="$home" ./fleet exec --detach -q -- 'sleep 15; echo local; exit 3' 2>"$tmp/local.err") \
  || fail "local detach failed: $(cat "$tmp/local.err")"
took=$(( $(date +%s) - start ))
[ "$took" -le 10 ] || fail "local detach took ${took}s, want 10 or less (the job sleeps 15)"
[ -n "$lh" ] || fail "no handle from the local detach"
grep -q 'running here instead' "$tmp/local.err" || fail "no 'running here instead' on stderr"
out=$(env -u FLEET_STATE -u FLEET_CONFIG FLEET_HOME="$home" ./fleet wait --any "$lh" 2>/dev/null) && rc=0 || rc=$?
[ "$out" = local ] && [ "$rc" = 3 ] || fail "local: want local/3, got '$out'/$rc"

echo "proof_detach: ok"
