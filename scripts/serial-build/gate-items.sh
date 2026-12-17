#!/bin/sh
# gate-items.sh: prints the project's stages and gates as JSON Lines, one item per line, for a
# projector to mirror into an issue tracker (the greenfield scaffold's mirrors them into GitHub
# issues). It reads the ledger and writes nothing, so the ledger stays the only source of truth
# and nothing is ever read back from the tracker.
#
# It is self-contained (POSIX sh and awk, no other plugin file) because it is copied into each
# project: the plugin is not installed where the projector runs (GitHub Actions).
#
#   sh gate-items.sh [--production <ref>] [--releases] [project-dir]   print the items
#   sh gate-items.sh --install [project-dir]   copy this file to scripts/serial-build/gate-items.sh
#   sh gate-items.sh --version                 print the contract version
#   sh gate-items.sh --stream roadmap|done|open [project-dir]
#                                              print that part of the ledger as one text (below)
#
# The ledger has two layouts, and the items printed for the same gates, questions and stages are
# the same bytes under either. "single", the default: docs/roadmap.md, docs/done.md, docs/open.md
# and docs/plan.md. "files", switched on by "ledger": {"layout": "files"} in
# .claude/serial-build.json: one file per gate and per question, so two branches that each touch
# one gate never edit the same file:
#   docs/roadmap.md           the index: the stages, and one "- <slug>: <sentence>" line per
#                             pending gate under a stage's "Later:" list, in order
#   docs/roadmap/<gate>.md    a gate written out ("# <gate>", then its sections); it exists from
#                             the time the gate is planned until it ships
#   docs/plan/<gate>.md       the plan of a gate in flight (its top block), with its demo
#                             sections in <gate>.demo.md and its red record in <gate>.red.md
#   docs/done/<gate>.md       a shipped gate's entry, as ship-gate.sh wrote it
#   docs/open/<slug>.md       an open question ("# <slug>", then its text)
#   docs/done/ORDER, docs/open/ORDER   the order the migration found (one slug per line); an
#                             entry not listed sorts after them, done entries by date then slug,
#                             questions by slug
# --stream prints one part in the single-file form, whichever layout holds it: the roadmap with
# each written-out gate as a "### <gate>" section in the place of its index line, the done record
# and the open questions as "## <slug>" entries. Every reader of the plugin parses that form, and
# so does this file, which is why the items do not change with the layout. An index line whose
# gate has shipped is left out (it is pruned from the index later); a written-out gate that
# carries a "Stage: regressions" line (ship-gate.sh --regress) is shown under that stage.
#
# Contract version 1. Every line is one object, keys always in this order:
#   v            1
#   key          "stage:<slug>" or "gate:<slug>"; stable for the life of the item
#   kind         "stage" (the parent of its gates), "gate", or "question" (an entry of
#                docs/open.md: key "question:<slug>", state "open", parent null, the
#                slug and its first sentence as the title; when it is decided its entry is
#                deleted, so its item disappears, which a projector reads as resolved)
#   title        the stage's name; for a gate "<slug>: <summary>", the summary being the first
#                sentence of its Builds, its Later line's text, or its done entry's Summary
#                line (the bare slug when it has none); for a question, its first sentence
#   state        "planned" (a one-line gate under Later), "ready" (written out),
#                "active" (a gate with a plan: docs/plan.md, or docs/plan/<gate>.md), "shipped" (in docs/done.md and not back
#                in the roadmap); a stage takes the most advanced state among its open gates, or
#                "shipped" when it has none left (its gates shipped and left the roadmap)
#   parent       a stage key, or null: no stage, or a gate shipped before done entries named one
#                (null on a shipped gate means unknown, not "remove the parent")
#   depends_on   gate keys named on the gate's "Depends on:" lines that are gates of this project
#   fields       {"acceptance": the Acceptance paragraph (for a shipped gate, the words that accepted it)
#                or null, "stage": the stage slug or null, "accepted_by": who accepted a shipped
#                gate (its done entry's "Accepted by" line) or null, "accepted_on": its done
#                entry's Date or null}; on a stage whose demo the owner ran (below), their
#                words, who they are and the date of that demo, null on every other stage
#   links        [{"label", "path"}], paths relative to the project root: the plan while active,
#                the plan as shipped, and for a stage the design and architecture docs
#                Also, null where they do not apply: "step" (the active gate's: building, red,
#                or demo), "release" (a shipped gate's first v* tag), "where" ("staging" or
#                "production": a shipped gate or a release is in production when its commit is
#                an ancestor of the --production ref, else on staging; null with no ref), and
#                "gates" (a release's gate keys)
#   body         markdown: the gate's roadmap section, its Later line, its done entry, the
#                question's entry, or a release's list of gates; a stage's is its roadmap
#                text, then the entry of the owner's demo of it once there is one
# The owner's demo of a whole stage is recorded in docs/done.md as an entry of its own, carrying
# a "Stage demo: <name>" line (ship-gate.sh --stage-demo). It is not a gate: it makes no item,
# is in no release's gates, and is shown on its stage's item (the fields and body above; the
# newest when a stage was demoed twice). A ledger with no such entry prints what it always did.
# With --releases, a "release" item (key "release:<tag>", state "shipped") is made for each v* tag
# that added shipped gates, after the questions, in version order; its body is one line per gate,
# "- <slug>: <summary>" or "- <slug>". Without it, no release item is printed, so a projector that
# does not know the kind never meets one.
# Output order is stable (roadmap order, then gates found only in docs/done.md), so a projector
# that compares before writing makes no writes on a second run over an unchanged ledger.
# No docs/roadmap.md and no docs/done.md: prints nothing and exits 0. A ledger file that exists
# but cannot be read: a message on stderr and exit 1.
set -eu

