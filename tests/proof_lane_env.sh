#!/bin/sh
# Live proof for the lane-env-hygiene gate, against the real fleet: a lane dials the worker's Docker as a client
# library does, two lanes at once get different ports, a second checkout knows the test times, and a missing
# engine is named. It needs the workers to run this checkout's lane runner (`fleet up`).
# Leaves the fleet as it found it: every run it starts is stopped, and what it wrote is removed, on exit.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
# A temp folder that failed to appear must stop the proof: its cleanup deletes "$tmp".
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac
export FLEET_NOTIFY=0
token="$$-$(date +%s)"
ports="/tmp/fleet-proof-ports-$token"
pids=""
port_host=""
made="$tmp/made"
: >"$made"
cleanup() {
  trap '' EXIT INT TERM
  for p in $pids; do kill -TERM "$p" 2>/dev/null; done
  for p in $pids; do wait "$p" 2>/dev/null; done
  "$here/fleet" lanes --json 2>/dev/null | python3 -I -c '
import json, sys
for l in json.load(sys.stdin):
    if l["state"] in ("reserved", "dispatched", "starting", "running") and (l.get("repo_path") or "").startswith(sys.argv[1]):
        print(l["id"])' "$tmp" | while read -r id; do "$here/fleet" stop "$id" >/dev/null 2>&1; done
  if [ -n "$port_host" ]; then "$here/fleet" exec --host "$port_host" --remote-only -q -- rm -rf "$ports" "$ports.done" >/dev/null 2>&1; fi
  while IFS= read -r path; do [ -n "$path" ] && rm -rf "${path:?}"; done <"$made"
  rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
fail() { echo "FAIL: $*" >&2; exit 1; }
py() { python3 -I -c "$@"; }

# A throwaway repository with a root commit of its own, so its test times are its own.
base="$tmp/proof-lane-env"
mkdir -p "$base/tests"
printf '[project]\nname = "proof-lane-env"\nversion = "0"\nrequires-python = ">=3.11"\n\n[dependency-groups]\ndev = ["pytest>=8"]\n\n[tool.uv]\npackage = false\n' >"$base/pyproject.toml"
printf 'proof run %s\n' "$token" >"$base/README"
cat >"$base/ping.py" <<'EOF'
import os, socket


def ping(path):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        s.connect(path)
        s.sendall(b"GET /_ping HTTP/1.1\r\nHost: docker\r\nConnection: close\r\n\r\n")
        got = b""
        # Stop at the body: an engine may keep the connection open whatever the request asks.
        while not got.endswith(b"\r\n\r\nOK") and (chunk := s.recv(4096)):
            got += chunk
    return got.startswith(b"HTTP/1.") and got.endswith(b"OK")


def endpoint():
    host = os.environ.get("DOCKER_HOST", "")
    return host[len("unix://"):] if host.startswith("unix://") else "/var/run/docker.sock"
EOF
printf 'from ping import endpoint, ping\n\n\ndef test_docker():\n    assert ping(endpoint())\n\n\ndef test_a():\n    pass\n\n\ndef test_b():\n    pass\n\n\ndef test_c():\n    pass\n' >"$base/tests/test_lane.py"
printf '[pytest]\naddopts = -p no:cacheprovider\npythonpath = .\n' >"$base/pytest.ini"
git -C "$base" init -q
git -C "$base" config user.email proof@example.invalid
git -C "$base" config user.name proof
(cd "$base" && uv lock -q) || fail "uv lock failed for the throwaway repository"
git -C "$base" add -A
git -C "$base" commit -qm "proof $token"

workers() { # <python expression on a worker view w>: names of the workers it holds for, from a live probe
  "$here/fleet" probe --json | py 'import json, sys; print(" ".join(w["name"] for w in json.load(sys.stdin) if eval(sys.argv[1], {"w": w})))' "$1"
}
up=$(workers 'w["reachable"] and w["docker"]') || fail "fleet probe failed"
[ -n "$up" ] || fail "no online worker has Docker up"
first=${up%% *}

# (1) In a lane on each, a client library's way to Docker answers, through the worker's active context.
PING=$(cat <<'EOF'
import os, subprocess, sys
from ping import endpoint, ping
if not ping(endpoint()):
    sys.exit("no OK from " + endpoint())
print("OK")
print("saw=" + os.environ.get("DOCKER_HOST", ""))
env = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "DOCKER_CONTEXT")}
def docker(*a):
    return subprocess.run(["docker", "context", *a], env=env, capture_output=True, text=True, check=True).stdout.strip()
print("context=" + docker("inspect", "--format", "{{.Endpoints.docker.Host}}", docker("show")))
try:
    answers = ping("/var/run/docker.sock")
except OSError:
    answers = False
print("default=" + ("answers" if answers else "silent"))
EOF
)
for w in $up; do
  (cd "$base" && "$here/fleet" exec --host "$w" --remote-only -q --wait-max 5m -- python3 -c "$PING") >"$tmp/ping-$w" 2>&1 \
    || fail "(1) $w: $(tail -5 "$tmp/ping-$w")"
  grep -qx OK "$tmp/ping-$w" || fail "(1) $w: no OK: $(cat "$tmp/ping-$w")"
  saw=$(sed -n 's/^saw=//p' "$tmp/ping-$w")
  context=$(sed -n 's/^context=//p' "$tmp/ping-$w")
  [ -n "$saw" ] && [ "$saw" = "$context" ] || fail "(1) $w: the lane saw DOCKER_HOST='$saw', the active context is '$context'"
  echo "(1) $w: OK through $saw; with DOCKER_HOST unset the default socket $(sed -n 's/^default=//p' "$tmp/ping-$w")"
