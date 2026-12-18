"""The main Mac's load check: the pure verdict, the reading, and the config key."""
import pytest

from fleet_lib import config, local


def test_verdict_safe_and_busy():
    v = local.load_verdict(9.6, 8, 1.5)
    assert v["safe"] is True and v["load_per_core"] == 1.2 and v["threshold"] == 1.5
    v = local.load_verdict(14.0, 8, 1.5)
    assert v["safe"] is False and "load 14.0 is over 12.0" in v["why"]


def test_answer_flips_exactly_at_the_limit():
    assert local.load_verdict(12.0, 8, 1.5)["safe"] is True
    assert local.load_verdict(12.01, 8, 1.5)["safe"] is False


def test_own_recent_local_runs_count_on_top():
    assert local.load_verdict(10.0, 8, 1.5, own_threads=3)["safe"] is False
    assert local.load_verdict(10.0, 8, 1.5, own_threads=2)["safe"] is True


@pytest.mark.parametrize("load1,cpus", [(None, 8), (float("nan"), 8), (-1.0, 8), (3.0, 0), (3.0, None)])
def test_unreadable_load_is_none_with_a_reason(load1, cpus):
    v = local.load_verdict(load1, cpus, 1.5)
    assert v["safe"] is None and v["why"]


def test_read_load_uses_the_fake(monkeypatch):
    monkeypatch.setenv("FLEET_TEST_LOAD", "9.6/8")
    assert local.read_load() == (9.6, 8)
    for bad in ("x/8", "-1/8", "nan/8", "3/0", "3"):
        monkeypatch.setenv("FLEET_TEST_LOAD", bad)
        assert local.read_load() is None


def test_read_load_failing_os_call(monkeypatch):
    monkeypatch.delenv("FLEET_TEST_LOAD", raising=False)
    monkeypatch.setattr(local.os, "getloadavg", lambda: (_ for _ in ()).throw(OSError("no")))
    assert local.read_load() is None


def test_config_default_and_bad_values(tmp_path):
    p = tmp_path / "fleet.toml"
    p.write_text("")
    assert config.load(p).load_max_per_core == 1.5
    p.write_text("[local]\nload_max_per_core = 2.5\n")
    assert config.load(p).load_max_per_core == 2.5
    for bad in ("0", "-1", '"x"', "true", "inf", "nan"):
        p.write_text(f"[local]\nload_max_per_core = {bad}\n")
        with pytest.raises(ValueError, match="load_max_per_core"):
            config.load(p)
