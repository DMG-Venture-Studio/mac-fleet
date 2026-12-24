"""`fleet test`: runner and argument handling, LPT packing, the durations store, junit merging, the
summary, and whole runs on the real lane runner (local transport) across two fake workers."""

import json
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from fleet_lib import cli, config, lanes, probe, testrun, wait
from fleet_lib.place import Decision
from test_offload import ROOT, needs_tmux, view, worker  # noqa: F401  (fixture)

RUNNER = f"{shlex.quote(sys.executable)} -m pytest"


# ---------- arguments ----------

@pytest.mark.parametrize("argv,runner,rest", [
    (["--", "-x", "tests"], None, ["-x", "tests"]),
    (["uv", "run", "pytest", "-x"], ["uv", "run", "pytest"], ["-x"]),
    (["uv", "run", "--group", "dev", "pytest", "-q"], ["uv", "run", "--group", "dev", "pytest"], ["-q"]),
    (["python", "-m", "pytest", "tests"], ["python", "-m", "pytest"], ["tests"]),
    (["pytest"], ["pytest"], []),
    (["tests/test_a.py::test_x", "-k", "pytest"], None, ["tests/test_a.py::test_x", "-k", "pytest"]),
    ([], None, []),
])
def test_split_runner(argv, runner, rest):
    assert testrun.split_runner(argv) == (runner, rest)


def test_default_runner(tmp_path):
    cfg = config.load()
    assert testrun.default_runner(cfg, str(tmp_path), "r") == ["python3", "-m", "pytest"]
    (tmp_path / "uv.lock").write_text("")
    assert testrun.default_runner(cfg, str(tmp_path), "r") == ["uv", "run", "pytest"]
    cfg.test = {"runner": "uv run --group dev pytest"}
    assert testrun.default_runner(cfg, str(tmp_path), "r")[-2:] == ["dev", "pytest"]
    cfg.repos = {"r": {"test_runner": "make-pytest"}}
    assert testrun.default_runner(cfg, str(tmp_path), "r") == ["make-pytest"]


def test_junit_and_positionals_are_taken_out():
    assert testrun.take_junit(["-x", "--junitxml=a.xml", "t"]) == (["-x", "t"], "a.xml")
    assert testrun.take_junit(["--junit-xml", "b.xml", "-q"]) == (["-q"], "b.xml")
    assert testrun.strip_positionals(["-k", "tests", "-m", "not slow", "tests"], ["tests"]) == ["-k", "tests", "-m", "not slow"]
    assert testrun.has_numprocesses(["-n", "3"]) and testrun.has_numprocesses(["--numprocesses=2"])
    assert not testrun.has_numprocesses(["-m", "n"])
    assert testrun.xdist_disabled(["-p", "no:xdist"])


def test_ids_between_repo_and_subdir():
    assert testrun.to_repo("pkg", "tests/test_a.py::T::t[x y]") == "pkg/tests/test_a.py::T::t[x y]"
    assert testrun.to_repo("pkg", "../other/test_b.py::t") == "other/test_b.py::t"
    assert testrun.from_repo("pkg", "pkg/tests/test_a.py::t[a::b]") == "tests/test_a.py::t[a::b]"
    assert testrun.from_repo("", "tests/test_a.py::t") == "tests/test_a.py::t"


# ---------- packing ----------

def test_lpt_by_id_beats_whole_files():
    # One file holds the long tests: keeping files whole puts them all on one shard.
    est = {f"heavy.py::t{i}": 4.0 for i in range(4)} | {f"light{j}.py::t{i}": 0.5 for j in range(4) for i in range(8)}
    by_file = testrun.pack(list(est), est, 4, by="file")
    by_id = testrun.pack(list(est), est, 4)
    span = lambda shards: max(testrun.shard_time(s, est, 1) for s in shards)  # noqa: E731
    assert span(by_file) == 16.0 and span(by_id) == 8.0
    assert sorted(i for s in by_id for i in s) == sorted(est)


def test_pack_with_cpus_and_small_suites():
    est = {f"t{i}": float(i) for i in range(1, 9)}
    shards = testrun.pack(list(est), est, 2, cpus=2)
    assert len(shards) == 2 and max(testrun.shard_time(s, est, 2) for s in shards) == 9.0
    assert testrun.pack(["a"], {"a": 1.0}, 5) == [["a"]]


def test_auto_shards():
    est = {f"t{i}": 1.0 for i in range(100)} | {"slow": 10.0}
    assert testrun.auto_shards(est, 1, 16, 0) == 11  # 110 s of tests, no shard shorter than the 10 s one
    assert testrun.auto_shards(est, 4, 16, 0) == 3
    assert testrun.auto_shards(est, 1, 16, 30) == 4  # start-up makes shards under 30 s not worth it
    assert testrun.auto_shards(est, 1, 5, 0) == 5
    assert testrun.auto_shards({"a": 1.0}, 1, 16, 0) == 1


