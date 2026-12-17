#!/bin/sh
# release-check.sh: what a project can release now, and whether a given commit may be released.
# A release (a v* tag, which a release workflow promotes to production) must carry only accepted
# work. Gates are accepted on staging after their code is on main, so the tip of main usually holds
# a gate still in flight; the release is therefore the newest commit with no gate in flight (no
# docs/plan.md, and no plan under docs/plan/), where everything on it was accepted, not the tip.
#
# It reads the ledger in both layouts gate-items.sh describes, and at any commit whichever that
# commit had: the done record is docs/done.md together with each docs/done/<gate>.md.
#
# It is self-contained (POSIX sh, awk and git, no other plugin file) because it is copied into
# each project: a release workflow runs in GitHub Actions, where the plugin is not installed.
#
#   sh release-check.sh <previous-tag | none> [project-dir]
#       Proposes the release: on stdout, "commit: <sha>", "version: <vX.Y.Z>", a blank line, then
#       release notes, one section per gate shipped since <previous-tag> (every shipped gate with
#       "none"), each with its summary, date, who accepted it and their words.
#   sh release-check.sh <previous-tag | none> --at <tag-or-commit> [project-dir]
#       Checks that commit instead of choosing one (the release workflow, on the pushed tag), and
#       prints only the release notes, ready to be a release's body.
#   sh release-check.sh <previous-tag | none> --commit [project-dir]
#       Prints only the commit it would release.
#   sh release-check.sh --install [project-dir]   copy this file to scripts/serial-build/
#   sh release-check.sh --version
#
# An entry of the done record that records the owner's demo of a whole stage (ship-gate.sh
# --stage-demo; it carries a "Stage demo: <name>" line) is not a gate. It is checked like every
# entry (its checksum, its Accepted line), but it is not counted as shipped, raises no version
# number, and has no section in the notes: with only such entries since the tag, there is
# nothing to release.
#
# The version: the previous tag's [prefix]vX.Y.Z (see tagp below) with the minor number raised when any gate since shipped
# from a stage other than "regressions", else the patch number; v0.1.0 when there is none.
# Exit 0: releasable. 1: refused, each reason on stderr (the commit has a gate in flight; a done
# entry since the tag has no ship-gate checksum, one that no longer matches, or no Accepted line).
# 3: nothing to release (no gate shipped since the tag, or no commit without a gate in flight).
# 2: usage (an unknown tag or commit, no ledger, not a git repository).
set -eu

VERSION=5
case "${1:-}" in
  --version) echo "$VERSION"; exit 0 ;;
  --install)
    dir=${2:-.} to=${2:-.}/scripts/serial-build/release-check.sh
    mkdir -p "$dir/scripts/serial-build"
    cmp -s "$0" "$to" || cp "$0" "$to"
    echo "release-check: $to is version $VERSION; commit it so the release workflow can run it."
    exit 0 ;;
  ''|-*) echo "usage: sh release-check.sh <previous-tag | none> [--at <ref> | --commit] [project-dir] | --install [project-dir] | --version" >&2; exit 2 ;;
esac
since=$1; shift
at= only=
case "${1:-}" in
  --at) [ -n "${2:-}" ] || { echo "release-check: --at needs a tag or commit" >&2; exit 2; }; at=$2; shift 2 ;;
  --commit) only=1; shift ;;
esac
if [ -n "${1:-}" ]; then
  cd "$1"
else
  while [ ! -f docs/roadmap.md ] && [ ! -f docs/done.md ] && [ "$(pwd -P)" != / ]; do cd ..; done
