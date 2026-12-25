#!/bin/sh
# Proof for the detach-and-fast-tests gate: detached jobs come back in the order they end, a made-up
# handle is refused by name beside a real one, and a job no worker can take still runs and is waitable.
# Needs the real fleet. Leaves the tree and the fleet as it found them.
set -u
cd "$(dirname "$0")/.." || exit 1
# A temp folder that failed to appear must stop the proof: its cleanup deletes "$tmp".
tmp=$(mktemp -d) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
handles=""
lh=""
home="$tmp/home"
fail() { echo "FAIL: $*" >&2; exit 1; }

bare() { env -u FLEET_STATE -u FLEET_CONFIG FLEET_HOME="$home" ./fleet "$@"; } # a fleet with no worker at all

cleanup() {
  trap '' HUP INT QUIT TERM # a second signal must not cut the cleanup short
  [ -n "$lh" ] && bare stop "$lh" >/dev/null 2>&1
  for h in $handles; do
    ./fleet stop "$h" >/dev/null 2>&1
    ./fleet collect "$h" --clean >/dev/null 2>&1
    git branch -D "lane/$h" >/dev/null 2>&1
  done
  rm -rf "$tmp"
}
trap cleanup EXIT
# The shell runs a trap as soon as `fleet exec --detach` returns, before the new handle is recorded, so a
# signal during a start only leaves a note, and the script ends once the cleanup knows the handle.
starting=""
interrupted=""
trap 'interrupted=1; [ -n "$starting" ] || exit 130' HUP INT QUIT TERM

started() { # after a start whose handle is recorded: act on a signal that came meanwhile
  starting=""
  [ -z "$interrupted" ] || exit 130
}