def test_durations_store_and_estimates():
    testrun.save_durations("repo-d", {"a": 2.0, "b": 4.0})
    testrun.save_durations("repo-d", {"a": 4.0})
    store = testrun.load_durations("repo-d")
    assert store == {"a": 3.0, "b": 4.0}
    est, guessed = testrun.estimate(["a", "c"], store)
    assert est == {"a": 3.0, "c": 3.5} and guessed == 1
    assert testrun.estimate(["x"], {}) == ({"x": testrun.UNKNOWN_S}, 1)


# ---------- merge and summary ----------

def _junit(path, cases, failures=0):
    suite = ET.Element("testsuite", name="pytest", tests=str(len(cases)), failures=str(failures), errors="0", skipped="0")
    for c in cases:
        ET.SubElement(suite, "testcase", classname="tests.test_a", name=c, time="0.1")
    top = ET.Element("testsuites")
    top.append(suite)
    ET.ElementTree(top).write(path)


def test_merge_junit(tmp_path):
    _junit(tmp_path / "a.xml", ["t1", "t2"], failures=1)
    _junit(tmp_path / "b.xml", ["t3"])
    counts = testrun.merge_junit([tmp_path / "a.xml", tmp_path / "b.xml", tmp_path / "missing.xml"],
                                 tmp_path / "out.xml", 3.0)
    assert counts == {"tests": 3, "failures": 1, "errors": 0, "skipped": 0}
    suite = ET.parse(tmp_path / "out.xml").getroot().find("testsuite")
    assert [c.get("name") for c in suite.findall("testcase")] == ["t1", "t2", "t3"] and suite.get("tests") == "3"


def _res(**kw):
    r = {"counts": {"passed": 3}, "wall_s": 2.0, "predicted_makespan_s": 1.0, "actual_makespan_s": 1.2,
         "shards": [{"shard": 1, "host": "w1", "lane": "l1", "state": "done", "rc": 0, "log": None}],
         "failures": [], "not_run": [], "junit": "/j.xml", "dir": "/d"}
    r.update(kw)
    return r


def test_summary_is_short_and_capped():
    fails = [{"id": f"tests/test_a.py::t{i}", "outcome": "failed", "message": "assert 1 == 2\nmore\nand more\nhidden",
              "where": "tests/test_a.py:3"} for i in range(30)]
    text = testrun.render(_res(counts={"failed": 30, "passed": 5}, failures=fails), lines=10)
    lines = text.splitlines()
    assert lines[0].startswith("fleet test: 30 failed, 5 passed in 2.0s · 1 shard on w1 · makespan predicted 1.0s, actual 1.2s")
    assert lines[1] == "FAILED tests/test_a.py::t0 (tests/test_a.py:3)" and lines[2] == "  assert 1 == 2"
    assert "hidden" not in text and "... 28 more in /d/summary.json" in text
    assert len(lines) <= 1 + 10 + 3
    assert lines[-1] == "rerun only the failures: fleet test --rerun-failed"


def test_summary_names_the_run_folder_once():
    text = testrun.render(_res(junit="/state/test-runs/r1/junit.xml", dir="/state/test-runs/r1"))
    assert text.splitlines()[-1] == "junit: /state/test-runs/r1/junit.xml (summary.json and shard logs in the same folder)"
    assert text.count("/state/test-runs/r1") == 1
    text = testrun.render(_res(junit="/elsewhere/j.xml", dir="/state/test-runs/r1"))  # --junitxml outside the run
    assert text.splitlines()[-1] == "junit: /elsewhere/j.xml · logs: /state/test-runs/r1"


def test_exit_codes():
    assert testrun.exit_code(_res())[0] == 0
    assert testrun.exit_code(_res(counts={"failed": 1}))[0] == 1
    assert testrun.exit_code(_res(counts={"passed": 1, "not run": 2}))[0] == 1
    lost = _res(shards=[{"shard": 1, "host": "w1", "lane": "l1", "state": "lost", "rc": None}])
    assert testrun.exit_code(lost) == (wait.LOST, "lost", "lane l1 lost on w1")
    usage = _res(counts={}, shards=[{"shard": 1, "host": "w1", "lane": "l1", "state": "failed", "rc": 4}])
    assert testrun.exit_code(usage)[0] == 4


# ---------- whole runs on the lane runner ----------

SUITE = {
    "pkg/tests/test_math.py": """
import pytest

@pytest.mark.parametrize("n", range(6))
def test_even(n):
    assert n % 7 != 6

def test_broken():
    assert 1 + 1 == 3, "arithmetic"

class TestK:
    def test_skip(self):
        pytest.skip("not today")
""",
    "pkg/tests/test_io.py": """
import os, pytest

def test_lane_env():
    assert os.environ.get("FLEET_LANE") or os.environ.get("FLEET_LOCAL")

@pytest.mark.serial
def test_alone():
    pass

@pytest.mark.slow
def test_slow():
    pass
""",
    "pytest.ini": "[pytest]\nmarkers =\n    serial: one at a time\n    slow: slow\n",
}


