"""Red lane (detach-and-fast-tests): the wall-clock check misses a duration taken as the difference of two
stored clock readings.

`tests/test_timing_bounds.py` is meant to refuse every wall-clock bound not written through
`timing.within`, so the next gate's tests cannot bring back the bound that broke the proof under load.
It only recognises a difference with a clock call inside it (`time.monotonic() - started`). The same
bound written with the end reading stored first (`ended - started`) is not seen, so a test bounding
wall time that way passes the check and flickers on a loaded worker exactly as before.
"""

from test_timing_bounds import violations

SOURCE = """\
import time


def test_status_is_quick():
    started = time.monotonic()
    do_the_thing()
    ended = time.monotonic()
    assert ended - started < 1.5
"""


def test_the_check_refuses_a_bound_on_two_stored_clock_readings():
    assert violations(SOURCE), "a bound on `ended - started` (two stored time.monotonic() readings) passed the check"
