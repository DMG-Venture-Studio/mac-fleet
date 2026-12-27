#!/bin/bash
# SessionStart hook: add a few lines to the session's context saying whether the fleet is ready
# and when to use it. Reads cached state only (`fleet status --hook`, no SSH), gives up after
# FLEET_HOOK_TIMEOUT seconds (default 1.5), and never fails the session: it always exits 0,
# prints nothing on stderr, and prints nothing at all when fleet isn't set up, on a worker Mac,
# inside a lane, or when FLEET_HOOK=0.
# When `fleet status` is too slow (the first run after an install or update, while uv sets up
# fleet's environment), it starts that same command once more in the background, detached and
# single-flight, so the next session gets an answer in time. FLEET_HOOK_REFRESH=0 turns that off,
# and the background probe `fleet status` would start when the last probe is old.
exec 2>/dev/null
unset FLEET_HOOK_NEWS FLEET_HOOK_CLAIM  # only the foreground call below may claim a news line
[ "${FLEET_HOOK:-1}" = 0 ] && exit 0
[ -n "${FLEET_LANE:-}" ] && exit 0

here="$(cd "$(dirname "$0")" && pwd)" || exit 0
fleet="${FLEET_HOOK_FLEET:-$here/../bin/fleet}"  # override for tests
[ -x "$fleet" ] || exit 0

# Workers never drive (bin/fleet refuses there too; this skips even starting it).
prefix="${FLEET_PREFIX:-fleet-}"
name="${FLEET_HOSTNAME_OVERRIDE:-$(scutil --get LocalHostName 2>/dev/null || hostname -s 2>/dev/null)}"
lower="$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')"
case "$lower" in "$prefix"*) exit 0 ;; esac
[ -x "$HOME/.fleet/bin/lane" ] && exit 0

[ "${FLEET_HOOK_REFRESH:-1}" = 0 ] && export FLEET_STATUS_REFRESH=0

limit="${FLEET_HOOK_TIMEOUT:-1.5}"
out="$(mktemp "${TMPDIR:-/tmp}/fleet-hook.XXXXXX")" || exit 0
trap 'rm -f "$out" "$out.late" "$out.claim"' EXIT

# Too slow this time: finish the setup in the background for next time. One at a time; a lock
# left by a warm-up that died is ignored after 10 minutes.
warm_up() {
  [ "${FLEET_HOOK_REFRESH:-1}" = 0 ] && return 0
  local dir="${XDG_CACHE_HOME:-$HOME/.cache}/fleet" lock
  lock="$dir/hook-warm.lock"
  mkdir -p "$dir" || return 0
  if [ -d "$lock" ] && [ -n "$(find "$lock" -maxdepth 0 -mmin +10 2>/dev/null)" ]; then rmdir "$lock"; fi
  mkdir "$lock" 2>/dev/null || return 0
  set -m
  ( "$fleet" status --hook; rmdir "$lock" ) </dev/null >/dev/null 2>&1 &
  set +m
  return 0
}

set -m  # each job gets its own process group, so a timeout stops all of it (bin/fleet, uv, python)
FLEET_HOOK_NEWS=1 FLEET_HOOK_CLAIM="$out.claim" "$fleet" status --hook </dev/null >"$out" 2>/dev/null &
pid=$!
( sleep "$limit"; : >"$out.late"; kill -9 -- "-$pid" 2>/dev/null || kill -9 "$pid" 2>/dev/null ) </dev/null >/dev/null 2>&1 &
dog=$!
set +m
wait "$pid" 2>/dev/null
rc=$?
kill -9 -- "-$dog" 2>/dev/null || kill -9 "$dog" 2>/dev/null
if [ "$rc" != 0 ]; then
  [ -e "$out.late" ] && warm_up  # too slow: set up for next time
  exit 0  # failed, refused (a worker) or too slow: say nothing
fi
# At most six lines, each kept short enough to read.
head -n 6 "$out" | cut -c1-400
# The news line is out: without this mark its claim lapses and a later session says it.
[ -s "$out.claim" ] && : >"$(cat "$out.claim").shown"
exit 0
