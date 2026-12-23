"""Waiting for a lane to come free, shared by `fleet test` and `fleet exec`.

The caller's own attempt does the placing; this loop only decides how long to wait, how often to
probe the workers again, and what to say once. A caller that records its state (the test run's
fair-share record) passes the writers in; `fleet exec` passes none and so writes no record.
"""

from __future__ import annotations

import time

REPROBE_S = 15  # re-probe the workers at most this often while waiting


class NoRoom(Exception):
    """No lane came free within the budget; `why` is the last reason placement gave."""

    def __init__(self, why: str, waited: float):
        super().__init__(why)
        self.why, self.waited = why, waited


class Overtime(Exception):
    """The caller's own --timeout passed while waiting."""

    def __init__(self, waited: float):
        super().__init__("timeout")
        self.waited = waited


def until_room(attempt, budget: float, interval: float, fresh: bool, note, on_wait=None, on_placed=None, left=None):
    """Call attempt(fresh) until it does not answer ("wait", why, reprobe_now).

    Returns (that answer, seconds waited). Raises NoRoom once `budget` seconds of waiting have passed
    (at once when the budget is 0), Overtime when left() runs out. on_wait runs when waiting begins,
    on_placed when a wait ends in a placement."""
    t_wait, last_probe = None, time.time()
    while True:
        res = attempt(fresh)
        if res[0] != "wait":
            if t_wait is not None and on_placed:
                on_placed()
            return res, (time.time() - t_wait if t_wait is not None else 0.0)
        why = res[1]
        if t_wait is None:
            if budget <= 0:
                raise NoRoom(why, 0.0)
            t_wait = time.time()
            note(f"waiting for a lane ({why})")
            if on_wait:
                on_wait()
        elapsed = time.time() - t_wait
        if elapsed >= budget:
            raise NoRoom(why, budget)  # the wait is accounted as the budget, not the overshoot of the last nap
        remaining = left() if left else None
        if remaining is not None and remaining <= 0:
            raise Overtime(elapsed)
        nap = min(interval, budget - elapsed)
        time.sleep(max(0.0, min(nap, remaining) if remaining is not None else nap))
        fresh = bool(res[2]) or time.time() - last_probe >= REPROBE_S
        if fresh:
            last_probe = time.time()
