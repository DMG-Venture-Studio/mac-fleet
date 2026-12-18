"""Red lane (detach-and-fast-tests): the wall-clock check misses a clock imported by name.

`tests/test_timing_bounds.py` is meant to refuse every wall-clock bound not written through
`timing.within`. It recognises a clock only as `time.<clock>()`, so the same bound written after
`from time import monotonic` (an ordinary import style) passes the check, and the load-sensitive bound
the check exists to keep out comes straight back.
"""

from test_timing_bounds import violations

SOURCE = """\
from time import monotonic


def test_status_is_quick():
    started = monotonic()
    do_the_thing()
    assert monotonic() - started < 1.5
"""


def test_the_check_refuses_a_bound_on_a_clock_imported_by_name():
    assert violations(SOURCE), "a bound on `monotonic() - started` after `from time import monotonic` passed the check"
