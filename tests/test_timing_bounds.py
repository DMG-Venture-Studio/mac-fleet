"""No test bounds wall-clock time except through `timing.within`, and none retries a setup against the clock.

A bound written as `time.monotonic() - started < 1.5` passes on an idle Mac and fails on a worker running
sixteen shards; `within` holds the load headroom in one place. See `tests/timing.py`.
"""

import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).parent
CLOCKS = {"time", "monotonic", "perf_counter", "monotonic_ns", "perf_counter_ns", "time_ns"}


class _Clocks:
    """What reads the clock in one file: `time.<clock>()` under any name `time` is imported as, a clock
    imported by name (`from time import monotonic as now`), and any variable that holds such a reading
    in the function it is assigned in (or a function nested in that one)."""

    SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)

    def __init__(self, tree):
        self.modules, self.names, self.readings, self.scope = {"time"}, set(), set(), {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                self.modules.update(a.asname for a in n.names if a.name == "time" and a.asname)
            elif isinstance(n, ast.ImportFrom) and n.module == "time":
                self.names.update(a.asname or a.name for a in n.names if a.name in CLOCKS)
            for child in ast.iter_child_nodes(n):
                self.scope[child] = n if isinstance(n, self.SCOPES) else self.scope.get(n, tree)
        grew = True
        while grew:  # `started = now()`, then `end = started + 5`: both hold a clock reading
            grew = False
            for n in ast.walk(tree):
                if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None and self.reads(n.value):
                    for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                        new = {(self.scope[n], x.id) for x in ast.walk(t)
                               if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)} - self.readings
                        grew |= bool(new)
                        self.readings |= new

    def _held(self, name) -> bool:
        s = self.scope.get(name)
        while s is not None:
            if (s, name.id) in self.readings:
                return True
            s = self.scope.get(s)
        return False

    def is_clock(self, node) -> bool:
        if not isinstance(node, ast.Call):
            return False
        f = node.func
        return ((isinstance(f, ast.Attribute) and f.attr in CLOCKS and isinstance(f.value, ast.Name)
                 and f.value.id in self.modules) or (isinstance(f, ast.Name) and f.id in self.names))

    def reads(self, node) -> bool:
        """`node` holds a clock reading: a clock call, or a variable assigned from one."""
        return any(self.is_clock(x) or (isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and self._held(x))
                   for x in ast.walk(node))

    def is_difference(self, node) -> bool:
        # `time.time() - 3600` is a timestamp, not a measured duration.
        return (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub)
                and not isinstance(node.right, ast.Constant) and self.reads(node))

    def has_difference(self, node) -> bool:
        return any(self.is_difference(n) for n in ast.walk(node))


def _names(target):
    return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]


def violations(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    clocks = _Clocks(tree)
    _has_difference = clocks.has_difference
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


# Every way the clock can be spelled, times every way a duration can be taken from it.
SPELLINGS = {
    "module attribute": ("import time\n", "time.monotonic()"),
    "module alias": ("import time as clock\n", "clock.perf_counter()"),
    "imported by name": ("from time import monotonic\n", "monotonic()"),
    "imported under another name": ("from time import perf_counter as now\n", "now()"),
}
DURATIONS = {
    "clock minus a stored reading": "    started = {c}\n    work()\n    assert {c} - started < 1.5\n",
    "two stored readings": "    started = {c}\n    work()\n    ended = {c}\n    assert ended - started < 1.5\n",
    "a stored duration": "    started = {c}\n    work()\n    ended = {c}\n    took = ended - started\n    assert took < 1.5\n",
    "a reading kept from another": "    started = {c}\n    base = started\n    work()\n    ended = {c}\n"
                                   "    assert 1.5 > ended - base\n",
}


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("duration", DURATIONS)
def test_the_check_refuses_every_spelling_of_a_wall_clock_bound(spelling, duration):
    imports, clock = SPELLINGS[spelling]
    source = imports + "\n\ndef test_quick():\n" + DURATIONS[duration].format(c=clock)
    assert violations(source), source


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_the_check_allows_within_and_deadlines_in_every_spelling(spelling):
    imports, clock = SPELLINGS[spelling]
    source = (imports + "from timing import within\n\n\ndef test_quick():\n"
              f"    started = {clock}\n    work()\n    ended = {clock}\n    within(ended - started, 1.5, 'cut-off')\n"
              f"    end = {clock} + 5\n    while {clock} < end:\n        pass\n")
    assert not violations(source), source


def test_a_reading_in_one_test_does_not_mark_the_same_name_in_another():
    source = ("import time\n\n\ndef test_real():\n    t0 = time.time()\n\n\n"
              "def test_fake_clock(clock):\n    t0 = clock.t\n    clock.sleep(3)\n    assert clock.t - t0 <= 3\n")
    assert not violations(source)
