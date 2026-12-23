#!/bin/sh
# Live proof for the driver-load-guard gate, on this Mac: with the limit far below today's load, --can-start says no
# naming the load and every run fleet would start here exits 120 main_mac_busy at once; far above, it says yes and a
# detached job runs here in a folder Spotlight skips. Stops what it starts and removes what it wrote.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac
export FLEET_NOTIFY=0
handle=""
cleanup() {
  trap '' EXIT INT TERM
  [ -z "$handle" ] || FLEET_STATE="$tmp/state" FLEET_CONFIG="$tmp/high.toml" "$here/fleet" stop "$handle" >/dev/null 2>&1
  sleep 1
  rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
fail() { echo "FAIL: $*" >&2; exit 1; }

printf '[local]\nload_max_per_core = 0.0001\n' >"$tmp/low.toml"
printf '[local]\nload_max_per_core = 100000\n' >"$tmp/high.toml"
mkdir -p "$tmp/state"

# (1) --can-start, below and above today's load.
out=$(FLEET_CONFIG="$tmp/low.toml" FLEET_STATE="$tmp/state" ./fleet status --can-start) && rc=0 || rc=$?
[ "$rc" = 1 ] || fail "(1) low limit: want exit 1, got $rc: $out"
echo "$out" | grep -Eq 'load [0-9.]+ is over' || fail "(1) the answer does not name the load: $out"
out=$(FLEET_CONFIG="$tmp/high.toml" FLEET_STATE="$tmp/state" ./fleet status --can-start) && rc=0 || rc=$?
[ "$rc" = 0 ] || fail "(1) high limit: want exit 0, got $rc: $out"

# (2) Nowhere to send it and the Mac over its limit: exit 120 inside 10 s, nothing run here.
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
  [ "$took" -le 10 ] || fail "(2) $name took ${took}s, want 10 or less"
  grep -Eq 'main_mac_busy: load [0-9.]* on [0-9]* cores' "$tmp/$name.err" || fail "(2) $name: no main_mac_busy line: $(cat "$tmp/$name.err")"
  grep -q 'running here' "$tmp/$name.err" && fail "(2) $name ran here"
  return 0
}
check exec "$here/fleet" exec --wait-max 0 -- true
check detach "$here/fleet" exec --detach --wait-max 0 -- true
check test "$here/fleet" test -q --wait-max 0 --runner "python3 -m pytest" -- test_a.py
[ ! -d "$tmp/state/detached" ] || [ -z "$(ls -A "$tmp/state/detached")" ] || fail "(2) a detached handle was made"

# (3) Far above: a detached job runs here, its checkout in the folder Spotlight skips.
handle=$(cd "$tmp/clone" && FLEET_CONFIG="$tmp/high.toml" FLEET_STATE="$tmp/state" "$here/fleet" exec --detach -q -- sleep 60) ||
  fail "(3) the detached job did not start"
[ -d "$tmp/state/detached/$handle/tree.noindex" ] || fail "(3) no tree.noindex under $tmp/state/detached/$handle: $(ls "$tmp/state/detached/$handle")"
[ ! -e "$tmp/state/detached/$handle/tree" ] || fail "(3) a plain tree folder exists beside it"
echo "ok: driver-load-guard on this Mac"
