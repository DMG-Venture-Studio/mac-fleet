#!/bin/sh
# Live proof for the driver-load-guard gate, on this Mac: with the limit far below today's load, --can-start says no
# naming the load and every run fleet would start here exits 120 main_mac_busy, at once or after --wait-max; far
# above, it says yes and a detached job runs here in a folder Spotlight skips. Stops what it starts and removes what
# it wrote.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac
export FLEET_NOTIFY=0
handles=""
waiting=""
fail() { echo "FAIL: $*" >&2; exit 1; }
cleanup() {
  trap '' HUP INT QUIT TERM # a second signal must not cut the cleanup short
  for h in $waiting; do FLEET_STATE="$tmp/state" FLEET_CONFIG="$tmp/low.toml" "$here/fleet" stop "$h" >/dev/null 2>&1; done
  for h in $handles; do FLEET_STATE="$tmp/state" FLEET_CONFIG="$tmp/high.toml" "$here/fleet" stop "$h" >/dev/null 2>&1; done
  sleep 1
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

printf '[local]\nload_max_per_core = 0.0001\n' >"$tmp/low.toml"
printf '[local]\nload_max_per_core = 100000\n' >"$tmp/high.toml"
mkdir -p "$tmp/state"

# (1) --can-start, below and above today's load.
out=$(FLEET_CONFIG="$tmp/low.toml" FLEET_STATE="$tmp/state" ./fleet status --can-start) && rc=0 || rc=$?
[ "$rc" = 1 ] || fail "(1) low limit: want exit 1, got $rc: $out"
echo "$out" | grep -Eq 'load [0-9.]+ is over' || fail "(1) the answer does not name the load: $out"
out=$(FLEET_CONFIG="$tmp/high.toml" FLEET_STATE="$tmp/state" ./fleet status --can-start) && rc=0 || rc=$?
[ "$rc" = 0 ] || fail "(1) high limit: want exit 0, got $rc: $out"
echo "$out" | grep -Eq 'load [0-9.]+' || fail "(1) the yes does not name the load: $out"

# (2) Nowhere to send it, the Mac over its limit and no time to wait: exit 120 at once, nothing run here.
mkdir "$tmp/clone"
git -C "$tmp/clone" init -q
git -C "$tmp/clone" config user.email proof@example.invalid
git -C "$tmp/clone" config user.name proof
printf 'def test_a():\n    pass\n' >"$tmp/clone/test_a.py"
git -C "$tmp/clone" add -A
git -C "$tmp/clone" commit -qm proof || fail "could not make the throwaway clone"
check() { # name, command...
  name=$1; shift
  start=$(date +%s)
  (cd "$tmp/clone" && FLEET_CONFIG="$tmp/low.toml" FLEET_STATE="$tmp/state" "$@" >"$tmp/$name.out" 2>"$tmp/$name.err") && rc=0 || rc=$?
  took=$(( $(date +%s) - start ))
  [ "$rc" = 120 ] || fail "(2) $name: want exit 120, got $rc: $(tail -3 "$tmp/$name.err")"
  [ "$took" -lt 120 ] || fail "(2) $name took ${took}s, want under 120"
  grep -q 'waiting for' "$tmp/$name.err" && fail "(2) $name waited: $(cat "$tmp/$name.err")"
  grep -Eq 'main_mac_busy: load [0-9.]* on [0-9]* cores' "$tmp/$name.err" || fail "(2) $name: no main_mac_busy line: $(cat "$tmp/$name.err")"
  grep -q 'running here' "$tmp/$name.err" && fail "(2) $name ran here"
  return 0
}
check exec "$here/fleet" exec --wait-max 0 -- true
check detach "$here/fleet" exec --detach --wait-max 0 -- true
check test "$here/fleet" test -q --wait-max 0 --runner "python3 -m pytest" -- test_a.py
[ ! -d "$tmp/state/detached" ] || [ -z "$(ls -A "$tmp/state/detached")" ] || fail "(2) a detached handle was made"

# (2b) The same with 5 s to wait: each says it waits for this Mac, then refuses, and its job never starts.
printf 'def test_m():\n    open(%s, "w").close()\n' "'$tmp/marker-test'" >"$tmp/clone/test_m.py"
git -C "$tmp/clone" add -A
git -C "$tmp/clone" commit -qm marker || fail "could not commit the marker test"
busy() { # name: its stderr in $tmp/$name.err
  grep -q 'this Mac is busy.*waiting for' "$tmp/$1.err" || fail "(2b) $1 did not say it waits for this Mac: $(cat "$tmp/$1.err")"
  grep -q 'main_mac_busy' "$tmp/$1.err" || fail "(2b) $1: no main_mac_busy line: $(cat "$tmp/$1.err")"
  grep -q 'running here' "$tmp/$1.err" && fail "(2b) $1 ran here"
  return 0
}
(cd "$tmp/clone" && FLEET_CONFIG="$tmp/low.toml" FLEET_STATE="$tmp/state" "$here/fleet" exec --wait-max 5s -- touch "$tmp/marker-exec" \
  >"$tmp/wexec.out" 2>"$tmp/wexec.err") && rc=0 || rc=$?
[ "$rc" = 120 ] || fail "(2b) exec: want 120, got $rc: $(cat "$tmp/wexec.err")"
busy wexec
(cd "$tmp/clone" && FLEET_CONFIG="$tmp/low.toml" FLEET_STATE="$tmp/state" "$here/fleet" test --wait-max 5s --runner "python3 -m pytest" -- test_m.py \
  >"$tmp/wtest.out" 2>"$tmp/wtest.err") && rc=0 || rc=$?
[ "$rc" = 120 ] || fail "(2b) test: want 120, got $rc: $(cat "$tmp/wtest.err")"
busy wtest
starting=1
dh=$(cd "$tmp/clone" && export FLEET_CONFIG="$tmp/low.toml" FLEET_STATE="$tmp/state" &&
  apart "$here/fleet" exec --detach --wait-max 5s -- touch "$tmp/marker-detach" 2>"$tmp/wdet.err") && rc=0 || rc=$?
waiting="$waiting $dh"
started
[ "$rc" = 0 ] && [ -n "$dh" ] || fail "(2b) detach: no handle ($rc): $(cat "$tmp/wdet.err")"
FLEET_CONFIG="$tmp/low.toml" FLEET_STATE="$tmp/state" "$here/fleet" wait --timeout 2m "$dh" >/dev/null 2>"$tmp/wwait.err" && rc=0 || rc=$?
[ "$rc" = 120 ] || fail "(2b) wait on the detached job: want 120, got $rc: $(cat "$tmp/wwait.err")"
grep -q 'main_mac_busy' "$tmp/wwait.err" || fail "(2b) the detached job did not end main_mac_busy: $(cat "$tmp/wwait.err")"
for m in "$tmp"/marker-*; do [ ! -e "$m" ] || fail "(2b) a refused job ran: $m"; done

# (3) Far above: a detached job runs here, its checkout in the folder Spotlight skips.
starting=1
handle=$(cd "$tmp/clone" && export FLEET_CONFIG="$tmp/high.toml" FLEET_STATE="$tmp/state" &&
  apart "$here/fleet" exec --detach -q -- sleep 60 2>"$tmp/high.err") && rc=0 || rc=$?
handles="$handles $handle"
started
[ "$rc" = 0 ] && [ -n "$handle" ] || fail "(3) the detached job did not start: $(cat "$tmp/high.err")"
[ -d "$tmp/state/detached/$handle/tree.noindex" ] || fail "(3) no tree.noindex under $tmp/state/detached/$handle: $(ls "$tmp/state/detached/$handle")"
[ ! -e "$tmp/state/detached/$handle/tree" ] || fail "(3) a plain tree folder exists beside it"
echo "ok: driver-load-guard on this Mac"