@pytest.fixture
def suite(worker, monkeypatch, tmp_path):
    for rel, text in SUITE.items():
        p = worker / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    subprocess.run(["git", "-C", str(worker), "add", "."], check=True)
    subprocess.run(["git", "-C", str(worker), "commit", "-qm", "suite"], check=True)
    hosts = tmp_path / "hosts"
    (hosts / "w2" / ".fleet" / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "worker" / "lane", hosts / "w2" / ".fleet" / "bin" / "lane")
    views = [view(n, lanes_running=0, lanes_capacity=2, cpus=8) for n in ("w1", "w2")]
    monkeypatch.setattr(probe, "cached", lambda cfg, *a: views)
    monkeypatch.chdir(worker / "pkg")
    shutil.rmtree(config.DURATIONS, ignore_errors=True)
    shutil.rmtree(config.TEST_RUNS, ignore_errors=True)
    shutil.rmtree(config.COLLECT_CACHE, ignore_errors=True)
    return worker


def _test(capsys, *argv):
    rc = cli.main(["test", "--interval", "0.2", "--runner", RUNNER, *argv])
    out, err = capsys.readouterr()
    return rc, out, err


@needs_tmux
def test_fleet_test_end_to_end(suite, capsys):
    (suite / "pkg" / "tests" / "test_new.py").write_text("def test_uncommitted():\n    pass\n")  # the working tree goes
    rc, out, err = _test(capsys, "--json", "--shards", "2", "--", "-m", "not slow", "tests")
    r = json.loads(out)
    assert rc == 1 and r["exit"] == 1, err
    assert r["counts"] == {"passed": 9, "failed": 1, "skipped": 1}
    assert [f["id"] for f in r["failures"]] == ["pkg/tests/test_math.py::test_broken"]
    assert "arithmetic" in r["failures"][0]["message"]
    shards = r["shards"]
    assert len(shards) == 3 and {s["host"] for s in shards} == {"w1", "w2"}
    serial = [s for s in shards if s["serial"]]
    assert len(serial) == 1 and serial[0]["tests"] == 1
    assert sum(s["tests"] for s in shards) == 11
    assert all(Path(s["log"]).exists() for s in shards)
    # One junit with every case, under the run's folder.
    suite_el = ET.parse(r["junit"]).getroot().find("testsuite")
    assert len(suite_el.findall("testcase")) == 11 and suite_el.get("failures") == "1"
    assert Path(r["junit"]).parent == config.TEST_RUNS / (r["run"] + config.NOINDEX)
    # Durations were learned, keyed by repo-relative id; the lanes were cleaned up on the workers.
    store = testrun.load_durations(testrun.repo_identity(str(suite)))
    assert "pkg/tests/test_math.py::test_even[3]" in store and "pkg/tests/test_io.py::test_slow" not in store
    assert all(lanes.get(s["lane"])["state"] == "collected" for s in shards)
    assert "collecting on" in err and "FLEET-ERROR" not in err
    # Nothing in the repo changed.
    assert subprocess.run(["git", "-C", str(suite), "status", "--porcelain"], capture_output=True,
                          text=True).stdout == "?? pkg/tests/test_new.py\n"

    # The plain summary; then only the failure again, with the same options.
    rc, out, err = _test(capsys, "--rerun-failed")
    assert rc == 1 and "rerunning 1 test(s)" in err
    assert out.startswith("fleet test: 1 failed in ") and "FAILED pkg/tests/test_math.py::test_broken" in out
    assert "junit: " in out and "--rerun-failed" in out
    (suite / "pkg" / "tests" / "test_math.py").write_text(SUITE["pkg/tests/test_math.py"].replace("1 + 1 == 3", "1 + 1 == 2"))
    rc, out, err = _test(capsys, "--rerun-failed")
    assert rc == 0 and out.startswith("fleet test: 1 passed")
    rc, out, err = _test(capsys, "--rerun-failed")
    assert rc == 0 and "had no failures to rerun" in out


@needs_tmux
def test_fleet_test_collects_here_and_reports_collection_errors(suite, capsys):
    rc, out, err = _test(capsys, "--collect-local", "--shards", "1", "--", "-k", "even")
    assert rc == 0 and out.startswith("fleet test: 6 passed") and "collecting on" not in err
    (suite / "pkg" / "tests" / "test_bad.py").write_text("def test_x(:\n")
    rc, out, err = _test(capsys, "--collect-local")
    assert rc == 2 and "collection failed" in err and "SyntaxError" in err and out == ""
    (suite / "pkg" / "tests" / "test_bad.py").unlink()
    rc, out, err = _test(capsys, "--", "-k", "nothing_matches_this")
    assert rc == 5 and "no tests collected" in err


def test_fleet_test_runs_here_when_no_worker_fits(suite, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: Decision(None, "no host fits", [], {"w1": "on battery"},
                                                                       {"w1": "misfit"}))
    rc, out, err = _test(capsys, "--", "-m", "not serial", "tests/test_math.py")
    assert rc == 1
    assert err.strip().splitlines()[0] == "fleet: running here: no worker fits (w1: on battery)"
    assert out.startswith("fleet test: 1 failed, 6 passed, 1 skipped")
    assert out.splitlines()[0].endswith("· here: no worker fits (w1: on battery)")
    assert lanes.all_leases() == []


