"""Comparing version numbers. Its own small module, so the session-start hook can load it in time."""

from __future__ import annotations

import re

# 1.2.3, v1.2, 1.2.3-rc.1, 1.2.3+build. Anything else can't be compared, so it reads "unknown", never "current".
VERSION = re.compile(r"v?([0-9]+(?:\.[0-9]+)*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z.-]+)?")


def parse(v: str | None) -> tuple | None:
    """A sort key: trailing zeros don't count, and a pre-release comes before its release."""
    m = VERSION.fullmatch(v.strip()) if isinstance(v, str) else None
    if not m:
        return None
    nums = [int(x) for x in m.group(1).split(".")]
    while nums and nums[-1] == 0:
        nums.pop()
    pre = tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in m.group(2).split(".")) if m.group(2) else ()
    return tuple(nums), not pre, pre


def compare(a: str | None, b: str | None) -> int | None:
    """-1, 0 or 1 for a < b, a == b, a > b; None if either can't be read."""
    pa, pb = parse(a), parse(b)
    if pa is None or pb is None:
        return None
    return (pa > pb) - (pa < pb)


def at_least(a: str | None, b: str | None) -> bool:
    c = compare(a, b)
    return c is not None and c >= 0
