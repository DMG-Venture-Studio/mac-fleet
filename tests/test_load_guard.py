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


# ---------- the check on runs fleet starts here on its own ----------

import subprocess  # noqa: E402
import time  # noqa: E402

from fleet_lib import cli, lanes, loadguard, remote  # noqa: E402
from timing import within  # noqa: E402
from test_exec_robust import provisioned  # noqa: E402,F401  (fixture)
from test_offload import worker  # noqa: E402,F401  (fixture)


@pytest.fixture(autouse=True)
def _leave_no_host_profile():
    yield
    (config.HOSTS / "w1.json").unlink(missing_ok=True)


def _offline(monkeypatch):
    monkeypatch.setattr(remote, "run_script", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("ssh", 1)))


def test_admit_writes_a_record_the_next_caller_counts(monkeypatch):
    monkeypatch.setenv("FLEET_TEST_LOAD", "10.0/8")
    notes = []
    loadguard.admit(4, 0, notes.append)
    assert local.recent_local_threads() == 4  # this process's own run counts in its own next check too
    assert list((config.STATE / "local-jobs").glob(f"{__import__('os').getpid()}.*.json"))


def test_admit_refuses_past_wait_max_naming_the_load(monkeypatch):
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    notes = []
    with pytest.raises(loadguard.MainMacBusy, match=r"load 14\.0 on 8 cores is over 12\.0; --here runs it here now"):
        loadguard.admit(1, 0.3, notes.append, interval=0.1)
    assert len(notes) == 1 and "14.0" in notes[0]


def test_admit_goes_when_the_load_drops_while_waiting(monkeypatch):
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    calls = []

    def quiet_soon(_):
        calls.append(1)
        monkeypatch.setenv("FLEET_TEST_LOAD", "2.0/8")

    loadguard.admit(1, 5, quiet_soon, interval=0.1)
    assert calls == [1]


def test_unreadable_load_goes_with_a_line(monkeypatch):
    monkeypatch.setenv("FLEET_TEST_LOAD", "nan/8")
    notes = []
    loadguard.admit(1, 0, notes.append)
    assert len(notes) == 1 and "could not be read" in notes[0]


def test_exec_with_no_worker_on_a_busy_mac_exits_120_and_runs_nothing(provisioned, monkeypatch, capsys):
    _offline(monkeypatch)
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    monkeypatch.chdir(provisioned)
    rc = cli.main(["exec", "--wait-max", "0", "--", "echo ran > marker"])
    err = capsys.readouterr().err
    assert rc == 120
    assert "fleet: FLEET-ERROR 120 main_mac_busy: load 14.0 on 8 cores is over 12.0; --here runs it here now" in err
    assert "running here instead" not in err and not (provisioned / "marker").exists()


def test_exec_detach_refuses_the_same_way_before_any_handle(provisioned, monkeypatch, capsys):
    _offline(monkeypatch)
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    monkeypatch.chdir(provisioned)
    rc = cli.main(["exec", "--detach", "--wait-max", "0", "--", "true"])
    out, err = capsys.readouterr()
    assert rc == 120 and out == "" and "main_mac_busy" in err


def test_the_limit_comes_from_fleet_toml(provisioned, monkeypatch, capsys):
    _offline(monkeypatch)
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    monkeypatch.chdir(provisioned)
    conf = provisioned / "own.toml"
    conf.write_text("[local]\nload_max_per_core = 2.0\n")
    monkeypatch.setattr(config, "CONFIG", conf)
    monkeypatch.setenv("FLEET_CONFIG", str(conf))
    assert cli.main(["exec", "--wait-max", "0", "--", "true"]) == 0


def test_load_check_is_not_slow_to_refuse(provisioned, monkeypatch):
    _offline(monkeypatch)
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    monkeypatch.chdir(provisioned)
    t = time.time()
    cli.main(["exec", "--wait-max", "0", "--", "true"])
    within(time.time() - t, 10, "refusing with --wait-max 0")


# ---------- Spotlight: only the bulky folders carry the skip ending ----------

def test_bulky_folders_end_in_noindex_and_the_state_root_and_records_do_not():
    assert config.NOINDEX == ".noindex"
    from fleet_lib import detach
    assert detach.TREE.endswith(".noindex") and config.COLLECT_CACHE.name.endswith(".noindex")
    for stays in (config.STATE, config.LANES, config.KEYS, config.TEST_RUNS):
        assert not stays.name.endswith(".noindex")
    assert not (config.TEST_RUNS / "active").name.endswith(".noindex") and detach.root().name == "detached"
