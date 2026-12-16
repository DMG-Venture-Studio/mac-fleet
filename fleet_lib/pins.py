"""Tool version pins a repo declares, and what each worker's shells actually run.

Pins come from the repo at HEAD on the driver:
  pyproject.toml   [tool.uv] required-version        uv (PEP 440 specifier)
  .tool-versions   asdf / mise lines, e.g. `nodejs 26.5.0`
  .nvmrc, .node-version                               node
  package.json     engines.node                       node (npm semver range)

Workers are asked over plain non-interactive SSH, in two shells: the one `ssh host cmd` gets
(reads ~/.zshenv only) and the one lanes get (zsh -l on top of that, which also reads ~/.zprofile).
Neither reads ~/.zshrc, which is where a PATH fix made by hand usually ends up.
"""

from __future__ import annotations

import json
import re
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .worker_setup import git_show

VERSION_RE = re.compile(r"(\d+(?:\.\d+)*)")
ASDF_BINARY = {"nodejs": "node", "node": "node", "python": "python3", "golang": "go", "rust": "rustc", "uv": "uv",
               "ruby": "ruby", "bun": "bun", "deno": "deno", "pnpm": "pnpm", "yarn": "yarn", "terraform": "terraform"}
CONTEXTS = {"ssh": "over SSH", "lane": "in lanes"}


@dataclass
class Pin:
    tool: str  # binary name looked up on PATH
    spec: str  # as written in the file
    kind: str  # prefix | pep440 | semver
    source: str  # where it came from, for the report


@dataclass
class Seen:
    path: str = ""
    version: str = ""
    alts: list[tuple[str, str]] = field(default_factory=list)  # other copies on PATH: (path, version)


def _read(repo: Path, rel: str) -> str | None:
    text = git_show(repo, rel)
    if text is None and not (repo / ".git").exists() and (repo / rel).is_file():
        text = (repo / rel).read_text()
    return text


def read_pins(repo: Path) -> list[Pin]:
    pins: list[Pin] = []
    text = _read(repo, "pyproject.toml")
    if text:
        try:
            req = tomllib.loads(text).get("tool", {}).get("uv", {}).get("required-version")
        except tomllib.TOMLDecodeError:
            req = None
        if req:
            pins.append(Pin("uv", str(req).strip(), "pep440", "pyproject.toml [tool.uv] required-version"))
    text = _read(repo, ".tool-versions")
    for line in (text or "").splitlines():
        parts = line.split("#", 1)[0].split()
        if len(parts) >= 2 and VERSION_RE.match(parts[1].lstrip("v")):
            tool = ASDF_BINARY.get(parts[0], parts[0])
            if config.TOOL_RE.match(tool):
                pins.append(Pin(tool, parts[1], "prefix", f".tool-versions ({parts[0]})"))
    for rel in (".nvmrc", ".node-version"):
        text = (_read(repo, rel) or "").strip().split("\n")[0].strip()
        if text and VERSION_RE.match(text.lstrip("v")):
            pins.append(Pin("node", text, "prefix", rel))
    text = _read(repo, "package.json")
    if text:
        try:
            eng = (json.loads(text).get("engines") or {}).get("node")
        except (ValueError, AttributeError):
            eng = None
        if isinstance(eng, str) and eng.strip():
            pins.append(Pin("node", eng.strip(), "semver", "package.json engines.node"))
    return pins


# ---------- versions ----------

