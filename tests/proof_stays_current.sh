#!/bin/sh
# Live proof for the fleet-stays-current gate, against one idle worker (decision live-proof-runs-fleet-up):
# the version rows read without changing anything; the lane runner and Claude Code are pinned back and let go;
# a fix waits for a lane while a second one is refused and new work still lands; then it updates and can be undone.
# Ends with that worker current, or says that it is not and exits non-zero.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here" || exit 1
tmp=$(mktemp -d) && tmp=$(cd "$tmp" && pwd -P) && [ -d "$tmp" ] || { echo "FAIL: mktemp -d failed (is TMPDIR writable?)" >&2; exit 1; }
case "$tmp" in "$here" | "$here"/* | / | "$HOME") echo "FAIL: temp folder $tmp is not a temp folder" >&2; exit 1 ;; esac

fail() { echo "FAIL: $*" >&2; exit 1; }
py() { python3 -I -c "$@"; }
fleet="$here/fleet"
w="" lane="" first="" second="" changed=""

# What the worker's rows say: "<item> <state>" lines; a deleted project's row can't be updated, so it is left out.
rows() {
  "$fleet" doctor --json >"$tmp/doctor.json" 2>"$tmp/doctor.err"
  py 'import json, sys
for r in json.load(open(sys.argv[1]))["versions"]:
    if r["mac"] == sys.argv[2] and r["project"] != "(deleted)": print(r["item"], r["state"])' "$tmp/doctor.json" "$w"
}
state_of() { rows | awk -v i="$1" '$1 == i { print $2; exit }'; }
expect() { got=$(state_of "$1"); [ "$got" = "$2" ] || fail "$1 on $w reads '$got', expected '$2'"; echo "ok: $1 reads $2"; }

cleanup() {
  rc=$?
  trap '' HUP INT QUIT TERM
  for p in $first $second; do wait "$p" 2>/dev/null; done
  [ -z "$lane" ] || "$fleet" stop "$lane" >/dev/null 2>&1
  if [ -n "$changed" ]; then
    "$fleet" doctor --unpin lane --only "$w" --wait-max 5m
    "$fleet" doctor --unpin claude-code --only "$w" --wait-max 5m
    "$fleet" doctor --fix --only "$w" --wait-max 5m --yes
    if rows | grep -q ' behind$\| pinned$'; then
      echo "worker $w left behind: run fleet doctor --fix --only $w" >&2
      rc=1
    fi
  fi
  rm -rf "$tmp"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' HUP INT QUIT TERM

state=$(uv run --quiet python -c 'from fleet_lib import config; print(config.STATE)') || fail "couldn't find fleet's state folder"

# An online worker with every lane free, for up to 5 minutes.
give_up=$(($(date +%s) + 300))
while :; do
  w=$("$fleet" probe --json 2>/dev/null | py 'import json, sys
d = json.load(sys.stdin)
for v in (d["hosts"] if isinstance(d, dict) else d):
    if v.get("reachable") and v.get("lane_runner") and not v.get("lanes_running"):
        print(v["name"]); break')
  [ -n "$w" ] && break
  [ "$(date +%s)" -lt "$give_up" ] || fail "no online worker had every lane free within 5 minutes"
  sleep 15
done
echo "worker: $w"

snapshot() { find "$state/versions" -type f -exec shasum {} + 2>/dev/null | sort; }
before=$(snapshot)
rows >/dev/null
[ "$(snapshot)" = "$before" ] || fail "plain doctor changed $state/versions"
py 'import json, sys
d = json.load(open(sys.argv[1]))
rows = d["versions"]
macs = ["local"] + [h["name"] for h in d["hosts"] if h["reachable"]]
for m in macs:
    assert any(r["mac"] == m for r in rows), f"no version row for {m}"
for r in rows:
    assert r["state"] in ("current", "behind", "ahead", "pinned", "unknown"), r
    assert r["state"] != "unknown" or r["reason"], r
    assert r["state"] != "current" or (r["version"] and r["latest"]), r
print("ok: a row for", ", ".join(macs))' "$tmp/doctor.json" || fail "the version rows are wrong"

# An "older" lane runner: this one plus a comment line, so its checksum differs.
{ cat worker/lane; echo "# proof: an older runner"; } >"$tmp/lane"
old=$(shasum -a 256 "$tmp/lane" | cut -d' ' -f1)
[ "$old" != "$(shasum -a 256 worker/lane | cut -d' ' -f1)" ] || fail "the older runner's checksum does not differ"
mkdir -p "$state/versions/lane" && cp "$tmp/lane" "$state/versions/lane/$old"
changed=1
"$fleet" doctor --pin "lane=$old" --only "$w" --wait-max 5m --yes || fail "pinning the lane runner failed"
expect lane-runner pinned
"$fleet" doctor --unpin lane --only "$w" --wait-max 5m || fail "unpin lane failed"
expect lane-runner behind

# Claude Code one released version back from the latest.
older=$(py 'import json, urllib.request
p = json.load(urllib.request.urlopen("https://registry.npmjs.org/@anthropic-ai/claude-code", timeout=30))
latest = p["dist-tags"]["latest"]
key = lambda v: tuple(int(x) for x in v.split("."))
print(max((v for v in p["versions"] if "-" not in v and key(v) < key(latest)), key=key))') || fail "couldn't read npm's versions"
"$fleet" doctor --pin "claude-code=$older" --only "$w" --wait-max 5m --yes || fail "pinning Claude Code $older failed"
expect claude-code pinned
"$fleet" doctor --unpin claude-code --only "$w" --wait-max 5m || fail "unpin claude-code failed"
expect claude-code behind

# A fix waits for a running lane; a second is refused; new work still lands beside it.
lane=$("$fleet" exec --host "$w" --detach -q -- sleep 600) || fail "couldn't start the long lane"
"$fleet" doctor --fix --only "$w" --wait-max 2m --yes >"$tmp/first.out" 2>&1 &
first=$!
give_up=$(($(date +%s) + 90))
until grep -q "waiting for a lane" "$tmp/first.out"; do
  kill -0 "$first" 2>/dev/null || { cat "$tmp/first.out"; fail "the first fix ended instead of waiting"; }
  [ "$(date +%s)" -lt "$give_up" ] || fail "the first fix never said it was waiting"
  sleep 2
done
"$fleet" doctor --fix --only "$w" --wait-max 5m --yes >"$tmp/second.out" 2>&1
rc=$?
if [ "$rc" != 1 ] || ! grep -q "another fix is running (pid " "$tmp/second.out"; then cat "$tmp/second.out"; fail "the second fix exited $rc"; fi
echo "ok: a second fix is refused"
"$fleet" exec --host "$w" -q -- sleep 5 || fail "a short job on $w did not run while the fix waited"
"$fleet" lanes --json | py 'import json, sys
rows = json.load(sys.stdin)
assert any(x["id"] == sys.argv[1] and x["state"] in ("starting", "running", "dispatched") for x in rows), "the long lane was disturbed"' "$lane" ||
  fail "the long lane is no longer running"
echo "ok: the lane is untouched"
"$fleet" stop "$lane" >/dev/null || fail "couldn't stop the long lane"
lane=""
wait "$first"
rc=$?
first=""
cat "$tmp/first.out"
[ "$rc" = 0 ] || fail "the first fix exited $rc"
for item in "lane runner" "Claude Code"; do
  grep -q "updated  $item on $w: .*undo: fleet doctor --pin " "$tmp/first.out" || fail "$item was not reported updated with its undo"
done

undo=$(sed -n 's/.*undo: fleet doctor --pin \(lane=[0-9a-f]*\) --only .*/\1/p' "$tmp/first.out" | head -n 1)
"$fleet" doctor --pin "$undo" --only "$w" --wait-max 5m --yes || fail "the lane runner's undo failed"
expect lane-runner pinned
"$fleet" doctor --unpin lane --only "$w" --wait-max 5m || fail "unpin after the undo failed"
"$fleet" doctor --fix --only "$w" --wait-max 5m --yes || fail "the last fix failed"
rows >"$tmp/last"
if grep -v ' current$' "$tmp/last"; then fail "not every row of $w is current"; fi
changed=""
echo "PASS: $w is current"
