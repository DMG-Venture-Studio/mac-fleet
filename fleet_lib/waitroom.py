"""Waiting for a lane to come free, shared by `fleet test` and `fleet exec`.

The caller's own attempt does the placing; this loop only decides how long to wait, how often to
probe the workers again, and what to say once. A caller that records its state (the test run's
fair-share record) passes the writers in; `fleet exec` passes none and so writes no record.
"""

from __future__ import annotations

import time

from .place import Decision, outcome

REPROBE_S = 15  # re-probe the workers at most this often while waiting
GONE_S = 60     # a worker a job waits for is gone once it has not answered for this long, not after one missed probe


class Patience:
    """Reads placement's answers for one job (or one test run) that may be waiting for a worker.

    A worker busy enough to be waited for is also the one most likely to miss a probe. Without this, one missed probe
    read as "no worker reachable" and sent every waiting job to the main Mac at once. A worker this job has not seen
    lately gets no such time, so a job that is not waiting still runs here at once."""

    def __init__(self, waiting: bool = False):
        self.seen: dict[str, float] = {}  # worker: when it last could have taken the job, now or once something frees up
        self.since = time.time() if waiting else None  # already waiting when made: who for is not known

    def saw(self, host: str) -> None:
        self.seen[host] = time.time()

    def forget(self, host: str) -> None:
        """A hand-off to it failed: that is no missed probe."""
        self.seen.pop(host, None)
        self.since = None

    def judge(self, d: Decision) -> tuple[str, str]:
        """place.outcome(d), but still "wait" while a worker this job waits for has been silent for under GONE_S."""
        now = time.time()
        for h, kind in d.rejected_kinds.items():
            if kind == "capacity":
                self.saw(h)
        how, why = outcome(d)
        if how != "here":
            return how, why
        silent = [h for h, kind in d.rejected_kinds.items()
                  if kind == "unreachable" and now - (self.seen.get(h) or self.since or 0) < GONE_S]
        return ("wait", "; ".join(f"{h}: {d.rejected[h]}" for h in silent[:3])) if silent else (how, why)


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