done

# (2) Two lanes at once on one worker get blocks of ports that don't overlap.
# shellcheck disable=SC2016
MEET='d=$1; mkdir -p "$d"; echo "$FLEET_PORT_BASE" >"$d/$FLEET_LANE"; i=0
while [ "$(ls "$d" | wc -l)" -lt 2 ] && [ $i -lt 60 ]; do sleep 1; i=$((i+1)); done
echo "base=$FLEET_PORT_BASE count=$FLEET_PORT_COUNT seen=$(ls "$d" | wc -l | tr -d " ")"
mkdir "$d.done" 2>/dev/null || rm -rf "$d" "$d.done"'
port_host=$first
for n in 1 2; do
  (cd "$base" && exec "$here/fleet" exec --host "$first" --remote-only -q --wait-max 5m -- sh -c "$MEET" sh "$ports") >"$tmp/port-$n" 2>&1 &
  pids="$pids $!"
done
for p in $pids; do wait "$p" || fail "(2) a lane exited $?: $(tail -3 "$tmp/port-1" "$tmp/port-2")"; done
pids=""
py '
import re, sys
got = [re.search(r"^base=(\d+) count=(\d+) seen=(\d+)$", open(p).read(), re.M) for p in sys.argv[1:]]
assert all(got), [open(p).read() for p in sys.argv[1:]]
(a, na, sa), (b, nb, sb) = (tuple(map(int, m.groups())) for m in got)
assert sa == sb == 2, "the two lanes never ran at once"
assert na == nb == 100 and abs(a - b) >= 100, (a, na, b, nb)
print("(2) two lanes at once: ports from %d and %d, 100 each" % (a, b))' "$tmp/port-1" "$tmp/port-2" || fail "(2) port blocks"

# (3) Test times belong to the repository: two checkouts with the same remote written two ways, and one cloned
# from the first's folder. The real state and config: a temporary state knows no workers.
durations=$(PYTHONPATH="$here" python3 -c 'from fleet_lib import config, testrun; import sys; print(testrun._durations_path(sys.argv[1])); print(config.TEST_RUNS)' \
  "$(git -C "$base" rev-list --max-parents=0 HEAD)") || fail "(3) could not find the state folder"
store=$(printf '%s\n' "$durations" | sed -n 1p)
runs=$(printf '%s\n' "$durations" | sed -n 2p)
echo "$store" >>"$made"
git clone -q "$base" "$tmp/proof-lane-env-1"
git clone -q "$base" "$tmp/proof-lane-env-2"
git -C "$tmp/proof-lane-env-1" remote set-url origin https://example.invalid/o/r.git
git -C "$tmp/proof-lane-env-2" remote set-url origin git@example.invalid:o/r
git clone -q "$tmp/proof-lane-env-1" "$tmp/proof-lane-env-3"
for n in 1 2 3; do
  want="4 known, 0 guessed"
  [ "$n" != 1 ] || want="0 known, 4 guessed"
  echo "$runs/last-proof-lane-env-$n.json" >>"$made"
  (cd "$tmp/proof-lane-env-$n" && "$here/fleet" test -q --docker --shards 2 --wait-max 5m) >"$tmp/test-$n" 2>&1
  rc=$?
  sed -n 's/^junit: \(.*\)\/junit\.xml.*/\1/p' "$tmp/test-$n" >>"$made"
  [ "$rc" = 0 ] || fail "(3) checkout $n: exit $rc: $(tail -15 "$tmp/test-$n")"
  line=$(grep '^fleet test:' "$tmp/test-$n")
  for part in "4 passed" "2 shards on" "durations: $want" "on the workers"; do
    case "$line" in *"$part"*) ;; *) fail "(3) checkout $n: the summary lacks '$part': $line" ;; esac
  done
  echo "(3) checkout $n: $line"
done

# (4) Break step: a worker with no engine names what is missing, not a socket it guessed.
missing() { # <label> <words expected> <shell line run on the worker>
  (cd "$base" && "$here/fleet" exec --host "$first" --remote-only -q --wait-max 5m -- sh -c "$3") >"$tmp/env-$1" 2>&1
  rc=$?
  [ "$rc" = 3 ] || fail "(4) $1: exit $rc, not 3: $(cat "$tmp/env-$1")"
  grep -qF "$2" "$tmp/env-$1" || fail "(4) $1: expected '$2': $(cat "$tmp/env-$1")"
  ! grep -qE 'docker\.sock|Cannot connect' "$tmp/env-$1" || fail "(4) $1: names a socket: $(cat "$tmp/env-$1")"
  echo "(4) $1: $(grep -F "$2" "$tmp/env-$1")"
}
# shellcheck disable=SC2016,SC2088
missing no-cli "no Docker engine here (no docker CLI)" 'PATH=/usr/bin:/bin ~/.fleet/bin/lane docker-env'
# shellcheck disable=SC2016,SC2088
missing no-context 'context `gone`' 'DOCKER_CONFIG=$(mktemp -d) DOCKER_CONTEXT=gone ~/.fleet/bin/lane docker-env'
silent=$(workers 'w["reachable"] and not w["docker"] and not w.get("docker_why")') || fail "(4) fleet probe failed"
[ -z "$silent" ] || fail "(4) Docker is down with no reason on: $silent"

echo "proof_lane_env: ok"
