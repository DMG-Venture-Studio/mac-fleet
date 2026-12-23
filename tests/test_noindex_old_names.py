"""Every folder fleet removes or replaces under its .noindex name also goes under the name it had before.

A job started, or a cache written, before the rename left its folder under the old name; whatever removes the
new name must remove the old one too, or it stays on disk for good.
"""

import json
import time

import pytest

from fleet_lib import cli, config, events, testrun


def _finished_local_job(handle: str, rc_file: bool):
    d = config.STATE / "detached" / handle
    (d / "tree" / "src").mkdir(parents=True)
    (d / "tree" / "src" / "big.bin").write_bytes(b"x" * 4096)
    now = time.time()
    (d / "record.json").write_text(json.dumps({
        "handle": handle, "kind": "local", "command": "echo old", "run": "echo old", "snapshot": "0" * 40,
        "host": "local", "keep": False, "cpus": 4, "created": events.now_iso(), "started_ts": now - 5}))
    (d / "lock").write_text("")
    (d / "log").write_bytes(b"old\n")
    if rc_file:
        (d / "rc").write_text(json.dumps({"rc": 0, "ended": events.now_iso(), "ended_at": now}))
    return d / "tree"


def _wait_collects(handle: str):
    cli.main(["wait", "--interval", "0.2", handle])


def _collect_cache_read(_handle: str):
    testrun.cache_file("repo", "key")  # every fleet test run that looks up its cached collection


def _old_collect_cache(_handle: str, rc_file: bool):
    old = config.STATE / "collect-cache"
    (old / "repo").mkdir(parents=True)
    (old / "repo" / "k.json").write_text("{}")
    return old


@pytest.mark.parametrize("make,remove,rc_file", [
    (_finished_local_job, _wait_collects, True),
    (_finished_local_job, _wait_collects, False),  # no exit code: the job was lost, and wait tidies it the same
    (_old_collect_cache, _collect_cache_read, False),
], ids=["detached-tree-done", "detached-tree-lost", "collect-cache"])
def test_the_old_name_goes_with_the_new(make, remove, rc_file, capsys):
    handle = f"old-name-{make.__name__.strip('_')}-{rc_file}"
    old = make(handle, rc_file)
    remove(handle)
    assert not old.exists()
