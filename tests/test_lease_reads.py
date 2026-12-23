"""Lane ids never repeat one in use, and reading every lease re-reads only the files that changed."""

import json
from pathlib import Path

import pytest

from fleet_lib import config, lanes


def _lease(lane_id, state="running", created_ts=1.0):
    lanes.save({"id": lane_id, "state": state, "host": "w1", "created_ts": created_ts})


@pytest.fixture(autouse=True)
def _own_lanes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LANES", tmp_path / "lanes")
    monkeypatch.setattr(config, "STATE", tmp_path)


@pytest.mark.parametrize("taken", ["lease", "shard lease", "detached job"])
def test_a_new_id_skips_one_already_in_use(monkeypatch, taken):
    draws = iter(["73cc", "73cc", "0001"])
    monkeypatch.setattr(lanes.secrets, "token_hex", lambda _n: next(draws))
    first = lanes.new_id()
    if taken == "detached job":
        (config.STATE / "detached" / first).mkdir(parents=True)
    else:
        _lease(first + ("-1" if taken == "shard lease" else ""))
    assert first.endswith("-73cc") and lanes.new_id().endswith("-0001")


def test_only_changed_leases_are_read_again(monkeypatch):
    for i in range(5):
        _lease(f"a{i}", "collected", float(i))
    assert [x["id"] for x in lanes.all_leases()] == ["a0", "a1", "a2", "a3", "a4"]
    read, real = [], Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda p, *a, **k: read.append(p.stem) or real(p, *a, **k))
    _lease("a2", "running", 2.0)
    (config.LANES / "a4.json").unlink()
    other = {"id": "a9", "state": "done", "host": "w1", "created_ts": 9.0}
    (config.LANES / "a9.json").write_text(json.dumps(other))  # another process's lease
    got = lanes.all_leases()
    assert {x["id"]: x["state"] for x in got} == {"a0": "collected", "a1": "collected", "a2": "running",
                                                  "a3": "collected", "a9": "done"}
    assert sorted(read) == ["a2", "a9"]


def test_a_caller_changing_a_lease_does_not_change_what_the_next_one_reads():
    _lease("a0")
    lanes.all_leases()[0]["state"] = "lost"
    assert lanes.all_leases()[0]["state"] == "running"
