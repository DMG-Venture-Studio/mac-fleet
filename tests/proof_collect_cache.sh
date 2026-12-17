#!/bin/sh
# Proof for the detach-and-fast-tests gate: a repeated `fleet test` skips collecting and says so, and a
# changed test list collects afresh. Needs the real fleet. Leaves the tree as it found it.
set -u
cd "$(dirname "$0")/.." || exit 1
tmp=$(mktemp -d)
extra=tests/test_proof_cache_tmp.py
cleanup() { rm -f "$extra"; rm -rf "$tmp"; }
trap cleanup EXIT INT TERM
fail() { echo "FAIL: $*" >&2; exit 1; }
sel='test_exec.py or test_proof_cache_tmp.py'

field() { python3 -I -c 'import json,sys; v=json.load(open(sys.argv[1]))
print(sum(v["counts"].values()) if sys.argv[2]=="tests" else v[sys.argv[2]])' "$tmp/out.json" "$1"; }
run() { # name args...
  name=$1; shift
  ./fleet test -q --wait-max 5m --json "$@" -- tests -k "$sel" >"$tmp/out.json" 2>"$tmp/$name.err"
  rc=$?
  [ "$rc" = 0 ] || [ "$rc" = 1 ] || fail "$name: fleet test exited $rc: $(tail -3 "$tmp/$name.err")"
}

run first --recollect
[ "$(field collection)" = collected ] || fail "first: want collected, got $(field collection)"
n1=$(field tests); c1=$(field collect_s)

run second
[ "$(field collection)" = cached ] || fail "second: want cached, got $(field collection)"
[ "$(field tests)" = "$n1" ] || fail "second: $(field tests) tests, the first had $n1"
python3 -I -c 'import sys; sys.exit(0 if float(sys.argv[2]) < float(sys.argv[1]) else 1)' "$c1" "$(field collect_s)" \
  || fail "second: collect_s $(field collect_s) is not below the first's $c1"

line=$(./fleet test -q --wait-max 5m -- tests -k "$sel" 2>/dev/null | head -n 1)
case "$line" in *"collection cached"*) ;; *) fail "third: first summary line lacks 'collection cached': $line" ;; esac

printf 'def test_proof_cache_tmp():\n    pass\n' >"$extra"
run fourth
[ "$(field collection)" = collected ] || fail "fourth: want collected after a new test file, got $(field collection)"
[ "$(field tests)" = "$((n1 + 1))" ] || fail "fourth: want $((n1 + 1)) tests, got $(field tests)"

echo "proof_collect_cache: ok"
