"""The main Mac's load check for every run fleet starts here on its own.

A run that falls back to this Mac asks first: it reads the load, adds the recent local runs
(`local-jobs/`), decides and writes its own record in one `lanes.lock()` section, so two callers
at the same moment count each other. While the Mac is over its limit the run waits, outside the lock.
`--here` never comes through here.
"""

from __future__ import annotations

import os
import time

from . import config, lanes, local

BUSY = "main_mac_busy"


class MainMacBusy(Exception):
    """This Mac stayed over its load limit for the whole wait; the message is the FLEET-ERROR text."""


def admit(cpus: int, wait_max_s: float, note, interval: float = 3.0, cfg: config.Config | None = None):
    """Return the run's record once this Mac may take a local run of `cpus` threads; else raise MainMacBusy.

    The caller ends the record (`local.end_local_run`) when the run stops, so a stopped run never counts."""
    limit = (cfg.load_max_per_core if cfg else config.DEFAULT_LOAD_MAX_PER_CORE)
    t0 = time.monotonic()
    said = False
    while True:
        with lanes.lock():
            load = local.read_load()
            v = local.load_verdict(*(load or (None, None)), limit, local.recent_local_threads())
            if v["safe"] is not False:
                record = local.record_local_run(cpus)
                if v["safe"] is None:
                    note(f"{v['why']}; running here without a load check")
                return record
        elapsed = time.monotonic() - t0
        msg = v["why"].replace(" is over", f" on {v['cpus']} cores is over", 1)
        if elapsed >= wait_max_s:
            raise MainMacBusy(f"{msg}; --here runs it here now")
        if not said:
            note(f"this Mac is busy ({msg}); waiting for it to quiet down, up to {_fmt(wait_max_s)} (--here runs it now)")
            said = True
        time.sleep(max(0.01, min(interval, wait_max_s - elapsed)))


def _fmt(s: float) -> str:
    return f"{s / 60:g}m" if s >= 60 else f"{s:g}s"


def local_cpus() -> int:
    return os.cpu_count() or 1