VERSION=1
prodref= releases= stream=
while :; do
  case "${1:-}" in
    --stream) case "${2:-}" in roadmap|done|open) stream=$2; shift 2 ;; *) echo "usage: sh gate-items.sh --stream roadmap|done|open [project-dir]" >&2; exit 2 ;; esac ;;
    --production) [ -n "${2:-}" ] || { echo "usage: sh gate-items.sh [--production <ref>] [--releases] [project-dir]" >&2; exit 2; }; prodref=$2; shift 2 ;;
    --releases) releases=1; shift ;;
    *) break ;;
  esac
done
case "${1:-}" in
  --version) echo "$VERSION"; exit 0 ;;
  --install)
    dir=${2:-.} to=${2:-.}/scripts/serial-build/gate-items.sh
    mkdir -p "$dir/scripts/serial-build"
    cmp -s "$0" "$to" || cp "$0" "$to"
    echo "gate-items: $to is contract $VERSION; commit it so the projector can run it."
    exit 0 ;;
  -*) echo "usage: sh gate-items.sh [--production <ref>] [--releases] [project-dir] | --stream roadmap|done|open [project-dir] | --install [project-dir] | --version" >&2; exit 2 ;;
esac
if [ -n "${1:-}" ]; then
  cd "$1"
else
  # Run from inside the project (from docs/, say), the project is the nearest folder above that
  # has a ledger; printing nothing there would read as "no ledger" and the projector would idle.
  while [ ! -f docs/roadmap.md ] && [ ! -f docs/done.md ] && [ "$(pwd -P)" != / ]; do cd ..; done
fi
export LC_ALL=C
# A release tag is <tag_prefix>v<version>: "release.tag_prefix" in .claude/serial-build.json, empty
# (plain v* tags) when unset, as for a repository holding one project. Read with a pattern, since
# this file runs without the plugin; check-config.sh warns when that reading would miss it.
tagp=$(sed -n 's/.*"tag_prefix"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9._/-]*\)".*/\1/p' .claude/serial-build.json 2>/dev/null | head -n 1)

# The layout, read with a pattern for the same reason; check-config.sh warns when that reading
# differs from the config's "ledger.layout".
layout=$(sed -n 's/.*"layout"[[:space:]]*:[[:space:]]*"\([a-z]*\)".*/\1/p' .claude/serial-build.json 2>/dev/null | head -n 1)
[ "$layout" = files ] || layout=single

for f in docs/roadmap.md docs/done.md docs/plan.md docs/open.md; do
  if [ -e "$f" ] && ! [ -r "$f" ]; then echo "gate-items: $f exists but cannot be read" >&2; exit 1; fi
done

