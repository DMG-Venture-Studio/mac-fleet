#!/bin/bash
# SessionStart hook: add a few lines to the session's context saying whether the fleet is ready
# and when to use it. Reads cached state only (`fleet status --hook`, no SSH), gives up after
# FLEET_HOOK_TIMEOUT seconds (default 1.5), and never fails the session: it always exits 0,
# prints nothing on stderr, and prints nothing at all when fleet isn't set up, on a worker Mac,
# inside a lane, or when FLEET_HOOK=0.
exec 2>/dev/null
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

limit="${FLEET_HOOK_TIMEOUT:-1.5}"
out="$(mktemp "${TMPDIR:-/tmp}/fleet-hook.XXXXXX")" || exit 0
trap 'rm -f "$out"' EXIT

set -m  # each job gets its own process group, so a timeout stops all of it (bin/fleet, uv, python)
"$fleet" status --hook </dev/null >"$out" 2>/dev/null &
pid=$!
( sleep "$limit"; kill -9 -- "-$pid" 2>/dev/null || kill -9 "$pid" 2>/dev/null ) </dev/null >/dev/null 2>&1 &
dog=$!
set +m
wait "$pid" 2>/dev/null
rc=$?
kill -9 -- "-$dog" 2>/dev/null || kill -9 "$dog" 2>/dev/null
[ "$rc" = 0 ] || exit 0  # failed, refused (a worker) or too slow (first run setting up uv, say): say nothing
# At most six lines, each kept short enough to read.
head -n 6 "$out" | cut -c1-400
exit 0
