#!/bin/sh
# Measures how much load on this Mac slows ordinary work down, to pick the default of
# [local] load_max_per_core. Starts k CPU burners (stand-ins for drivers and test stacks) for
# k = 0 4 8 12 16 24; once load1 settles (300 s, or under 2% change in 15 s) it reads load1 per
# core and times `git status` and `python3 -c pass` five times each. The threshold is the load
# per core of the last k where both medians are still within twice the idle (k = 0) medians.
# Usage: sh tests/measure_load_threshold.sh [KS...]   Output: a table, then THRESHOLD <value>.
# Stops every burner it started on exit. Quiet Mac needed: waits up to 10 min for load1 < 1.0.
set -u
KS=${*:-"0 4 8 12 16 24"}
CORES=$(sysctl -n hw.ncpu 2>/dev/null || nproc)
REPO=$(cd "$(dirname "$0")/.." && pwd)
PIDS=""
stop_burners() { for p in $PIDS; do kill "$p" 2>/dev/null; done; PIDS=""; }
trap 'stop_burners' EXIT INT TERM

load1() {
  if [ -r /proc/loadavg ]; then cut -d' ' -f1 /proc/loadavg
  else sysctl -n vm.loadavg | tr -d '{}' | awk '{print $1}'; fi
}

# Wait for the machine to be quiet before the idle baseline.
t=0
while [ "$(load1 | awk '{print ($1 < 1.0)}')" != 1 ] && [ $t -lt 600 ]; do sleep 10; t=$((t + 10)); done
echo "start: load1 $(load1) after waiting ${t}s" >&2

settle() {
  start=$(date +%s); prev=$(load1); n=0
  while :; do
    sleep 5; n=$((n + 5)); cur=$(load1)
    now=$(date +%s)
    [ $((now - start)) -ge 300 ] && break
    if [ $n -ge 15 ]; then
      if awk -v a="$prev" -v b="$cur" 'BEGIN{d=(a>b?a-b:b-a); m=(a>b?a:b); exit !(m>0 && d/m < 0.02)}'; then break; fi
      prev=$cur; n=0
    fi
  done
}

# Median of five wall times (ms) of a command.
median_ms() {
  python3 -I - "$@" <<'PY'
import statistics, subprocess, sys, time
cmd = sys.argv[1:]
ts = []
for _ in range(5):
    t = time.perf_counter()
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ts.append((time.perf_counter() - t) * 1000)
print(f"{statistics.median(ts):.1f}")
PY
}

printf '%-3s %-7s %-9s %-10s %-10s\n' k load1 per_core git_ms py_ms
idle_git=""; idle_py=""; best=""
ok=1
for k in $KS; do
  stop_burners
  i=0
  while [ $i -lt "$k" ]; do yes >/dev/null & PIDS="$PIDS $!"; i=$((i + 1)); done
  settle
  l=$(load1)
  g=$(cd "$REPO" && median_ms git status --porcelain)
  p=$(median_ms python3 -c pass)
  pc=$(awk -v l="$l" -v c="$CORES" 'BEGIN{printf "%.2f", l/c}')
  printf '%-3s %-7s %-9s %-10s %-10s\n' "$k" "$l" "$pc" "$g" "$p"
  if [ -z "$idle_git" ]; then idle_git=$g; idle_py=$p; fi
  if [ $ok = 1 ] && awk -v g="$g" -v ig="$idle_git" -v p="$p" -v ip="$idle_py" 'BEGIN{exit !(g <= 2*ig && p <= 2*ip)}'; then
    best=$pc
  else
    ok=0
  fi
done
echo "THRESHOLD ${best:-unknown}"