# listed DIR: the slugs of DIR's files (<slug>.md), one per line: those its ORDER file names, in
# that order, then the rest as sort_rest orders them (stdin: "<slug>" lines; stdout the same).
listed() {
  ls "$1" 2>/dev/null | sed -n 's/^\([a-z0-9][a-z0-9-]*\)\.md$/\1/p' | LC_ALL=C sort > "$tmp/have"
  [ -f "$1/ORDER" ] && sed 's/\r$//' "$1/ORDER" | grep -xF -f "$tmp/have" | awk '!seen[$0]++' > "$tmp/first" || : > "$tmp/first"
  cat "$tmp/first"
  grep -vxF -f "$tmp/first" "$tmp/have" | sort_rest "$1"
}
# stream_roadmap: the roadmap in the single-file form (see the top of this file).
stream_roadmap() {
  [ -f docs/roadmap.md ] || return 0
  if [ "$layout" != files ]; then cat docs/roadmap.md; return 0; fi
  written=$(ls docs/roadmap 2>/dev/null | sed -n 's/^\([a-z0-9][a-z0-9-]*\)\.md$/\1/p' | LC_ALL=C sort | tr '\n' ' ')
  shipped=$(ls docs/done 2>/dev/null | sed -n 's/^\([a-z0-9][a-z0-9-]*\)\.md$/\1/p' | tr '\n' ' ')
  awk -v written="$written" -v shipped="$shipped" '
    function is_later(line,   t) { t = tolower(line); gsub(/^[ \t*]+/, "", t); return t ~ /^later[ \t]*(\([^)]*\))?[ \t]*:/ }
    # A Later line is held until a one-line gate follows it, so a list whose gates are all
    # written out leaves none behind.
    function flush() { if (pend != "") { print pend; pend = "" } }
    # gate SLUG: the gate as a section; a Later line is owed after it, so the index lines that
    # follow still read as one-line gates.
    function gate(slug,   f, l, n) {
      f = "docs/roadmap/" slug ".md"; n = 0
      print "### " slug
      while ((getline l < f) > 0) {
        n++
        if (n == 1 && l ~ /^# /) continue
        if (l ~ /^Stage: regressions[ \t\r]*$/) { drop = 1; continue }
        if (drop && l ~ /^[ \t\r]*$/) { drop = 0; continue }
        drop = 0; print l
      }
      close(f); print ""; if (pend == "") pend = "Later:"
    }
    # orphans: the written-out gates the index has no line for, which belong to no stage; they
    # come first, so none is lost from sight (check-canon.sh reports each).
    function orphans(   i) {
      if (oput) return
      oput = 1
      for (i = 1; i <= nw; i++) if (!(w[i] in inindex) && !(w[i] in reg)) gate(w[i])
    }
    # regressions HEADING: the gates moved back from done (ship-gate.sh --regress), at the top of
    # the regressions stage; under a heading of their own when the index has no such stage.
    function regressions(heading,   i, any) {
      if (rput) return
      rput = 1
      for (i = 1; i <= nw; i++) if (w[i] in reg) {
        if (heading && !any) { print "## Stage: regressions"; print ""; print "Goal: every shipped gate\047s proof passes again."; print "" }
        any = 1; gate(w[i])
      }
    }
    BEGIN {
      nw = split(written, w, " "); for (i = 1; i <= nw; i++) iswritten[w[i]] = 1
      n = split(shipped, x, " "); for (i = 1; i <= n; i++) isshipped[x[i]] = 1
      for (i = 1; i <= nw; i++) {
        f = "docs/roadmap/" w[i] ".md"
        while ((getline l < f) > 0) if (l ~ /^Stage: regressions[ \t\r]*$/) reg[w[i]] = 1
        close(f)
      }
    }
    # The first pass finds the gates the index lists and whether it has a regressions stage.
    NR == FNR {
      t = $0; sub(/\r$/, "", t)
      if (t ~ /^(```|~~~)/) { fence1 = !fence1; next }
      if (fence1) next
      if (t ~ /^## /) { later1 = 0; skip1 = (t ~ /^## Tooling fixes/); if (t == "## Stage: regressions") hasreg = 1; next }
      if (skip1) next
      if (t ~ /^#/) { later1 = 0; next }
      if (is_later(t)) { later1 = 1; next }
      if (later1 && t ~ /^- [a-z0-9][a-z0-9-]*: /) { u = substr(t, 3); sub(/:.*/, "", u); inindex[u] = 1 }
      next
    }
    { t = $0; sub(/\r$/, "", t) }
    t ~ /^(```|~~~)/ { fence = !fence; flush(); print; next }
    fence { print; next }
    t ~ /^## / {
      orphans()
      if (inreg) regressions(0)
      if (!hasreg) regressions(1)
      later = 0; gone = 0; pend = ""; skip = (t ~ /^## Tooling fixes/); inreg = (t == "## Stage: regressions")
      print; next
    }
    skip { print; next }
    t ~ /^#/ { later = 0; gone = 0; pend = ""; print; next }
    is_later(t) {
      if (inreg) regressions(0)
      later = 1; gone = 0; pend = $0; next
    }
    later && t ~ /^- [a-z0-9][a-z0-9-]*: / {
      u = substr(t, 3); sub(/:.*/, "", u); gone = 1
      # A gate moved back from done stands with the regressions; one written out, as its section;
      # one shipped is gone from the roadmap (its line waits for ledger-migrate.sh --prune).
      if (u in reg) next
      if (u in iswritten) { gate(u); next }
      if (u in isshipped) next
      gone = 0; flush(); print; next
    }
    # The line a one-line gate was filed as goes with its gate: a written-out gate carries its
    # own in its file.
    later && gone && t ~ /^[ \t]+Filed as: / { next }
    t ~ /[^ \t]/ { gone = 0; flush() }
    { print }
    END { orphans(); regressions(!hasreg) }' docs/roadmap.md docs/roadmap.md
}
# stream_done: the done record in the single-file form: what docs/done.md still holds, then
# each docs/done/<slug>.md.
stream_done() {
  [ -f docs/done.md ] && cat docs/done.md
  [ "$layout" = files ] && [ -d docs/done ] || return 0
  sort_rest() {
    while IFS= read -r s; do printf '%s\t%s\n' "$(sed -n 's/^Date: //p' "$1/$s.md" | head -n 1)" "$s"; done | LC_ALL=C sort | cut -f 2
  }
  listed docs/done | while IFS= read -r s; do echo; cat "docs/done/$s.md"; done
}
# stream_open: the open questions in the single-file form: what docs/open.md still holds, then
# each docs/open/<slug>.md under a "## <slug>" heading.
stream_open() {
  [ -f docs/open.md ] && cat docs/open.md
  [ "$layout" = files ] && [ -d docs/open ] || return 0
  sort_rest() { cat; }
  listed docs/open | while IFS= read -r s; do
    printf '\n## %s\n' "$s"
    awk 'NR == 1 && /^# / { next } { print }' "docs/open/$s.md"
  done
}
tmp=$(mktemp -d "${TMPDIR:-/tmp}/sb-items.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
if [ -n "$stream" ]; then "stream_$stream"; exit 0; fi

[ -f docs/roadmap.md ] || [ -f docs/done.md ] || [ -d docs/done ] || exit 0
roadmap="$tmp/roadmap.md" done="$tmp/done.md" open="$tmp/open.md"
stream_roadmap > "$roadmap"; stream_done > "$done"; stream_open > "$open"
# The gates in flight, each with its step, read from its plan: its demo brief marked fresh, its
# red lane run (or every task ticked, so the red lane is next), or still being built. One plan
# in the single layout; one per gate in the files layout, where a plan is kept in three files.
step_of() {
  if grep -q -e '^Refreshed' -e '^Agent demo ran at ' "$1"; then echo demo
  # An open task is any list item opening with an empty checkbox (lib.sh's SB_TASK_RE, kept here
  # because this file runs without the plugin); one marked (owner) waits on a person, not the build.
  elif grep -qx '## Red' "$1" || ! awk '/^## / { exit } match($0, /^[ \t]*([-*+]|[0-9]+[.)])[ \t]+\[[ \t]*\]/) { t = substr($0, RLENGTH + 1); if (t !~ /serial-build:red/ && t !~ /^[ \t]*\(owner\)/) f = 1 } END { exit !f }' "$1"; then echo red
  else echo building; fi
}
active=
if [ "$layout" = files ]; then
  for f in docs/plan/*.md; do
    [ -f "$f" ] || continue
    case "$f" in *.demo.md|*.red.md) continue ;; esac
    a=$(awk '/^# / { print substr($0, 3); exit }' "$f")
    [ -n "$a" ] || continue
    cat "$f" > "$tmp/plan"
    for x in "${f%.md}.demo.md" "${f%.md}.red.md"; do [ -f "$x" ] && { echo; cat "$x"; } >> "$tmp/plan"; done
    active="$active$a	$(step_of "$tmp/plan")	$f
"
  done
elif [ -f docs/plan.md ]; then
  a=$(awk '/^# / { print substr($0, 3); exit }' docs/plan.md)
  [ -z "$a" ] || active="$a	$(step_of docs/plan.md)	docs/plan.md
"
fi
printf '%s' "$active" > "$tmp/active"
# Where each shipped gate is, and each release, from git: the commit that first added a gate's
# done entry, the first v* tag holding it, and whether production's ref holds it.
# gates_of: the gates of the done record on stdin, one slug per line: its "## <slug>" headings,
# less the entries that record the owner's demo of a stage, which are not gates.
gates_of() { awk '/^## / { if (on && !sd) print h; h = substr($0, 4); on = 1; sd = 0; next } /^Stage demo: / { sd = 1 } END { if (on && !sd) print h }'; }
: > "$tmp/ship"; : > "$tmp/rel"
if git rev-parse -q --verify HEAD >/dev/null 2>&1; then
  if [ -n "$prodref" ] && ! git rev-parse -q --verify "$prodref^{commit}" >/dev/null 2>&1; then
    echo "gate-items: no ref named $prodref" >&2; exit 1
  fi
  where_of() { [ -n "$prodref" ] || return 0; if git merge-base --is-ancestor "$1" "$prodref" 2>/dev/null; then echo production; else echo staging; fi; }
  # A gate shipped when its entry first entered docs/done.md; one that never was there (shipped
  # under the files layout) when its docs/done/<slug>.md was added.
  gates_of < "$done" > "$tmp/gates"
  while IFS= read -r slug; do
    c=$(git log --format=%H --reverse -G"^## $slug\$" -- docs/done.md 2>/dev/null | head -n 1)
    [ -n "$c" ] || c=$(git log --format=%H --reverse --diff-filter=A -- "docs/done/$slug.md" 2>/dev/null | head -n 1)
    [ -n "$c" ] || continue
    r=$(git tag --contains "$c" --list "${tagp}v*" --sort=v:refname 2>/dev/null | head -n 1)
    printf '%s\t%s\t%s\n' "$slug" "$r" "$(where_of "$c")"
  done < "$tmp/gates" > "$tmp/ship"
  # gates_at REF: the gates REF's done record held: those of its docs/done.md, then each
  # docs/done/<slug>.md it had, in the order the done record has them now (a slug it no longer
  # has, last). An entry that records a stage's demo is no gate.
  gates_at() {
    git show "$1:./docs/done.md" 2>/dev/null | gates_of || :
    git ls-tree --name-only "$1" docs/done/ 2>/dev/null | sed -n 's|^docs/done/\([a-z0-9][a-z0-9-]*\)\.md$|\1|p' > "$tmp/names"
    [ -s "$tmp/names" ] || return 0
    { grep -xF -f "$tmp/names" "$tmp/gates"; grep -vxF -f "$tmp/gates" "$tmp/names"; } | while IFS= read -r slug; do
      git show "$1:./docs/done/$slug.md" 2>/dev/null | grep -q '^Stage demo: ' || printf '%s\n' "$slug"
    done
  }
  prev=
  [ -n "$releases" ] && for t in $(git tag --list "${tagp}v*" --sort=v:refname); do
    gates_at "$t" > "$tmp/now" || :
    if [ -n "$prev" ]; then cp "$tmp/now.prev" "$tmp/was"; else : > "$tmp/was"; fi
    cp "$tmp/now" "$tmp/now.prev"
    gates=$(grep -vxF -f "$tmp/was" "$tmp/now" 2>/dev/null | tr '\n' ' ' | sed 's/ $//') || gates=
    [ -s "$tmp/was" ] || gates=$(tr '\n' ' ' < "$tmp/now" | sed 's/ $//')
    [ -n "$gates" ] && printf '%s\t%s\t%s\n' "$t" "$(where_of "$t^{commit}")" "$gates" >> "$tmp/rel"
    prev=$t
  done
fi
design= arch=
[ -f docs/design.md ] && design=docs/design.md
[ -f docs/tech/architecture.md ] && arch=docs/tech/architecture.md

awk -v activef="$tmp/active" -v shipf="$tmp/ship" -v relf="$tmp/rel" -v design="$design" -v arch="$arch" -v donef="$done" -v openf="$open" '
function esc(s,   out) {
  gsub(/\\/, "\\\\", s); gsub(/"/, "\\\"", s)
  gsub(/\n/, "\\n", s); gsub(/\t/, "\\t", s); gsub(/\r/, "\\r", s)
  out = ""
  while (match(s, /[\001-\037]/)) { out = out substr(s, 1, RSTART - 1) sprintf("\\u%04x", ord[substr(s, RSTART, 1)]); s = substr(s, RSTART + 1) }
  return out s
}
function q(s) { return "\"" esc(s) "\"" }
function qn(s) { return s == "" ? "null" : q(s) }
function trim(s) { sub(/^[ \t\n]+/, "", s); sub(/[ \t\n]+$/, "", s); return s }
# Bytes above 0x7f are kept, so a stage named in another script keeps its own key.
function slugify(s) { s = tolower(s); gsub(/[^a-z0-9\200-\377]+/, "-", s); gsub(/^-+|-+$/, "", s); return s }
# The name of a gate section a line opens ("Depends on:", "**Acceptance:**"), or "" for any other
# line: only the sections intake writes count, so a wrapped line such as
# He can then say: "..." stays part of the paragraph it continues. Sets rest to the text after it.
function label(line,   t, n) {
  t = line; gsub(/^[ \t*]+/, "", t)
  if (!match(tolower(t), /^(builds|demo|depends on|decided|decide by proof|open|qa|input surface|tried to break|acceptance)[*]*:[*]*/)) return ""
  rest = trim(substr(t, RLENGTH + 1)); n = tolower(substr(t, 1, RLENGTH)); gsub(/[*:]/, "", n); return n
}
function is_later(line,   t) { t = tolower(line); gsub(/^[ \t*]+/, "", t); return t ~ /^later[ \t]*(\([^)]*\))?[ \t]*:/ }
function add(b, line) { return b == "" ? line : b "\n" line }
function addstage(name,   s) {
  s = slugify(name); if (s == "") return ""
  if (!(s in sname)) { sname[s] = name; sorder[++ns] = s }
  return s
}
function newgate(slug, stage, state) {
  if (!(slug in gstate)) gorder[++ng] = slug
  gstate[slug] = state; gstage[slug] = stage; gbody[slug] = ""; gdep[slug] = ""; gacc[slug] = ""; gsum[slug] = ""
  known[slug] = 1
}
function exists(f,   l, r) { r = (getline l < f); close(f); return r >= 0 }
BEGIN {
  for (i = 1; i < 32; i++) ord[sprintf("%c", i)] = i
  while ((getline l < shipf) > 0) { split(l, sa, "\t"); srel[sa[1]] = sa[2]; swhere[sa[1]] = sa[3] }
  while ((getline l < activef) > 0) { split(l, sa, "\t"); astep[sa[1]] = sa[2]; aplan[sa[1]] = sa[3] }
  while ((getline l < relf) > 0) { split(l, sa, "\t"); nr++; rtag[nr] = sa[1]; rwhere[nr] = sa[2]; rgates[nr] = sa[3] }
}