def test_fleet_test_remote_only_exits_120_and_runs_nothing_here(suite, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_decide", lambda *a, **k: Decision(None, "no host fits", [], {"w1": "on battery"},
                                                                       {"w1": "misfit"}))
    rc, out, err = _test(capsys, "--remote-only", "--", "-m", "not serial", "tests/test_math.py")
    assert rc == wait.NOTHING_FITS and out == "" and "running here" not in err
    assert "fleet: FLEET-ERROR 120 nothing_fits: no worker fits (w1: on battery); not running it here (--remote-only)" in err
    assert lanes.all_leases() == []


def test_fleet_test_remote_only_and_here_contradict(suite, capsys):
    rc, out, err = _test(capsys, "--remote-only", "--here", "--", "tests/test_math.py")
    assert rc == 2 and "contradict" in err and "running here" not in err


def test_fleet_test_script_reads_ids_from_a_file():
    text = testrun.script("pkg", ["uv", "run", "pytest"], ["-m", "not slow"], "shard", numprocesses='"$FLEET_CPUS"')
    assert 'FLEET_TEST_IDS="$_fo/payload/files/test-ids"' in text and "cd pkg || exit 1" in text
    assert "FLEET_BRIEF" not in text  # the brief is an agent's prompt, not a channel for test ids
    assert "uv run pytest -p fleet_test_plugin -m 'not slow' --disable-warnings --junitxml=" in text
    assert text.rstrip().endswith('(exit "$_rc")') and '-n "$FLEET_CPUS"' in text
    # The plugin travels inside the script, so any worker can run it.
    assert "def pytest_load_initial_conftests" in text
    sh = subprocess.run(["sh", "-n"], input=text, text=True, capture_output=True)
    assert sh.returncode == 0, sh.stderr


@needs_tmux
def test_fleet_test_timeout_stops_the_shards(suite, capsys):
    # `--timeout` counts collection too. Collecting this one file took about 0.4 s here, unloaded; the budget
    # is 30 s (at least four times a collection under load), so only the sleeping test can overrun it.
    (suite / "pkg" / "tests" / "test_wait.py").write_text("import time\n\ndef test_long():\n    time.sleep(300)\n")
    rc, out, err = _test(capsys, "--timeout", "30s", "--shards", "1", "--", "tests/test_wait.py")
    assert rc == wait.TIMEOUT
    assert "collection timed out" not in err
    assert "fleet: FLEET-ERROR 124 timeout: --timeout 30s passed" in err
    leases = [x for x in lanes.all_leases() if x["id"].endswith("-1")]
    assert leases and all(x.get("outcome") == "stopped" for x in leases)


@needs_tmux
def test_fleet_test_runs_a_shard_here_when_its_hand_off_fails(suite, capsys):
    (suite.parent / "hosts" / "w2" / ".fleet" / "bin" / "lane").unlink()  # w2 can't take the hand-off
    rc, out, err = _test(capsys, "--json", "--collect-local", "--shards", "2", "--", "-m", "not serial", "tests")
    r = json.loads(out)
    assert rc == 1 and r["counts"] == {"passed": 8, "failed": 1, "skipped": 1}
    assert sorted(s["host"] for s in r["shards"]) == ["local", "w1"]
    assert "runs here: hand-off to w2 failed" in err and "FLEET-ERROR" not in err


@needs_tmux
def test_fleet_test_remote_only_never_runs_a_shard_here_when_its_hand_off_fails(suite, capsys):
    (suite.parent / "hosts" / "w2" / ".fleet" / "bin" / "lane").unlink()  # w2 can't take the hand-off
    rc, out, err = _test(capsys, "--json", "--remote-only", "--collect-local", "--shards", "2", "--",
                         "-m", "not serial", "tests")
    r = json.loads(out)
    assert rc == wait.DISPATCH_ERROR and "runs here" not in err
    refused = [s for s in r["shards"] if s["host"] == "local"]  # the shard w2 failed to take
    assert refused and all(s["state"] == "dispatch_error" and not s.get("rc") for s in refused), r["shards"]


