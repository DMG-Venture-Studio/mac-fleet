"""The pytest plugin `fleet test` loads in every pytest it runs (`-p fleet_test_plugin`).

Standalone on purpose: it is copied next to each run (on a worker, inside the shard's cmd.sh)
and put on PYTHONPATH, so it must import nothing but the standard library and pytest. Each
part switches on with an environment variable, so loading it changes nothing by itself:

  FLEET_TEST_IDS=<file>      append the node ids in <file> (one per line) to the arguments, so a
                             shard's ids never go through argv (no length limit)
  FLEET_TEST_COLLECT=<file>  after collection, write the selected items as JSON: node id as typed
                             from this directory, pytest's own node id, whether a serial marker is set
  FLEET_TEST_SERIAL=a,b      the marker names FLEET_TEST_COLLECT calls serial
  FLEET_TEST_REPORT=<file>   at the end, write each test's outcome, duration (setup + call +
                             teardown) and, for failures, the error, as JSON

FLEET_TEST_COLLECT's JSON also lists "modules": every file pytest collected tests from or tried
to, deselected and empty ones included, so a cached collection can tell when one of them changes.

Under pytest-xdist the controller sees every worker's reports, so only it writes the report.
"""

from __future__ import annotations

import json
import os
import time

import pytest

_REPORT: dict = {}
_T0 = [0.0]


def _invocation_dir(config) -> str:
    params = getattr(config, "invocation_params", None)
    return str(params.dir) if params is not None else os.getcwd()


def _rootdir(config) -> str:
    root = getattr(config, "rootpath", None)
    return str(root) if root is not None else str(config.rootdir)


def as_typed(config, nodeid: str) -> str:
    """pytest's node id is relative to the rootdir; as an argument it is read relative to the cwd."""
    path, sep, rest = nodeid.partition("::")
    rel = os.path.relpath(os.path.join(_rootdir(config), path), _invocation_dir(config))
    return rel.replace(os.sep, "/") + sep + rest


_ENV: dict[str, str] = {}


def _env(name: str, default=None):
    """A FLEET_TEST_* setting as it was when pytest started (see pytest_load_initial_conftests)."""
    return _ENV.get(name, os.environ.get(name, default) if not _ENV else default)


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config, parser, args):
    # Read our settings once, before any conftest runs: a suite's conftest may clear FLEET_* from
    # the environment (mac-fleet's own does), and its tests may start pytest themselves.
    _ENV.update({k: v for k, v in os.environ.items() if k.startswith("FLEET_TEST_")})
    # Not popped: pytest-xdist workers parse the original command line again (this plugin with it),
    # so they need the ids too. Ids already in args (an xdist that passes the parsed args) aren't doubled.
    path = _env("FLEET_TEST_IDS")
    if not path:
        return
    with open(path, encoding="utf-8") as f:
        have = set(args)
        ids = [i for i in (line.rstrip("\n") for line in f) if i.strip() and i not in have]
    args.extend(ids)
    ns = getattr(early_config, "known_args_namespace", None)
    if ns is not None and hasattr(ns, "file_or_dir"):
        ns.file_or_dir = list(ns.file_or_dir or []) + ids


def pytest_configure(config):
    _T0[0] = time.time()


_MODULES: set[str] = set()
_ROOT: list[str] = []


def pytest_collectreport(report):
    nodeid = report.nodeid
    if nodeid and "::" not in nodeid and _ROOT and os.path.isfile(os.path.join(_ROOT[0], nodeid)):
        _MODULES.add(nodeid)


def pytest_collection(session):
    _ROOT[:] = [_rootdir(session.config)]


def pytest_collection_finish(session):
    out = _env("FLEET_TEST_COLLECT")
    config = session.config
    if not out or hasattr(config, "workerinput"):
        return
    markers = [m for m in _env("FLEET_TEST_SERIAL", "").split(",") if m.strip()]
    items = []
    for item in session.items:
        serial = any(item.get_closest_marker(m.strip()) is not None for m in markers)
        items.append([as_typed(config, item.nodeid), item.nodeid, serial])
    pm = config.pluginmanager
    data = {
        "items": items,
        "xdist": bool(pm.hasplugin("xdist") or pm.hasplugin("xdist.plugin")),
        "pytest": getattr(pytest, "__version__", ""),
        "args": [str(a) for a in (getattr(config.option, "file_or_dir", None) or [])],
        "rootdir": _rootdir(config),
        "modules": sorted(as_typed(config, m) for m in _MODULES),
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f)


def _crash(report) -> str:
    lr = report.longrepr
    crash = getattr(lr, "reprcrash", None)
    if crash is not None and getattr(crash, "message", None):
        return str(crash.message)
    if isinstance(lr, tuple) and len(lr) == 3:  # a skip: (path, line, reason)
        return str(lr[2])
    text = str(lr or "").strip().splitlines()
    return text[-1] if text else ""


def pytest_runtest_logreport(report):
    if not _env("FLEET_TEST_REPORT"):
        return
    r = _REPORT.setdefault(report.nodeid, {"duration": 0.0, "outcome": "passed"})
    r["duration"] += float(getattr(report, "duration", 0) or 0)
    xfail = hasattr(report, "wasxfail")
    if report.failed:
        new = "failed" if report.when == "call" else "error"
        if r["outcome"] != "failed":
            r["outcome"] = new
        r["message"] = _crash(report)
        text = getattr(report, "longreprtext", "") or str(report.longrepr or "")
        r["longrepr"] = text[-6000:]
        if report.location:
            r["where"] = f"{report.location[0]}:{(report.location[1] or 0) + 1}"
    elif report.skipped and r["outcome"] == "passed":
        r["outcome"] = "xfailed" if xfail else "skipped"
        r["message"] = _crash(report)
    elif report.passed and xfail and report.when == "call":
        r["outcome"] = "xpassed"


def pytest_sessionfinish(session, exitstatus):
    out = _env("FLEET_TEST_REPORT")
    config = session.config
    if not out or hasattr(config, "workerinput"):
        return
    tests = {as_typed(config, nodeid): {"nodeid": nodeid, **r} for nodeid, r in _REPORT.items()}
    data = {"tests": tests, "session_s": round(time.time() - _T0[0], 3), "exitstatus": int(exitstatus)}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f)