fi
export LC_ALL=C
# A release tag is <tag_prefix>v<version>: "release.tag_prefix" in .claude/serial-build.json, empty
# (plain v* tags) when unset, as for a repository holding one project. Read with a pattern, since
# this file runs without the plugin; check-config.sh warns when that reading would miss it.
tagp=$(sed -n 's/.*"tag_prefix"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9._/-]*\)".*/\1/p' .claude/serial-build.json 2>/dev/null | head -n 1)
git rev-parse -q --verify HEAD >/dev/null 2>&1 || { echo "release-check: not a git repository with commits; a release is a tagged commit" >&2; exit 2; }
[ -f docs/roadmap.md ] || [ -f docs/done.md ] || { echo "release-check: no serial-build ledger (docs/roadmap.md or docs/done.md) here or above" >&2; exit 2; }
# Every path below is given to git as ./<path>, which it reads from this folder, so a project
# that is a subfolder of its repository is read like one that is the whole of it.
# plans_at COMMIT: the gates in flight at COMMIT, one per line; nothing when there is none.
plans_at() {
  git show "$1:./docs/plan.md" 2>/dev/null | awk '/^# / { print substr($0, 3); f = 1; exit } END { if (NR && !f) print "in docs/plan.md" }'
  git ls-tree --name-only "$1" docs/plan/ 2>/dev/null | sed -n 's|^docs/plan/\([a-z0-9][a-z0-9-]*\)\.md$|\1|p'
}
inflight() { [ -n "$(plans_at "$1")" ]; }
# entries_at COMMIT: the slugs of the files docs/done/ held at COMMIT, one per line.
entries_at() { git ls-tree --name-only "$1" docs/done/ 2>/dev/null | sed -n 's|^docs/done/\([a-z0-9][a-z0-9-]*\)\.md$|\1|p'; }
# done_at COMMIT: the done record at COMMIT as one text: docs/done.md, then each docs/done/<gate>.md,
# those docs/done/ORDER lists first and in its order, the rest by date.
done_at() {
  git show "$1:./docs/done.md" 2>/dev/null || :
  entries_at "$1" > "$tmpd/names"
  [ -s "$tmpd/names" ] || return 0
  { git show "$1:./docs/done/ORDER" 2>/dev/null || :; } | sed 's/\r$//' | grep -xF -f "$tmpd/names" | awk '!seen[$0]++' > "$tmpd/first" || :
  { cat "$tmpd/first"
    { grep -vxF -f "$tmpd/first" "$tmpd/names" || :; } | while IFS= read -r s; do
      printf '%s\t%s\n' "$(git show "$1:./docs/done/$s.md" | sed -n 's/^Date: //p' | sed -n 1p)" "$s"
    done | sort | cut -f 2
  } | while IFS= read -r s; do echo; git show "$1:./docs/done/$s.md"; done
}

# The commit to release: the one named, or the newest with no gate in flight.
if [ -n "$at" ]; then
  commit=$(git rev-parse -q --verify "$at^{commit}" 2>/dev/null) || { echo "release-check: no commit or tag named $at" >&2; exit 2; }
  if inflight "$commit"; then
    gate=$(plans_at "$commit" | tr '\n' ' ' | sed 's/ $//')
    echo "release-check: $at has the gate ${gate:-in docs/plan.md} in flight, so it may hold work nobody accepted; release the commit release-check proposes instead" >&2
    exit 1
  fi
else
  commit=
  for c in $(git rev-list --max-count=2000 HEAD); do
    inflight "$c" || { commit=$c; break; }
  done
  [ -n "$commit" ] || { echo "release-check: every one of the last 2000 commits has a gate in flight; nothing is fully accepted to release" >&2; exit 3; }
fi

# The done record as it stood at the previous release, and at the commit to release.
before= prev=
if [ "$since" != none ]; then
  git rev-parse -q --verify "refs/tags/$since" >/dev/null 2>&1 || { echo "release-check: no tag named $since" >&2; exit 2; }
  prev=$since
fi