def test_plugin_adds_ids_once_and_leaves_them_for_xdist_workers(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("fleet_test_plugin_t", testrun.PLUGIN)
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    ids = tmp_path / "ids"
    ids.write_text("tests/test_a.py::t[x y]\ntests/test_b.py::t\n\n")
    monkeypatch.setenv("FLEET_TEST_IDS", str(ids))

    class Early:
        class known_args_namespace:
            file_or_dir = []

    args = ["-q", "tests/test_b.py::t"]  # an xdist that passes the parsed args already has some
    plugin.pytest_load_initial_conftests(Early, None, args)
    assert args == ["-q", "tests/test_b.py::t", "tests/test_a.py::t[x y]"]
    # Still set: pytest-xdist workers parse the original command line again and need the ids too.
    assert Early.known_args_namespace.file_or_dir == ["tests/test_a.py::t[x y]"]
    import os
    assert os.environ["FLEET_TEST_IDS"] == str(ids)


def test_fleet_test_usage_errors_are_fleet_errors(suite, capsys):
    rc, out, err = _test(capsys, "--timeout", "soon", "--", "tests")
    assert rc == wait.DISPATCH_ERROR and "FLEET-ERROR 125 dispatch_error: bad duration" in err
    rc, out, err = _test(capsys, "--collect-local", "--shards", "many", "--", "tests")
    assert rc == wait.DISPATCH_ERROR and "--shards must be a number or auto" in err and lanes.all_leases() == []


# ---------- what the suite needs ----------

def _cfg_with(tmp_path, monkeypatch, body: str):
    toml = tmp_path / "fleet.toml"
    toml.write_text((ROOT / "fleet.toml").read_text() + "\n" + body)
    monkeypatch.setenv("FLEET_CONFIG", str(toml))
    return config.load()


def test_repo_test_needs_merge_flags_and_validate(tmp_path, monkeypatch):
    cfg = _cfg_with(tmp_path, monkeypatch, '[repos.land]\ntest_needs = {docker = true, secrets = ["DATABASE_URL"], ram_gb = 6}\n')
    assert testrun.repo_test_needs(cfg, "other") == {}
    assert testrun.repo_test_needs(cfg, "other", docker=True, secrets=["A"]) == {"docker": True, "secrets": ["A"]}
    assert testrun.repo_test_needs(cfg, "land", secrets=["GH_TOKEN", "DATABASE_URL"]) == {
        "docker": True, "secrets": ["DATABASE_URL", "GH_TOKEN"], "ram_gb": 6}
    for bad, msg in (('{cpus = 4}', "unknown keys cpus"), ('{secrets = ["no-dash"]}', "not valid environment"),
                     ('{arch = "ppc"}', "needs.arch"), ('"docker"', "must be a table")):
        cfg = _cfg_with(tmp_path, monkeypatch, f"[repos.land]\ntest_needs = {bad}\n")
        with pytest.raises(ValueError, match=msg):
            testrun.repo_test_needs(cfg, "land")


def test_shard_jobs_carry_needs_and_ids_as_a_payload_file(suite, tmp_path, monkeypatch):
    import argparse
    import io
    import tarfile
    _cfg_with(tmp_path, monkeypatch, f'[repos.{lanes.repo_info(str(suite))[1]}]\ntest_needs = {{secrets = ["DB_URL"]}}\n')
    args = argparse.Namespace(pytest_args=[], runner=RUNNER, junitxml=None, timeout=None, docker=True, secret=["X_KEY"])
    run = testrun.Run(args)
    ids = tmp_path / "ids"
    ids.write_text("tests/test_math.py::test_broken\n")
    job = run._job("t", "c", "true", 4, ids)
    assert job["needs"] == {"docker": True, "secrets": ["DB_URL", "X_KEY"], "cpus": 4}
    assert "brief" not in job and job["files"] == {"test-ids": str(ids)}
    payload = lanes._payload("true", None, None, None, None, job["files"])
    with tarfile.open(fileobj=io.BytesIO(payload)) as tar:
        assert tar.extractfile("files/test-ids").read() == ids.read_bytes()
    with pytest.raises(lanes.LaneError, match="bad payload file name"):
        lanes._payload("true", None, files={"../x": str(ids)})


def test_fleet_test_with_docker_runs_here_when_no_worker_has_it(suite, monkeypatch, capsys):
    views = [view(n, lanes_running=0, lanes_capacity=2, cpus=8, docker=False) for n in ("w1", "w2")]
    monkeypatch.setattr(probe, "cached", lambda cfg, *a: views)
    rc, out, err = _test(capsys, "--docker", "--collect-local", "--", "-m", "not serial", "tests/test_math.py")
    assert rc == 1 and "fleet: running here: no worker fits" in err and "isn't running" in err
    assert out.startswith("fleet test: 1 failed, 6 passed, 1 skipped") and lanes.all_leases() == []


def test_exec_docker_flag_and_auto_detect(worker, monkeypatch):
    from fleet_lib import exec_
    monkeypatch.chdir(worker)
    assert exec_.build_job(["make", "check"])["needs"]["docker"] is False
    assert exec_.build_job(["make", "check"], docker=True)["needs"]["docker"] is True
    for cmd in ("docker compose up -d", "docker-compose run t", "make build && docker buildx bake"):
        assert exec_.build_job([cmd])["needs"]["docker"] is True


# ---------- the collection cache ----------

TREE = {"pytest.ini": "b1", "uv.lock": "b2", "requirements-dev.txt": "b3", "src/app.py": "b4",
        "tests/test_a.py": "b5", "tests/conftest.py": "b6", "README.md": "b7"}


def _key(tree=None, runner=("pytest",), args=("-q",), rel="", markers=("serial",), plugin="p"):
    return testrun.collection_key(tree or TREE, list(runner), list(args), rel, list(markers), plugin)


@pytest.mark.parametrize("change", [
    {"tree": {**TREE, "pytest.ini": "x"}},
    {"tree": {**TREE, "uv.lock": "x"}},
    {"tree": {**TREE, "requirements-dev.txt": "x"}},
    {"tree": {**TREE, "tests/test_new.py": "x"}},
    {"tree": {k: v for k, v in TREE.items() if k != "tests/test_a.py"}},
    {"runner": ("uv", "run", "pytest")}, {"args": ("-q", "-k", "a")}, {"rel": "pkg"}, {"markers": ()}, {"plugin": "q"},
])
def test_collection_key_changes_with_each_input(change):
    assert _key(**change) != _key()


def test_collection_key_ignores_what_a_source_or_test_edit_changes():
    edited = {**TREE, "src/app.py": "new", "tests/test_a.py": "new", "tests/conftest.py": "new", "README.md": "new"}
    assert _key(edited) == _key()
    assert _key({**TREE, "tests/__pycache__/test_a.cpython-312.pyc": "x"}) == _key()  # a run's own bytecode


# Every change that can alter which tests pytest finds, and so must miss the cache.
_CONFIGS = ["pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "setup.cfg", "tox.ini",
            "sub/pytest.toml", "uv.lock", "poetry.lock", "requirements-dev.txt"]
_NEW_FILES = ["tests/test_notes.txt", "docs/guide.rst", "tests/cases.yaml", "tests/.hidden", "tests/test_x.py",
              "README"]


@pytest.mark.parametrize("args,named", [
    (("-c", "ci/pytest.ini"), "ci/pytest.ini"), (("--config-file=ci/pytest.ini",), "ci/pytest.ini"),
    (("--rootdir", ".", "-c", "ci/pytest.ini"), "ci/pytest.ini"), (("tests/test_a.py",), "tests/test_a.py"),
    (("tests/test_a.py::test_one",), "tests/test_a.py"),
    # every way the option parser lets an option carry its value, for a file no config name covers
    (("-c", "ci/ci.ini"), "ci/ci.ini"), (("-cci/ci.ini",), "ci/ci.ini"), (("-c=ci/ci.ini",), "ci/ci.ini"),
    (("-qcci/ci.ini",), "ci/ci.ini"), (("-qc", "ci/ci.ini"), "ci/ci.ini"), (("-qc=ci/ci.ini",), "ci/ci.ini"),
    (("--config-file=ci/ci.ini",), "ci/ci.ini"), (("--config-file", "ci/ci.ini"), "ci/ci.ini"),
])
def test_collection_key_follows_a_file_the_arguments_name(args, named):
    tree = {**TREE, "ci/pytest.ini": "c1", "ci/ci.ini": "c1"}
    assert _key({**tree, named: "edited"}, args=args) != _key(tree, args=args)


@pytest.mark.parametrize("name", _CONFIGS)
@pytest.mark.parametrize("change", ["edit", "add", "remove"])
def test_collection_key_follows_every_config_file(name, change):
    base = {**TREE, name: "c1"} if change != "add" else {k: v for k, v in TREE.items() if k != name}
    after = ({**base, name: "c2"} if change == "edit" else {**base, name: "c1"} if change == "add"
             else {k: v for k, v in base.items() if k != name})
    assert _key(after) != _key(base)


@pytest.mark.parametrize("name", _NEW_FILES)
@pytest.mark.parametrize("change", ["add", "remove", "rename"])
def test_collection_key_follows_every_file_name(name, change):
    base = {**TREE, name: "n1"} if change != "add" else TREE
    after = ({**TREE, name: "n1"} if change == "add" else TREE if change == "remove"
             else {**TREE, name + ".moved": "n1"})
    assert _key(after) != _key(base)


def test_entry_validity_follows_each_recorded_file():
    entry = {"data": {"items": [["a", "a", False]]}, "files": {"tests/test_a.py": "b5", "tests/conftest.py": "b6"}}
    assert testrun.entry_valid(entry, TREE)
    assert not testrun.entry_valid(entry, {**TREE, "tests/test_a.py": "x"})
    assert not testrun.entry_valid(entry, {**TREE, "tests/conftest.py": "x"})
    assert not testrun.entry_valid(entry, {**TREE, "other/conftest.py": "x"})  # a conftest the entry never saw
    assert not testrun.entry_valid(entry, {k: v for k, v in TREE.items() if k != "tests/test_a.py"})
    for bad in (None, {}, {"data": {}, "files": {}}, {"data": {"items": []}, "files": {}}, {"data": {"items": [1]}, "files": []}):
        assert not testrun.entry_valid(bad, TREE)


def _run(capsys, *extra):
    rc, out, err = _test(capsys, "--json", "--collect-local", "--shards", "1", *extra, "--", "-m", "not serial", "tests")
    r = json.loads(out)
    return rc, r, err


def _commit(repo, msg="more"):
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", msg], check=True)


def _entries():
    return sorted(config.COLLECT_CACHE.rglob("*.json"))


@needs_tmux
def test_a_second_run_uses_the_cached_collection(suite, capsys):
    rc, first, _ = _run(capsys)
    assert first["collection"] == "collected" and first["collect_s"] is not None and len(_entries()) == 1
    rc, second, _ = _run(capsys)
    assert second["collection"] == "cached" and second["counts"] == first["counts"]
    rc, third, _ = _run(capsys, "--recollect")
    assert third["collection"] == "collected" and third["counts"] == first["counts"]
    rc, out, err = _test(capsys, "--collect-local", "--shards", "1", "--", "-m", "not serial", "tests")
    assert out.splitlines()[0].endswith("collection cached · on the workers")


@needs_tmux
def test_a_source_edit_still_hits_but_test_and_file_changes_collect_afresh(suite, capsys):
    (suite / "pkg" / "helper.py").write_text("X = 1\n")
    _commit(suite)
    assert _run(capsys)[1]["collection"] == "collected"
    (suite / "pkg" / "helper.py").write_text("X = 2\n")
    assert _run(capsys)[1]["collection"] == "cached"
    math = suite / "pkg" / "tests" / "test_math.py"
    math.write_text(math.read_text() + "\ndef test_added():\n    pass\n")
    r = _run(capsys)[1]
    assert r["collection"] == "collected" and r["counts"]["passed"] >= 1
    (suite / "pkg" / "tests" / "test_extra.py").write_text("def test_extra():\n    pass\n")
    assert _run(capsys)[1]["collection"] == "collected"
    (suite / "pkg" / "tests" / "test_extra.py").unlink()
    assert _run(capsys)[1]["collection"] == "cached"  # the tree is the one stored two runs ago
    (suite / "pkg" / "tests" / "test_io.py").unlink()
    assert _run(capsys)[1]["collection"] == "collected"


@needs_tmux
def test_a_test_added_to_a_file_with_every_test_deselected_collects_afresh(suite, capsys):
    only_slow = suite / "pkg" / "tests" / "test_only_slow.py"
    only_slow.write_text("import pytest\n\n@pytest.mark.slow\ndef test_s():\n    pass\n")
    args = ("-m", "not slow and not serial")
    rc, out, _ = _test(capsys, "--json", "--collect-local", "--shards", "1", "--", *args, "tests")
    assert json.loads(out)["collection"] == "collected"
    only_slow.write_text(only_slow.read_text() + "\ndef test_fast():\n    pass\n")
    rc, out, _ = _test(capsys, "--json", "--collect-local", "--shards", "1", "--", *args, "tests")
    r = json.loads(out)
    assert r["collection"] == "collected" and r["counts"]["passed"] >= 1
    assert not r["not_run"]


@needs_tmux
@pytest.mark.parametrize("config,text,name", [
    ("pytest.ini", None, "pkg/tests/test_notes.txt"),
    (".pytest.ini", "[pytest]\nmarkers =\n    serial: s\n    slow: s\naddopts = --doctest-glob=*.rst\n", "pkg/tests/guide.rst"),
    ("pytest.toml", '[pytest]\nmarkers = ["serial: s", "slow: s"]\naddopts = ["--doctest-glob=*.md"]\n', "pkg/tests/guide.md"),
])
def test_a_new_file_pytest_collects_runs_after_a_cached_collection(suite, capsys, config, text, name):
    if text:
        (suite / "pytest.ini").unlink()
        (suite / config).write_text(text)
        _commit(suite, config)
    assert _run(capsys)[1]["collection"] == "collected"
    (suite / name).write_text(">>> 1 + 1\n3\n")
    r = _run(capsys)[1]
    rel = name.removeprefix("pkg/")
    assert r["collection"] == "collected" and any(f["id"].startswith(f"pkg/{rel}") for f in r["failures"]), (r["failures"], r["counts"])


# Every way the pytest arguments can name a configuration file, a file of arguments or a plugin. None may
# use the cache: what such a file does to the test list is not in the key.
_UNCACHED_ARGS = [
    ("-c", "ci.ini"), ("-cci.ini",), ("-c=ci.ini",), ("-qc", "ci.ini"), ("-qcci.ini",), ("-qc=ci.ini",),
    ("-xvc", "ci.ini"), ("-c", "/abs/ci.ini"), ("--rootdir", ".", "-c", "ci.ini"),
    ("--config-file", "ci.ini"), ("--config-file=ci.ini",), ("--config-fil=ci.ini",), ("--conf", "ci.ini"),
    ("@sel.txt",), ("@sub/sel.txt", "tests"), ("tests", "@sel.txt"), ("@/abs/sel.txt",),
    ("-p", "selplugin"), ("-pselplugin",), ("-p=selplugin",), ("-qp", "selplugin"), ("-qpselplugin",),
    ("-p", "no:randomly"), ("-pno:xdist",), ("-p", "pkg.selplugin"), ("-Zp", "selplugin"),
    ("-q", "-k", "a", "-p", "selplugin", "tests"),
]
# Arguments that name none of those, some with the same letters in an option's value.
_CACHED_ARGS = [
    (), ("-q",), ("tests",), ("tests/test_a.py::test_one",), ("-m", "not serial", "tests"), ("-k", "cp"),
    ("-kcp",), ("-qkpc",), ("-xvq",), ("-rp",), ("-m", "p and c"), ("--co",), ("--cov=pkg",), ("--confcutdir=.",),
    ("-o", "python_files=check_*.py"), ("-opython_files=c.py",), ("-W", "error::pytest.PytestWarning"),
    ("-n", "4"), ("--deselect=tests/test_a.py::test_c",), ("--doctest-glob=*.rst",), ("--ignore=tests/cp",),
]


@pytest.mark.parametrize("args", _UNCACHED_ARGS)
def test_arguments_that_name_a_file_or_plugin_never_use_the_cache(args):
    assert not testrun.args_cacheable(list(args))
    assert not testrun.args_cacheable(["-q", *args, "tests"])


@pytest.mark.parametrize("args", _CACHED_ARGS)
def test_arguments_that_name_no_file_or_plugin_use_the_cache(args):
    assert testrun.args_cacheable(list(args))


_DESELECT_PLUGIN = """
def pytest_collection_modifyitems(config, items):
    drop = [i for i in items if i.name in {names!r}]
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = [i for i in items if i not in drop]
"""
_CI_INI = "[pytest]\nmarkers =\n    serial: one at a time\n    slow: slow\naddopts = {addopts}\n"
_DESELECT = "--deselect=pkg/tests/test_math.py::test_broken"
# Under `--rootdir=.` (which `-c` needs here) node ids start at pkg/, the folder the run starts in.
_CI_BEFORE, _CI_AFTER = _CI_INI.format(addopts=_DESELECT.replace("pkg/", "")), _CI_INI.format(addopts="")


@needs_tmux
@pytest.mark.parametrize("name,before,after,args", [
    ("ci.ini", _CI_BEFORE, _CI_AFTER, ("-c", "ci.ini", "--rootdir=.")),
    ("ci.ini", _CI_BEFORE, _CI_AFTER, ("-qcci.ini", "--rootdir=.")),
    ("ci.ini", _CI_BEFORE, _CI_AFTER, ("--config-file=ci.ini", "--rootdir=.")),
    ("sel.txt", _DESELECT + "\n", "-q\n", ("@sel.txt",)),
    ("selplugin.py", _DESELECT_PLUGIN.format(names={"test_broken"}), _DESELECT_PLUGIN.format(names=set()),
     ("-p", "selplugin")),
    ("selplugin.py", _DESELECT_PLUGIN.format(names={"test_broken"}), _DESELECT_PLUGIN.format(names=set()),
     ("-pselplugin",)),
], ids=["-c", "-c attached and bundled", "--config-file", "@file", "-p", "-p attached"])
def test_a_run_whose_arguments_name_a_file_or_plugin_collects_afresh_and_stores_nothing(suite, capsys, name, before,
                                                                                       after, args):
    """The file or module stops deselecting a failing test: the next run must run that test."""
    def run():
        rc, out, err = _test(capsys, "--json", "--collect-local", "--shards", "1", "--", *args,
                             "-m", "not serial", "tests")
        r = json.loads(out)
        return rc, r, [f["id"] for f in r["failures"]], err

    broken = "pkg/tests/test_math.py::test_broken"
    (suite / "pkg" / name).write_text(before)
    _commit(suite, name)
    rc, first, ids, err = run()
    assert first["collection"] == "collected" and broken not in ids and rc == 0, (rc, ids, err)
    assert not _entries()
    rc, same, ids, err = run()  # nothing changed, and still no cached collection
    assert same["collection"] == "collected" and same["counts"] == first["counts"] and not _entries()
    (suite / "pkg" / name).write_text(after)
    rc, second, ids, err = run()
    assert second["collection"] == "collected" and broken in ids and rc == 1, (rc, ids, err)
    assert not _entries()


@needs_tmux
def test_a_corrupt_or_truncated_entry_is_a_miss(suite, capsys):
    first = _run(capsys)[1]
    (entry,) = _entries()
    entry.write_text(entry.read_text()[:40])
    again = _run(capsys)[1]
    assert again["collection"] == "collected" and again["counts"] == first["counts"]
    entry.write_text("[]")
    assert _run(capsys)[1]["collection"] == "collected"


@needs_tmux
def test_ids_that_no_longer_exist_drop_the_entry_and_the_run_collects_afresh(suite, capsys):
    first = _run(capsys)[1]
    (entry,) = _entries()
    data = json.loads(entry.read_text())
    data["data"]["items"].append(["tests/test_math.py::test_gone", "pkg/tests/test_math.py::test_gone", False])
    entry.write_text(json.dumps(data))
    rc, r, err = _run(capsys)
    assert r["collection"] == "collected" and r["counts"] == first["counts"] and rc == 1
    assert "cached collection is dropped" in err and "Collecting afresh" in err
    assert "test_gone" not in json.dumps(r["failures"]) and not r["not_run"]


def test_the_summary_names_the_collection():
    base = {"counts": {"passed": 1}, "wall_s": 1.0, "shards": [], "failures": [], "junit": "/r/junit.xml", "dir": "/r"}
    line = lambda **kw: testrun.render({**base, **kw}).splitlines()[0]  # noqa: E731
    assert line(collection="cached").endswith("collection cached")
    assert line(collection="collected", collect_s=2.34).endswith("collected in 2.3s")
    assert line(collection="none", fallback="no workers").endswith("no collection")