# A closed terminal, Ctrl-C or a kill of the process group signals every process in it. A start runs in a
# session of its own, where none of them reaches it, so once begun it always ends with a handle.
apart() { python3 -I -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@"; }

detach() { # command -> sets $handle (not a subshell, so the cleanup knows every handle)
  starting=1
  handle=$(apart ./fleet exec --detach -q --remote-only --cpus 1 -- "$1" 2>"$tmp/exec.err") && rc=0 || rc=$?
  handles="$handles $handle"
  started
  [ "$rc" = 0 ] || fail "fleet exec --detach failed: $(cat "$tmp/exec.err")"
  [ -n "$handle" ] || fail "no handle printed"
}

wait_any() { # handles... ; sets out, rc; stderr in $tmp/err. A wait stuck on a held job fails.
  out=$(./fleet wait --any --timeout 35m "$@" 2>"$tmp/err") && rc=0 || rc=$?
}

lane_field() { # handle field -> the value in `fleet lanes`, empty while the job has no lane
  ./fleet lanes --json 2>/dev/null | python3 -I -c '
import json, sys
print(next((r.get(sys.argv[2]) or "" for r in json.load(sys.stdin) if r["id"] == sys.argv[1]), ""))' "$1" "$2"
}

until_field() { # handle field value-or-nonempty seconds
  end=$(( $(date +%s) + $4 ))
  while :; do
    got=$(lane_field "$1" "$2")
    if [ "$3" = any ] && [ -n "$got" ]; then return 0; fi
    [ "$got" = "$3" ] && return 0
    [ "$(date +%s)" -lt "$end" ] || fail "$1: $2 is '$got' after $4 s, want $3"
    sleep 3
  done
}

release() { # handle file: create the file on the job's worker
  until_field "$1" host any 1800
  starting=1
  apart ./fleet exec -q --remote-only --host "$got" --cpus 1 -- "touch $2" >/dev/null 2>"$tmp/release.err" && rc=0 || rc=$?
  started
  [ "$rc" = 0 ] || fail "could not release $1 on $got: $(cat "$tmp/release.err")"
}

held() { # file then-command -> a job that waits at most 40 minutes for the file, removes it, goes on
  # shellcheck disable=SC2016 # the job's shell on the worker expands these, not this one
  printf 'end=$(($(date +%%s)+2400)); while [ ! -e %s ] && [ $(date +%%s) -lt $end ]; do sleep 1; done; rm -f %s; %s' "$1" "$1" "$2"
}

# The three must start at once: on a fleet other sessions have filled, one is queued and ends late, rightly.
room() { ./fleet probe >/dev/null 2>&1; ./fleet status --json | python3 -I -c '
import json, sys
sys.exit(0 if json.load(sys.stdin)["lanes_for_new_caller"]["free"] >= 3 else 1)'; }
give_up=$(( $(date +%s) + 1800 ))
until room; do [ "$(date +%s)" -lt "$give_up" ] || fail "other sessions kept the fleet full: never 3 free lanes in 30 minutes"; sleep 10; done

# long and medium are held until this script releases them, so the finishing order is the script's.
token=$$_$(date +%s)
long_go=/tmp/fleet-proof-$token-long
medium_go=/tmp/fleet-proof-$token-medium
detach "$(held "$long_go" 'echo long')"; long=$handle
detach "$(held "$medium_go" 'echo medium; exit 7')"; medium=$handle
detach 'sleep 2; echo short'; short=$handle

wait_any not-a-handle "$long" "$medium" "$short"
[ "$out" = short ] && [ "$rc" = 0 ] || fail "first: want short/0, got '$out'/$rc"
grep -q 'unknown handle not-a-handle' "$tmp/err" || fail "stderr did not name not-a-handle: $(cat "$tmp/err")"
grep -q "unknown handle $long" "$tmp/err" && fail "a real handle was called unknown"

release "$medium" "$medium_go"
until_field "$medium" state failed 300
release "$long" "$long_go"
until_field "$long" state "done" 300

wait_any "$long" "$medium" # both have ended, long started first and is typed first
[ "$out" = medium ] && [ "$rc" = 7 ] || fail "second: want medium/7, got '$out'/$rc"

wait_any "$long"
[ "$out" = long ] && [ "$rc" = 0 ] || fail "third: want long/0, got '$out'/$rc"

wait_any "$short"
[ "$out" = short ] && [ "$rc" = 0 ] || fail "short again: want short/0, got '$out'/$rc"

out=$(./fleet wait not-a-handle 2>"$tmp/err") && rc=0 || rc=$?
[ "$rc" = 125 ] || fail "only an unknown handle: want 125, got $rc"
grep -q 'FLEET-ERROR' "$tmp/err" || fail "no FLEET-ERROR line for an unknown handle"

# No worker at all (an empty home): it runs here, in the background, and is still waitable.
mkdir "$home"
printf '[local]\nload_max_per_core = 1000\n' >"$home/fleet.toml" # a busy main Mac must not hang the run-here step
go="$tmp/go-local" # the job waits for this, so its handle coming back shows it runs in the background
job="end=\$((\$(date +%s)+300)); while [ ! -e '$go' ] && [ -d '$tmp' ] && [ \$(date +%s) -lt \$end ]; do sleep 1; done; echo local; exit 3"
starting=1
lh=$(apart env -u FLEET_STATE -u FLEET_CONFIG FLEET_HOME="$home" ./fleet exec --detach -q -- "$job" 2>"$tmp/local.err") && rc=0 || rc=$?
started
[ "$rc" = 0 ] || fail "local detach failed: $(cat "$tmp/local.err")"
[ -n "$lh" ] || fail "no handle from the local detach"
grep -q 'running here instead' "$tmp/local.err" || fail "no 'running here instead' on stderr"
bare wait --timeout 1 "$lh" >/dev/null 2>&1 && rc=0 || rc=$?
[ "$rc" = 124 ] || fail "local: want the job still running (124), got $rc"
: >"$go"
out=$(bare wait --any --timeout 5m "$lh" 2>/dev/null) && rc=0 || rc=$?
[ "$out" = local ] && [ "$rc" = 3 ] || fail "local: want local/3, got '$out'/$rc"

echo "proof_detach: ok"