# A file saved with Windows line endings reads the same as one without.
{ sub(/\r$/, "") }

# docs/open.md: one question per "## <slug>" heading, read after the roadmap.
FILENAME == openf {
  if ($0 ~ /^(```|~~~)/) ofence = !ofence
  if (!ofence && $0 ~ /^## [^ ]/) { o = substr($0, 4); if (!(o in obody)) oorder[++no] = o; obody[o] = ""; next }
  if (o != "") obody[o] = add(obody[o], $0)
  next
}

# docs/done.md: one entry per "## <slug>" heading; a later entry for the same slug wins.
FILENAME == donef {
  if ($0 ~ /^## [^ ]/) {
    d = substr($0, 4); if (!(d in dbody)) dorder[++nd] = d
    dbody[d] = ""; dacc[d] = ""; dplan[d] = ""; dstage[d] = ""; dsum[d] = ""; dby[d] = ""; ddate[d] = ""; known[d] = 1; cur = d
    delete dsd[d]; next
  }
  if (cur == "") next
  if ($0 ~ /^<!-- ship-gate [^ ]+ -->$/) next
  dbody[cur] = add(dbody[cur], $0)
  if ($0 ~ /^Accepted: /) { a = substr($0, 11); gsub(/^"|"$/, "", a); dacc[cur] = a }
  if ($0 ~ /^Stage: /) dstage[cur] = substr($0, 8)
  if ($0 ~ /^Stage demo: /) dsd[cur] = 1
  if ($0 ~ /^Summary: /) dsum[cur] = substr($0, 10)
  if ($0 ~ /^Accepted by: /) dby[cur] = substr($0, 14)
  if ($0 ~ /^Date: / && ddate[cur] == "") ddate[cur] = substr($0, 7)
  if ($0 ~ /^Plan: / && match($0, /`plan-[^`]+`/)) dplan[cur] = substr($0, RSTART + 1, RLENGTH - 2)
  next
}

# docs/roadmap.md: stages are "## Stage: <name>", gates are "### <slug>" sections, one-line gates
# are "- <slug>: ..." under a Later line. The tooling-fixes section is not gates.
/^(```|~~~)/ { fence = !fence; if (g != "") gbody[g] = add(gbody[g], $0); next }
fence { if (g != "") gbody[g] = add(gbody[g], $0); next }
/^## / {
  g = ""; later = 0; cap = ""; skip = ($0 ~ /^## Tooling fixes/)
  st = ""; sbodyon = 0
  if (!skip && $0 ~ /^## Stage: /) { st = addstage(substr($0, 11)); sbodyon = 1 }
  next
}
skip { next }
/^### / {
  g = substr($0, 5); later = 0; cap = ""; sbodyon = 0
  newgate(g, st, (g in astep) ? "active" : "ready"); next
}
/^#/ { g = ""; later = 0; cap = ""; sbodyon = 0; next }
{ if (is_later($0)) { g = ""; later = 1; lastl = ""; cap = ""; sbodyon = 0; next } }
later {
  if ($0 ~ /^- [a-z0-9][a-z0-9-]*: /) {
    s = substr($0, 3); sub(/:.*/, "", s)
    newgate(s, st, (s in astep) ? "active" : "planned")
    b = substr($0, 3); sub(/^[^:]*: /, "", b); gbody[s] = b; gsum[s] = b; lastl = s
  } else if (lastl != "" && $0 ~ /^[ \t]+Filed as: /) {
    # A Later gate is one line, so the issue or work item it was filed as sits on an indented
    # line under it; the body of the item carries it at column 0, after a blank line so Markdown
    # keeps it a paragraph of its own, where the mirrors look for it.
    t = $0; sub(/^[ \t]+/, "", t); gbody[lastl] = gbody[lastl] "\n\n" t
  }
  next
}
sbodyon && st != "" { sbody[st] = add(sbody[st], $0); next }
g != "" {
  gbody[g] = add(gbody[g], $0)
  # A blank line ends the Acceptance paragraph once it has text; Depends on may be a list
  # under a blank line, so only the next section ends it.
  if ($0 ~ /^[ \t]*$/) { if ((cap == "acc" && gacc[g] != "") || cap == "bld") cap = ""; next }
  if ((l = label($0)) != "") {
    cap = l == "depends on" ? "dep" : l == "acceptance" ? "acc" : l == "builds" ? "bld" : ""
    if (cap == "dep") gdep[g] = rest
    if (cap == "acc") gacc[g] = rest
    if (cap == "bld") gsum[g] = rest
    next
  }
  if (cap == "bld") gsum[g] = trim(gsum[g] " " trim($0))
  if (cap == "dep") gdep[g] = gdep[g] " " $0
  if (cap == "acc") gacc[g] = trim(gacc[g] " " trim($0))
  next
}

function deps(slug,   d, n, t, i, out, seen) {
  # What is in brackets is the reason, not another gate: "import (unlike export)".
  d = gdep[slug]; gsub(/\([^)]*\)/, " ", d)
  n = split(d, t, /[^a-z0-9-]+/); out = ""
  for (i = 1; i <= n; i++)
    if (t[i] != "" && t[i] != slug && (t[i] in known) && !(t[i] in seen)) {
      seen[t[i]] = 1; out = out (out == "" ? "" : ",") q("gate:" t[i])
    }
  return "[" out "]"
}
# emit prints one item; e_step, e_rel, e_where and e_gates (a JSON array) are set by the caller
# for the items they apply to, and cleared here after each item.
function emit(key, kind, title, state, parent, dep, acc, stage, links, body, by, on,   pq) {
  pq = (parent == "") ? "null" : q("stage:" parent)
  printf("{\"v\":1,\"key\":%s,\"kind\":%s,\"title\":%s,\"state\":%s,\"parent\":%s,\"depends_on\":%s,\"fields\":{\"acceptance\":%s,\"stage\":%s,\"accepted_by\":%s,\"accepted_on\":%s,\"step\":%s,\"release\":%s,\"where\":%s,\"gates\":%s},\"links\":[%s],\"body\":%s}\n", \
    q(key), q(kind), q(title), q(state), pq, dep, qn(acc), qn(stage), qn(by), qn(on), qn(e_step), qn(e_rel), qn(e_where), (e_gates == "" ? "null" : e_gates), links, q(trim(body)))
  e_step = ""; e_rel = ""; e_where = ""; e_gates = ""
}
# headline(TEXT): its first sentence, on one line, cut at a word near 100 characters.
function headline(t) {
  t = trim(t); gsub(/[ \t\n]+/, " ", t)
  if (match(t, /[.?!]( |$)/)) t = substr(t, 1, RSTART)
  if (length(t) > 100) { t = substr(t, 1, 100); sub(/ [^ ]*$/, "", t); t = t "..." }
  return t
}
function titled(slug, text,   h) { h = headline(text); return h == "" ? slug : slug ": " h }
function link(lbl, path) { return "{\"label\":" q(lbl) ",\"path\":" q(path) "}" }
function rank(s) { return s == "active" ? 3 : s == "ready" ? 2 : s == "planned" ? 1 : 0 }
END {
  # A gate shipped and not back in the roadmap is shipped; its stage comes from its done entry.
  for (i = 1; i <= nd; i++) {
    d = dorder[i]
    # A demo of a whole stage belongs to that stage and is never a gate: the newest one is kept.
    if (d in dsd) {
      if (!(d in gstate)) delete known[d]
      if (dstage[d] != "" && (s = addstage(dstage[d])) != "") sdemo[s] = d
      continue
    }
    if (d in gstate) continue
    newgate(d, dstage[d] == "" ? "" : addstage(dstage[d]), "shipped")
  }
  for (i = 1; i <= ng; i++) {
    s = gorder[i]; if (gstage[s] == "") continue
    if (rank(gstate[s]) > rank(sstate[gstage[s]])) sstate[gstage[s]] = gstate[s]
  }
  sl = ""
  if (design != "") sl = link("Design", design)
  if (arch != "") sl = sl (sl == "" ? "" : ",") link("Architecture", arch)
  for (i = 1; i <= ns; i++) {
    s = sorder[i]
    if (s in sdemo) {
      d = sdemo[s]
      emit("stage:" s, "stage", sname[s], rank(sstate[s]) ? sstate[s] : "shipped", "", "[]", dacc[d], s, sl, trim(sbody[s]) (trim(sbody[s]) == "" ? "" : "\n\n") trim(dbody[d]), dby[d], ddate[d])
    } else emit("stage:" s, "stage", sname[s], rank(sstate[s]) ? sstate[s] : "shipped", "", "[]", "", s, sl, sbody[s])
  }
  for (i = 1; i <= ng; i++) {
    s = gorder[i]; state = gstate[s]; links = ""
    if (state == "active") { links = link("Plan", aplan[s]); e_step = astep[s] }
    if (state == "shipped") {
      e_rel = srel[s]; e_where = swhere[s]
      p = "docs/decisions/sources/" dplan[s] ".md"
      if (dplan[s] != "" && exists(p)) links = link("Plan as shipped", p)
      emit("gate:" s, "gate", titled(s, dsum[s]), state, gstage[s], "[]", dacc[s], gstage[s], links, dbody[s], dby[s], ddate[s])
    } else {
      emit("gate:" s, "gate", titled(s, gsum[s]), state, gstage[s], deps(s), gacc[s], gstage[s], links, gbody[s])
    }
  }
  # Open questions last, in file order. The title is the slug and the first sentence, cut at a
  # word near 100 characters, so a reader of the issue list sees what is undecided.
  for (i = 1; i <= no; i++) {
    o = oorder[i]; b = trim(obody[o])
    emit("question:" o, "question", titled(o, b), "open", "", "[]", "", "", link("Open questions", "docs/open.md"), b)
  }
  # Releases last, in version order: each v* tag that added shipped gates, with where it is.
  for (i = 1; i <= nr; i++) {
    n = split(rgates[i], gs, " "); arr = ""; b = ""
    for (j = 1; j <= n; j++) {
      arr = arr (arr == "" ? "" : ",") q("gate:" gs[j])
      b = b "- " titled(gs[j], dsum[gs[j]]) "\n"
    }
    e_where = rwhere[i]; e_gates = "[" arr "]"
    emit("release:" rtag[i], "release", rtag[i], "shipped", "", "[]", "", "", "", b)
  }
}
' "$done" "$roadmap" "$open"
