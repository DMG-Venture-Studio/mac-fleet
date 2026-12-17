"""No test bounds wall-clock time except through `timing.within`, and none retries a setup against the clock.

A bound written as `time.monotonic() - started < 1.5` passes on an idle Mac and fails on a worker running
sixteen shards; `within` holds the load headroom in one place. See `tests/timing.py`.
"""

import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).parent
CLOCKS = {"time", "monotonic", "perf_counter", "monotonic_ns", "perf_counter_ns", "time_ns"}


def _is_clock(node) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in CLOCKS
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "time")


def _is_difference(node) -> bool:
    # `time.time() - 3600` is a timestamp, not a measured duration.
    return (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub) and not isinstance(node.right, ast.Constant)
            and any(_is_clock(n) for n in ast.walk(node)))


def _has_difference(node) -> bool:
    return any(_is_difference(n) for n in ast.walk(node))


def _names(target):
    return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]


def violations(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    found = []
    # Helpers that return a measured duration, and which positions of a returned tuple hold it.
    timers = {}
    for f in ast.walk(tree):
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for r in ast.walk(f):
                if isinstance(r, ast.Return) and r.value is not None and _has_difference(r.value):
                    elts = r.value.elts if isinstance(r.value, ast.Tuple) else None
                    timers[f.name] = {i for i, e in enumerate(elts) if _has_difference(e)} if elts else None
    tainted = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and n.value is not None:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            if _has_difference(n.value):
                for t in targets:
                    tainted.update(_names(t))
            elif isinstance(n.value, ast.Call) and getattr(n.value.func, "id", None) in timers:
                where = timers[n.value.func.id]
                for t in targets:
                    if where is not None and isinstance(t, ast.Tuple):
                        tainted.update(_names(e) [0] for i, e in enumerate(t.elts) if i in where and _names(e))
                    else:
                        tainted.update(_names(t))
    for n in ast.walk(tree):
        if isinstance(n, ast.Compare):
            for side in [n.left, *n.comparators]:
                if _has_difference(side) or any(x.id in tainted for x in ast.walk(side) if isinstance(x, ast.Name)
                                                and not isinstance(x.ctx, ast.Store)):
                    found.append((n.lineno, "wall-clock bound outside timing.within"))
                    break
        if (isinstance(n, ast.For) and isinstance(n.iter, ast.Call) and getattr(n.iter.func, "id", "") == "range"
                and any(isinstance(x, (ast.Raise, ast.Assert)) or "fail" in ast.dump(x)
                        for stmt in n.orelse for x in ast.walk(stmt))):
            found.append((n.lineno, "setup retried against the clock (for ... range ... else fail)"))
    return sorted(set(found))


def test_no_test_bounds_wall_time_outside_within():
    bad = [f"{p.name}:{line}: {why}" for p in sorted(TESTS.glob("*.py")) if p.name != "timing.py"
           for line, why in violations(p.read_text())]
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize("source", [
    "import time\nt=time.monotonic()\nassert time.monotonic() - t < 1\n",
    "import time\nt=time.perf_counter()\ntook = time.perf_counter() - t\nassert took < 1\n",
    "import time\ndef helper():\n    t=time.time()\n    return 1, time.time() - t\ndef test():\n    r, secs = helper()\n    assert secs < 2\n",
    "def test():\n    for attempt in range(3):\n        pass\n    else:\n        raise AssertionError('setup')\n",
    "import pytest\ndef test():\n    for attempt in range(3):\n        pass\n    else:\n        pytest.fail('x')\n",
])
def test_the_check_refuses_each_unbounded_form(source):
    assert violations(source)


@pytest.mark.parametrize("source", [
    "import time\nfrom timing import within\nt=time.monotonic()\nwithin(time.monotonic() - t, 1.5, 'cut-off')\n",
    "import time\nend = time.time() + 5\nwhile time.time() < end:\n    pass\n",
])
def test_the_check_allows_within_and_deadlines(source):
    assert not violations(source)