def parse_version(text: str) -> tuple[int, ...] | None:
    m = VERSION_RE.search(text or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def _pad(v: tuple[int, ...], n: int = 3) -> tuple[int, ...]:
    return v + (0,) * (n - len(v)) if len(v) < n else v


def _cmp(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    n = max(len(a), len(b), 3)
    a, b = _pad(a, n), _pad(b, n)
    return (a > b) - (a < b)


def _prefix(v: tuple[int, ...], want: tuple[int, ...]) -> bool:
    return _pad(v, len(want))[: len(want)] == want


def _op(v: tuple[int, ...], op: str, want: tuple[int, ...]) -> bool:
    c = _cmp(v, want)
    return {"==": c == 0, "=": c == 0, "!=": c != 0, ">=": c >= 0, "<=": c <= 0, ">": c > 0, "<": c < 0}[op]


def _pep440(v: tuple[int, ...], spec: str) -> bool | None:
    for clause in [c.strip() for c in spec.split(",") if c.strip()]:
        m = re.match(r"^(~=|===|==|!=|<=|>=|<|>)?\s*v?([\d.]+)(\.\*)?$", clause)
        if not m:
            return None
        op, num, star = m.group(1) or "==", m.group(2).rstrip("."), m.group(3)
        want = tuple(int(x) for x in num.split("."))
        if op == "===":
            op = "=="
        if star:
            ok = _prefix(v, want)
            if not (ok if op == "==" else not ok):
                return False
        elif op == "~=":
            if len(want) < 2 or _cmp(v, want) < 0 or not _prefix(v, want[:-1]):
                return False
        elif not _op(v, op, want):  # zero-padded, so ==0.12 means 0.12.0
            return False
    return True


def _semver_one(v: tuple[int, ...], tok: str) -> bool | None:
    m = re.match(r"^(\^|~|>=|<=|>|<|=)?v?(\d+|[xX*])(?:\.(\d+|[xX*]))?(?:\.(\d+|[xX*]))?$", tok)
    if not m:
        return None
    op = m.group(1) or ""
    nums = []
    for g in m.group(2, 3, 4):
        if g is None or g in "xX*":
            break
        nums.append(int(g))
    want = tuple(nums)
    if not want:
        return True  # *, x
    if op in ("", "="):
        return _prefix(v, want)
    if op == "^":
        lo = _pad(want)
        first = next((i for i, x in enumerate(lo) if x), len(want) - 1)
        first = min(first, len(want) - 1)
        return _cmp(v, lo) >= 0 and _prefix(v, lo[: first + 1])
    if op == "~":
        return _cmp(v, _pad(want)) >= 0 and _prefix(v, want[: 2 if len(want) > 1 else 1])
    if op in (">", "<=") and len(want) < 3:  # >1.2 means >=1.3; <=1.2 means <1.3
        bumped = want[:-1] + (want[-1] + 1,)
        return _op(v, ">=" if op == ">" else "<", bumped)
    return _op(v, op, want)


def _semver(v: tuple[int, ...], spec: str) -> bool | None:
    any_known = False
    for alt in spec.split("||"):
        alt = re.sub(r"(>=|<=|>|<|=|\^|~)\s+", r"\1", alt.strip())
        hy = re.match(r"^(\S+)\s+-\s+(\S+)$", alt)
        toks = [f">={hy.group(1)}", f"<={hy.group(2)}"] if hy else (alt.split() or ["*"])
        results = [_semver_one(v, t) for t in toks]
        if None in results:
            continue
        any_known = True
        if all(results):
            return True
    return False if any_known else None


def satisfies(version: str, pin: Pin) -> bool | None:
    """True/False, or None when the spec or the version can't be read."""
    v = parse_version(version)
    if v is None:
        return None
    if pin.kind == "prefix":
        want = parse_version(pin.spec.lstrip("v"))
        return _prefix(v, want) if want else None
    if pin.kind == "pep440":
        return _pep440(v, pin.spec)
    return _semver(v, pin.spec)


def describe(pin: Pin) -> str:
    return pin.spec if pin.kind != "prefix" else pin.spec.lstrip("v")


# ---------- asking a worker ----------

def _probe_body(tools: list[str]) -> str:
    ts = " ".join(t for t in tools if config.TOOL_RE.match(t))
    return (
        f'for t in {ts}; do p=$(command -v "$t" 2>/dev/null); case "$p" in /*) ;; *) p=;; esac; echo "$C.$t.path=$p"; '
        f'[ -n "$p" ] && echo "$C.$t.version=$("$p" --version 2>&1 </dev/null | head -n 1)"; '
        f'for a in $(which -a "$t" 2>/dev/null | awk \'!s[$0]++\'); do case "$a" in /*) ;; *) continue;; esac; '
        f'[ "$a" = "$p" ] || echo "$C.$t.alt=$a $("$a" --version 2>&1 </dev/null | head -n 1)"; done; done'
    )


def probe_script(tools: list[str]) -> str:
    """Piped to `sh -s` over SSH: the plain SSH shell first, then the lanes' login shell."""
    body = _probe_body(tools)
    return (
        f"C=ssh; {body}\n"
        f"sh=/bin/zsh; [ -x $sh ] || sh=/bin/bash\n"
        f"$sh -lc {shlex.quote('C=lane; ' + body)} </dev/null 2>/dev/null\n"
    )


def parse_probe(text: str) -> dict[str, dict[str, Seen]]:
    """{context: {tool: Seen}}"""
    out: dict[str, dict[str, Seen]] = {}
    for line in (text or "").splitlines():
        m = re.match(r"^(ssh|lane)\.([A-Za-z0-9._+-]+?)\.(path|version|alt)=(.*)$", line)
        if not m:
            continue
        ctx, tool, key, val = m.groups()
        s = out.setdefault(ctx, {}).setdefault(tool, Seen())
        if key == "path":
            s.path = val.strip()
        elif key == "version":
            s.version = val.strip()
        else:
            path, _, ver = val.partition(" ")
            s.alts.append((path, ver.strip()))
    return out
