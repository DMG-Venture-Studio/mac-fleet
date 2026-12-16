#!/bin/bash
# Quick go/no-go before fanning out jobs: one SSH call per worker, all in parallel, about 3 s at most.
# Checks each worker is reachable and has the lane runner, disk, Docker (--docker makes it required)
# and this repo's worker setup. Exit 0: at least one worker can take a job. 1: none can (run locally).
# 2: fleet isn't set up here. Any other failure is reported as "run locally", never as an error to fix now.
#   preflight.sh [--docker] [--json] [--timeout SECONDS] [WORKER...]
here="$(cd "$(dirname "$0")" && pwd)"
fleet="$here/../../../bin/fleet"
[ -x "$fleet" ] || fleet="$(command -v fleet || true)"
if [ -z "$fleet" ]; then echo "fleet: not available here; run locally"; exit 2; fi
"$fleet" preflight "$@"
rc=$?
case "$rc" in
  0|1|2) exit "$rc" ;;
  *) echo "fleet preflight failed (exit $rc); run locally"; exit 1 ;;
esac