tmpd=$(mktemp -d "${TMPDIR:-/tmp}/sb-release.XXXXXX")
trap 'rm -rf "$tmpd"' EXIT
[ -z "$prev" ] || before=$(done_at "$prev" | sed -n 's/^## //p') || before=
done_at "$commit" > "$tmpd/done"
# Each entry as ship-gate.sh checksummed it (blank lines before the marker dropped), with its
# marker's sum; the same reading as the plugin's canon check.
awk -v dir="$tmpd" '
  function close_entry() { if (slug != "") printf "%d\t%s\t%s\n", n, slug, (sum == "" ? "none" : sum); slug = ""; sum = ""; held = "" }
  /^## / { close_entry(); n++; slug = substr($0, 4); f = dir "/e" n; printf "%s\n", $0 > f; on = 1; next }
  on && /^<!-- ship-gate [0-9-]+ -->$/ { sum = $3; on = 0; close(f); next }
  on && !NF { held = held "\n"; next }
  on { printf "%s%s\n", held, $0 > f; held = ""; next }
  END { close_entry() }' "$tmpd/done" > "$tmpd/index"

problems=0 shipped=0 minor=
: > "$tmpd/notes"
while IFS="$(printf '\t')" read -r k slug sum; do
  if printf '%s\n' "$before" | grep -qxF -- "$slug"; then continue; fi
  e="$tmpd/e$k"
  if [ "$sum" = none ]; then
    echo "release-check: $slug has no ship-gate checksum in docs/done.md; only ship-gate.sh writes done entries" >&2; problems=$((problems + 1)); continue
  fi
  if [ "$(cksum < "$e" | awk '{print $1 "-" $2}')" != "$sum" ]; then
    echo "release-check: $slug's done entry changed after ship-gate.sh wrote it" >&2; problems=$((problems + 1)); continue
  fi
  words=$(sed -n 's/^Accepted: //p' "$e" | head -n 1)
  if [ -z "$words" ]; then
    echo "release-check: $slug has no Accepted line, so nobody accepted it" >&2; problems=$((problems + 1)); continue
  fi
  # The owner's demo of a stage: recorded and checked, but no gate shipped with it.
  if grep -q '^Stage demo: ' "$e"; then continue; fi
  shipped=$((shipped + 1))
  stage=$(sed -n 's/^Stage: //p' "$e" | head -n 1)
  [ "$stage" = regressions ] || minor=1
  summary=$(sed -n 's/^Summary: //p' "$e" | head -n 1)
  date=$(sed -n 's/^Date: //p' "$e" | head -n 1)
  by=$(sed -n 's/^Accepted by: //p' "$e" | head -n 1)
  printf '## %s%s\n\nShipped %s, accepted%s: %s\n\n' "$slug" "${summary:+: $summary}" "${date:-on an unrecorded date}" "${by:+ by $by}" "$words" >> "$tmpd/notes"
done < "$tmpd/index"
[ "$problems" -eq 0 ] || exit 1
if [ "$shipped" -eq 0 ]; then
  echo "release-check: no gate shipped since ${prev:-the start} up to ${commit%"${commit#???????}"}; nothing to release" >&2
  exit 3
fi

# The version: from the previous tag's numbers, a minor step for a new gate, a patch step for a
# regression fix only.
next=${tagp}v0.1.0
if [ -n "$prev" ]; then
  next=$(printf '%s\n' "$prev" | awk -v minor="$minor" -v tp="$tagp" '{
    v = $0; if (index(v, tp) == 1) v = substr(v, length(tp) + 1); sub(/^v/, "", v); n = split(v, p, ".")
    if (n < 3 || p[1] !~ /^[0-9]+$/ || p[2] !~ /^[0-9]+$/ || p[3] !~ /^[0-9]+/) { print tp "v0.1.0"; exit }
    if (minor) printf "%sv%d.%d.0\n", tp, p[1], p[2] + 1; else printf "%sv%d.%d.%d\n", tp, p[1], p[2], p[3] + 1 }')
fi

if [ -n "$only" ]; then echo "$commit"; exit 0; fi
[ -n "$at" ] || printf 'commit: %s\nversion: %s\n\n' "$commit" "$next"
cat "$tmpd/notes"
exit 0
