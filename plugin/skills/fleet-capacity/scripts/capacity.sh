#!/bin/bash
# What the fleet can take right now: workers, online, last seen, free lanes, CPU threads, RAM,
# Docker, architectures, tools, and lanes running for this repo. From cached state, no SSH, under 1 s.
#   capacity.sh            verdict, one line of totals, a row per worker
#   capacity.sh --brief    verdict and totals only
#   capacity.sh --json     everything, machine-readable
#   capacity.sh --live     probe every worker first (several seconds), then the same report
here="$(cd "$(dirname "$0")" && pwd)"
fleet="$here/../../../bin/fleet"
[ -x "$fleet" ] || fleet="$(command -v fleet || true)"
if [ -z "$fleet" ]; then echo "not set up"; exit 0; fi
args=()
live=0
for a in "$@"; do
  if [ "$a" = --live ]; then live=1; else args+=("$a"); fi
done
if [ "$live" = 1 ]; then "$fleet" probe >/dev/null 2>&1 || true; args+=(--no-refresh); fi
exec "$fleet" status ${args[@]+"${args[@]}"}
