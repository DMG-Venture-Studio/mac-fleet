"""Lane ids never repeat one in use."""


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


