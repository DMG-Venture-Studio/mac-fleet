"""`fleet status` (cached state only), the background refresh, `fleet preflight`, and the plugin's SessionStart hook."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import FAKE_DOCKER_DIR

from fleet_lib import config, preflight, status
from timing import within

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "plugin" / "hooks" / "session-start.sh"


def up(name, running=1, **kw):
    v = {"name": name, "reachable": True, "arch": "x86_64", "cpus": 16, "mem_total_gb": 32, "mem_free_pct": 50,
         "lanes_capacity": 6, "lanes_running": running, "docker": True, "lane_runner": True, "on_ac": True,
         "disk_free_gb": 200, "tools": {"claude": True, "docker": True, "uv": True, "codex": False}}
    v.update(kw)
    return v


def down(name):
    return {"name": name, "reachable": False, "error": "ssh: connect to host timed out"}


def write_state(state: Path, hosts=None, age=120, known=("a", "b"), history=None, leases=()):
    """A driver's state folder: known machines, their profiles, a probe `age` seconds old."""
    (state / "hosts").mkdir(parents=True, exist_ok=True)
    (state / "known.json").write_text(json.dumps({n: {"hostname": f"fleet-{n}", "ip": "100.64.0.1", "user": "me"} for n in known}))
    for n in known:
        (state / "hosts" / f"{n}.json").write_text(json.dumps(
            {"name": n, "specs": {"arch": "x86_64", "threads": 16, "ram_gb": 32}, "profile": {"role": "worker", "lanes": 6}}))
    if hosts is not None:
        (state / "probe.json").write_text(json.dumps({"ts": time.time() - age, "hosts": hosts}))
    if history:
        (state / "logs").mkdir(exist_ok=True)
        (state / "logs" / "probe.jsonl").write_text("".join(json.dumps(r) + "\n" for r in history))
    if leases:
        (state / "lanes").mkdir(exist_ok=True)
        for lease in leases:
            (state / "lanes" / f"{lease['id']}.json").write_text(json.dumps(lease))


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Point every path status reads at a fresh driver home, and make this Mac not look like a worker.

    Every config path under the suite's state folder moves, not a hand-picked few: status also counts the live
    `fleet test` runs (TEST_RUNS), the lanes, the local jobs and the detached ones, and another test's
    leftovers there must not show in this one's figures."""
    state = tmp_path / "state"
    old = config.STATE
    for attr in dir(config):
        val = getattr(config, attr)
        if attr.isupper() and isinstance(val, Path) and (val == old or old in val.parents):
            monkeypatch.setattr(config, attr, state / val.relative_to(old))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "fleet.toml")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FLEET_HOSTNAME_OVERRIDE", "driver-mac")
    monkeypatch.setenv("FLEET_STATUS_REFRESH", "0")
    return tmp_path


# ---------- verdicts ----------

def test_not_set_up_says_so_and_writes_nothing(home):
    s = status.summary()
    assert s["state"] == "not_set_up" and s["verdict"] == "not set up"
    assert status.hook_text(s) == ""
    assert not (home / "state").exists() and not (home / "fleet.toml").exists()


def test_ready_counts_lanes_threads_ram_and_tools(home):
    write_state(home / "state", [up("a", 1), up("b", 2, arch="arm64", docker=False)])
    s = status.summary()
    assert s["state"] == "ready"
    assert s["verdict"] == "fleet ready: 2 workers, 9 lanes free (docker, arm64, x86_64)"
    t = s["totals"]
    assert (t["lanes_free"], t["cpu_threads"], t["ram_gb"], t["ram_free_gb"]) == (9, 32, 64, 32)
    assert t["tools"] == ["claude", "docker", "uv"] and t["docker"]
    assert [w["last_seen_age_s"] < 200 for w in s["workers"]] == [True, True]


def test_lanes_started_since_the_probe_count_as_taken(home):
    leases = [{"id": f"x{i}", "host": "a", "state": "running", "created_ts": time.time()} for i in range(5)]
    write_state(home / "state", [up("a", 1), down("b")], leases=leases)
    s = status.summary()
    assert s["state"] == "busy" and s["totals"]["lanes_free"] == 0
    assert s["verdict"] == "fleet busy: 1 worker, 0 lanes free (docker, x86_64)"


def test_offline_and_last_seen_from_history(home):
    seen = int(time.time()) - 7200
    write_state(home / "state", [down("a"), down("b")],
                history=[{"ts": seen, "hosts": [{"name": "a", "reachable": True}]}, {"ts": seen + 60, "hosts": [{"name": "a", "reachable": False}]}])
    s = status.summary()
    assert s["state"] == "offline" and s["verdict"] == "fleet offline: run locally"
    a, b = s["workers"]
    assert a["last_seen_ts"] == seen and b["last_seen_ts"] is None
    assert "a 2h ago" in status.brief(s) and "b never" in status.brief(s)
    assert status.hook_text(s).count("\n") == 1


def test_stale_after_an_hour_and_never_probed(home):
    write_state(home / "state", [up("a"), up("b")], age=3 * 3600)
    s = status.summary()
    assert s["state"] == "stale" and s["verdict"] == "fleet stale (last probe 3h ago)"
    (home / "state" / "probe.json").unlink()
    assert status.summary()["verdict"] == "fleet stale (never probed)"


def test_stale_threshold_comes_from_fleet_toml(home):
    (home / "fleet.toml").write_text("[status]\nstale_after_min = 1\n\n[offload]\nlocal_below_min = 5\n")
    write_state(home / "state", [up("a"), up("b")], age=300)
    s = status.summary()
    assert s["state"] == "stale" and s["local_below_min"] == 5
    assert "over 5 min" in status.hook_text(s)


def test_on_a_worker_mac_status_stays_quiet(home, monkeypatch):
    write_state(home / "state", [up("a"), up("b")])
    monkeypatch.setenv("FLEET_HOSTNAME_OVERRIDE", "fleet-i9a")
    s = status.summary()
    assert s["state"] == "worker" and status.hook_text(s) == ""


def test_lanes_for_this_repo(home, tmp_path):
    repo = tmp_path / "web"
    (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    leases = [{"id": "1216-aaaa", "host": "a", "state": "running", "created_ts": 1, "repo_path": str(repo.resolve()), "title": "t"},
              {"id": "1216-bbbb", "host": "a", "state": "done", "created_ts": 1, "repo_path": str(repo.resolve())},
              {"id": "1216-cccc", "host": "b", "state": "running", "created_ts": 1, "repo_path": "/elsewhere"}]
    write_state(home / "state", [up("a"), up("b")], leases=leases)
    s = status.summary(cwd=str(repo / "src"))
    assert [x["id"] for x in s["repo"]["lanes_running"]] == ["1216-aaaa"]
    assert "1216-aaaa" in status.hook_text(s)


def test_hook_text_is_at_most_six_lines_and_says_when_to_fall_back(home):
    write_state(home / "state", [up("a"), up("b")])
    text = status.hook_text(status.summary())
    lines = text.strip().splitlines()
    assert 1 < len(lines) <= 6
    assert lines[0].startswith("fleet ready: 2 workers, 10 lanes free")
    assert "fleet exec -q -- <cmd>" in text and "fleet test -q -- <pytest args>" in text and "--local-ok" not in text and "FLEET-ERROR" in text
    assert "run it locally" in text and "don't ask" in text


def test_status_never_contacts_workers(home, monkeypatch):
    write_state(home / "state", [up("a"), up("b")], age=99999)

    def boom(*a, **k):
        raise AssertionError("status must not run anything")
    monkeypatch.setattr(subprocess, "run", boom)
    status.summary()


# ---------- background refresh ----------

def test_refresh_starts_once_detached_and_respects_the_lock(home, monkeypatch, tmp_path):
    write_state(home / "state", [up("a"), up("b")], age=3600)
    marker = tmp_path / "refreshed"
    monkeypatch.setenv("FLEET_STATUS_REFRESH", "1")
    monkeypatch.setenv("FLEET_STATUS_REFRESH_CMD", f"sleep 1; touch {marker}")
    s = status.summary()
    assert status.maybe_refresh(s) is True
    assert not marker.exists()  # started the probe without waiting for it
    assert status.maybe_refresh(s) is False  # cooldown
    lock = home / "state" / status.REFRESH_LOCK
    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert status.maybe_refresh(s) is False  # past the cooldown, but the first refresh still holds the lock
    for _ in range(50):
        if marker.exists():
            break
        time.sleep(0.1)
    assert marker.exists()


def test_no_refresh_when_fresh_or_disabled(home, monkeypatch):
    write_state(home / "state", [up("a"), up("b")], age=30)
    monkeypatch.setenv("FLEET_STATUS_REFRESH", "1")
    assert status.maybe_refresh(status.summary()) is False
    write_state(home / "state", [up("a"), up("b")], age=3600)
    monkeypatch.setenv("FLEET_STATUS_REFRESH", "0")
    assert status.maybe_refresh(status.summary()) is False
    monkeypatch.setenv("FLEET_STATUS_REFRESH", "1")
    monkeypatch.setenv("FLEET_LANE", "1216-aaaa")
    assert status.maybe_refresh(status.summary()) is False


# ---------- the CLI ----------

def _env(home: Path, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("FLEET_CONFIG", "FLEET_LANE")}
    env.update(FLEET_HOME=str(home), FLEET_STATE=str(home / "state"), HOME=str(home / "home"),
               FLEET_HOSTNAME_OVERRIDE="driver-mac", FLEET_STATUS_REFRESH="0", PYTHONPATH=str(ROOT))
    env.update(extra)
    return env


def _children_cpu() -> float:
    import resource
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def test_cli_brief_json_and_fast(home):
    write_state(home / "state", [up("a"), up("b")])
    cpu = _children_cpu()
    res = subprocess.run([sys.executable, "-m", "fleet_lib", "status", "--brief", "--json"], capture_output=True,
                         text=True, env=_env(home), cwd=ROOT)
    assert _children_cpu() - cpu < 1.5  # CPU time, not wall time: it holds on a loaded worker too
    assert res.returncode == 0 and res.stderr == ""
    assert json.loads(res.stdout)["state"] == "ready"
    res = subprocess.run([sys.executable, "-m", "fleet_lib", "status", "--brief"], capture_output=True, text=True,
                         env=_env(home), cwd=ROOT)
    assert res.stdout.splitlines()[0] == "fleet ready: 2 workers, 10 lanes free (docker, x86_64)"


def test_cli_status_goes_through_main_too(home, capsys):
    from fleet_lib import cli
    write_state(home / "state", [up("a"), up("b")])
    assert cli.main(["status", "--brief"]) == 0
    assert capsys.readouterr().out.startswith("fleet ready")


# ---------- the SessionStart hook ----------

def _fake_fleet(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "fleet-stub"
    p.write_text("#!/bin/bash\n" + body + "\n")
    p.chmod(0o755)
    return p


def _real_fleet(tmp_path: Path) -> Path:
    return _fake_fleet(tmp_path, f'exec {sys.executable} -m fleet_lib "$@"')


def run_hook(home: Path, fleet: Path, **extra):
    started = time.monotonic()
    res = subprocess.run(["bash", str(HOOK)], input='{"hook_event_name":"SessionStart","source":"startup"}',
                         capture_output=True, text=True, env=_env(home, FLEET_HOOK_FLEET=str(fleet), **extra), cwd=ROOT)
    return res, time.monotonic() - started


# A loaded worker can take seconds to start Python; these tests check what the hook prints, so its
# cut-off is set well out of the way. The cut-off itself is checked with a fake slow `fleet`.
REAL_FLEET_LIMIT = "60"
SLOW_LIMIT = 1.0  # the cut-off the fake-slow-fleet tests set
DEFAULT_LIMIT = 1.5  # the cut-off the script promises when FLEET_HOOK_TIMEOUT is unset


def test_hook_ready_injects_a_short_block_quickly(home, tmp_path):
    write_state(home / "state", [up("a"), up("b")])
    res, _ = run_hook(home, _real_fleet(tmp_path), FLEET_HOOK_TIMEOUT=REAL_FLEET_LIMIT)  # not the cut-off's test
    assert res.returncode == 0 and res.stderr == ""
    lines = res.stdout.strip().splitlines()
    assert 2 <= len(lines) <= 6 and lines[0].startswith("fleet ready")


@pytest.mark.parametrize("case", ["not_set_up", "offline", "worker_name", "worker_lane_runner", "opt_out", "in_lane"])
def test_hook_says_at_most_one_line_otherwise(home, tmp_path, case):
    extra = {}
    if case != "not_set_up":
        write_state(home / "state", [down("a"), down("b")] if case == "offline" else [up("a"), up("b")])
    if case == "worker_name":
        extra["FLEET_HOSTNAME_OVERRIDE"] = "fleet-i9a"
    if case == "worker_lane_runner":
        lane = home / "home" / ".fleet" / "bin" / "lane"
        lane.parent.mkdir(parents=True)
        lane.write_text("#!/bin/sh\n")
        lane.chmod(0o755)
    if case == "opt_out":
        extra["FLEET_HOOK"] = "0"
    if case == "in_lane":
        extra["FLEET_LANE"] = "1216-aaaa"
    res, _ = run_hook(home, _real_fleet(tmp_path), FLEET_HOOK_TIMEOUT=REAL_FLEET_LIMIT, **extra)
    assert res.returncode == 0 and res.stderr == ""
    said = [x for x in res.stdout.strip().splitlines() if not x.startswith("fleet is now ")]  # tests/test_hook_news.py
    assert len(said) == (1 if case == "offline" else 0)


# The cut-off the script promises when nothing overrides it (plugin/README.md: "cut off at 1.5 s"), and
# the one the fake-slow-fleet tests set. Each is checked against a `fleet` slower than both allow.
CUT_OFFS = {"the default": (None, DEFAULT_LIMIT), "an override": (str(SLOW_LIMIT), SLOW_LIMIT)}


@pytest.mark.parametrize("cut_off", CUT_OFFS)
@pytest.mark.parametrize("body", ["sleep 10; echo late", "echo boom >&2; exit 3", "echo partial; kill -9 $$",
                                  "(sleep 10; echo orphan) & echo hi; exit 7"])
def test_hook_never_fails_never_hangs_never_prints_errors(home, tmp_path, body, cut_off):
    env, limit = CUT_OFFS[cut_off]
    extra = {"FLEET_HOOK_REFRESH": "0"} if env is None else {"FLEET_HOOK_TIMEOUT": env, "FLEET_HOOK_REFRESH": "0"}
    res, secs = run_hook(home, _fake_fleet(tmp_path, body), **extra)
    assert res.returncode == 0 and res.stderr == "" and res.stdout == ""
    within(secs, limit, f"the hook's cut-off ({cut_off})")


def test_hook_missing_fleet_is_silent(home, tmp_path):
    res, _ = run_hook(home, tmp_path / "nope")
    assert (res.returncode, res.stdout, res.stderr) == (0, "", "")


def test_hooks_json_is_valid_and_points_at_the_script():
    hooks = json.loads((ROOT / "plugin" / "hooks" / "hooks.json").read_text())
    entry = hooks["hooks"]["SessionStart"][0]
    cmd = entry["hooks"][0]
    assert cmd["type"] == "command" and "${CLAUDE_PLUGIN_ROOT}/hooks/session-start.sh" in cmd["command"]
    assert cmd["timeout"] <= 10 and os.access(HOOK, os.X_OK)


# ---------- preflight ----------

# These tests are about what preflight reports. Its 2.5 s limit per worker is for a live worker; here the
# script shares a loaded worker with fifteen test shards, and passing it read as "no answer".
LOADED = 30


def _docker_state(fake, ok: int, why: str = "") -> None:
    """A write check the lane runner made just now, so preflight reads it instead of checking."""
    (fake / "a" / ".fleet" / "docker-state").write_text(
        f"epoch={int(time.time())}\nendpoint=unix://{FAKE_DOCKER_DIR}/docker.sock\ndocker={ok}\ndocker_why={why}\n")


@pytest.fixture
def fake_workers(home, tmp_path, monkeypatch):
    fake = tmp_path / "fake"
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(fake))
    bin_dir = fake / "a" / ".fleet" / "bin"
    bin_dir.mkdir(parents=True)
    shutil.copy(ROOT / "worker" / "lane", bin_dir / "lane")
    _docker_state(fake, 1)
    (fake / "b").mkdir(parents=True)  # reachable, but never provisioned
    write_state(home / "state", [up("a"), up("b")])
    repo = tmp_path / "web"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    return fake, repo


def test_preflight_checks_each_worker_in_parallel(fake_workers):
    _, repo = fake_workers
    r = preflight.run(cwd=str(repo), timeout=LOADED)
    assert r["ok"] == ["a"] and r["state"] == "ready"
    a, b = r["workers"]
    assert a["reachable"] and a["lane_runner"] and a["lanes_running"] == 0 and "setup" not in a
    assert not b["ok"] and "no lane runner" in b["why"]
    within(r["secs"], 2.5, "preflight answers within its per-worker limit")
    assert "1/2 workers can take a job: a" in preflight.render(r)


def test_preflight_wants_the_repo_setup_and_docker_when_asked(fake_workers):
    fake, repo = fake_workers
    (repo / ".fleet").mkdir()
    (repo / ".fleet" / "worker-setup.sh").write_text("#!/bin/sh\ntrue\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "setup"], check=True)
    r = preflight.run(["a"], cwd=str(repo), timeout=LOADED)
    assert r["ok"] == [] and "web worker setup missing" in r["workers"][0]["why"]
    d = fake / "a" / ".fleet" / "setup" / "web"
    d.mkdir(parents=True)
    (d / "last.rc").write_text("0 abc 2026-12-16T00:00:00Z\n")
    assert preflight.run(["a"], cwd=str(repo), timeout=LOADED)["ok"] == ["a"]
    (d / "last.rc").write_text("2 abc 2026-12-16T00:00:00Z\n")
    assert "failed (exit 2)" in preflight.run(["a"], cwd=str(repo), timeout=LOADED)["workers"][0]["why"]
    (d / "last.rc").write_text("0 abc 2026-12-16T00:00:00Z\n")
    r = preflight.run(["a"], need_docker=True, cwd=str(repo), timeout=LOADED)
    assert r["ok"] == ["a"] and r["workers"][0]["docker"]
    _docker_state(fake, 0, "engine did not answer in 10 s")
    r = preflight.run(["a"], need_docker=True, cwd=str(repo), timeout=LOADED)
    assert r["ok"] == [] and r["workers"][0]["why"] == "Docker down: engine did not answer in 10 s"


def test_preflight_unknown_host_and_not_set_up(home):
    assert preflight.run()["state"] == "not_set_up"
    write_state(home / "state", [up("a")], known=("a",))
    with pytest.raises(ValueError):
        preflight.run(["zz"])


def test_preflight_times_out_a_stuck_worker(fake_workers, monkeypatch):
    def stuck(host, script, timeout):
        raise subprocess.TimeoutExpired("ssh", timeout)
    monkeypatch.setattr(preflight, "_ssh", stuck)
    r = preflight.run(timeout=0.5)
    assert r["ok"] == [] and all("no answer within 0.5s" in w["why"] for w in r["workers"])


def test_hook_runs_on_resume_too():
    hooks = json.loads((ROOT / "plugin" / "hooks" / "hooks.json").read_text())
    assert set(hooks["hooks"]["SessionStart"][0]["matcher"].split("|")) >= {"startup", "resume", "clear", "compact"}


def _wait_for(pred, secs=30.0):
    end = time.monotonic() + secs
    while time.monotonic() < end and not pred():
        time.sleep(0.1)
    return pred()


def _recording_fleet(tmp_path: Path, calls: Path, release: Path) -> Path:
    """A slow `fleet` that notes each call in `calls` as `hook` (the script's own call, which writes to a
    file) or `warm-up` (the background one, which writes to /dev/null), then holds until `release` exists.
    On a loaded worker the script's own call may be cut off before its first line runs, so a test counts
    only the warm-ups, and the warm-up lasts until the test lets it go, not for a guessed time."""
    return _fake_fleet(tmp_path, f'if [ -c /dev/stdout ]; then echo "warm-up $FLEET_STATUS_REFRESH" >> "{calls}"; '
                                 f'else echo "hook $FLEET_STATUS_REFRESH" >> "{calls}"; fi; '
                                 f'for _ in $(seq 1200); do [ -e "{release}" ] && break; sleep 0.05; done; '
                                 'echo "fleet ready"')


def _warm_ups(calls: Path) -> list[str]:
    return [c for c in calls.read_text().splitlines() if c.startswith("warm-up")] if calls.exists() else []


def test_slow_status_warms_up_in_the_background_once(home, tmp_path):
    calls, release = tmp_path / "calls", tmp_path / "release"
    slow = _recording_fleet(tmp_path, calls, release)
    lock = home / "home" / ".cache" / "fleet" / "hook-warm.lock"
    env = {"XDG_CACHE_HOME": str(home / "home" / ".cache"), "FLEET_HOOK_TIMEOUT": str(SLOW_LIMIT)}
    res, secs = run_hook(home, slow, **env)
    assert (res.returncode, res.stdout, res.stderr) == (0, "", "")
    within(secs, SLOW_LIMIT, "the hook's cut-off")
    assert lock.is_dir()  # taken before the script returns, held while the warm-up runs
    assert _wait_for(lambda: len(_warm_ups(calls)) == 1)
    res, _ = run_hook(home, slow, **env)  # a second slow session while it runs: no second warm-up
    assert (res.returncode, res.stdout, res.stderr) == (0, "", "")
    assert lock.is_dir()
    release.touch()
    assert _wait_for(lambda: not lock.exists())
    assert len(_warm_ups(calls)) == 1


def test_hook_refresh_off_starts_nothing(home, tmp_path):
    calls, release = tmp_path / "calls", tmp_path / "release"
    slow = _recording_fleet(tmp_path, calls, release)
    env = {"FLEET_HOOK_REFRESH": "0", "XDG_CACHE_HOME": str(home / "home" / ".cache")}
    res, _ = run_hook(home, slow, FLEET_HOOK_TIMEOUT=str(SLOW_LIMIT), **env)
    assert (res.returncode, res.stdout, res.stderr) == (0, "", "")
    release.touch()
    assert not (home / "home" / ".cache" / "fleet" / "hook-warm.lock").exists()
    assert _warm_ups(calls) == []
    # and the script tells `fleet status` not to start its own background probe either
    calls.unlink(missing_ok=True)
    res, _ = run_hook(home, slow, FLEET_HOOK_TIMEOUT=REAL_FLEET_LIMIT, **env)
    assert res.returncode == 0 and res.stdout.strip() == "fleet ready"
    assert calls.read_text().splitlines() == ["hook 0"]


# A loaded worker can take longer than the cut-off just to start the fake `fleet`. Every test that counts
# the calls the script makes must hold whether the fake gets to its first line before the cut-off or not.
COUNTING_TESTS = {"warm-up once": test_slow_status_warms_up_in_the_background_once,
                  "refresh off": test_hook_refresh_off_starts_nothing}


@pytest.mark.parametrize("start", [0.0, 2 * SLOW_LIMIT], ids=["starts at once", "starts after the cut-off"])
@pytest.mark.parametrize("name", COUNTING_TESTS)
def test_call_counting_hook_tests_hold_when_fleet_is_slow_to_start(home, tmp_path, monkeypatch, name, start):
    import test_status
    plain = test_status._fake_fleet
    monkeypatch.setattr(test_status, "_fake_fleet", lambda path, body: plain(path, f"sleep {start}; " + body))
    COUNTING_TESTS[name](home, tmp_path)


# ---------- the main Mac and the lane figure ----------

def test_status_names_the_main_mac_and_the_lane_figure(home, monkeypatch, capsys):
    monkeypatch.setenv("FLEET_TEST_LOAD", "9.6/8")
    write_state(home / "state", [up("a", 1, cpus=8, lanes_capacity=6), up("b", 3, cpus=8, lanes_capacity=6)])
    s = status.summary()
    assert s["main_mac"]["safe"] is True and s["main_mac"]["load1"] == 9.6
    assert s["lanes_for_new_caller"] == {"free": 8, "share": 8, "runs": 0}
    assert status.run(brief_only=True, refresh=False) == 0
    out = capsys.readouterr().out
    assert "this Mac: load 9.6 on 8 cores (1.2 per core, limit 1.5): safe to start another local driver or stack: yes" in out
    assert "a new caller may take 8 of 8 free lanes (fair share beside 0 runs)" in out


def test_lane_figure_counts_threads_as_placement_does(home):
    write_state(home / "state", [up("a", 0, cpus=2, lanes_capacity=6)])
    assert status.summary()["lanes_for_new_caller"]["free"] == 2


def test_lane_figure_is_zero_on_a_full_fleet(home):
    write_state(home / "state", [up("a", 6), up("b", 6)])
    assert status.summary()["lanes_for_new_caller"] == {"free": 0, "share": 0, "runs": 0}


def test_share_is_max_min_beside_counted_runs(home, monkeypatch):
    from fleet_lib import fairshare
    monkeypatch.setattr(config, "TEST_RUNS", home / "state" / "test-runs")
    write_state(home / "state", [up("a", 0, cpus=16, lanes_capacity=6), up("b", 0, cpus=16, lanes_capacity=6)])
    fairshare.write("r1", "waiting", shards=100)
    f = status.summary()["lanes_for_new_caller"]
    assert (f["free"], f["runs"], f["share"]) == (12, 1, 6)
    assert fairshare.newcomer_share([], 0) == (0, 0)


def test_can_start_exit_codes(home, monkeypatch, capsys):
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")
    assert status.run(can_start_only=True) == 1
    assert "no: load 14.0 is over 12.0" in capsys.readouterr().out
    monkeypatch.setenv("FLEET_TEST_LOAD", "12.0/8")
    assert status.run(can_start_only=True) == 0
    monkeypatch.setenv("FLEET_TEST_LOAD", "garbage")
    assert status.run(can_start_only=True) == 2
    assert "unreadable" in capsys.readouterr().out


def test_can_start_counts_a_local_run_started_just_now(home, monkeypatch):
    from fleet_lib import local
    monkeypatch.setenv("FLEET_TEST_LOAD", "10.0/8")
    assert status.run(can_start_only=True) == 0
    local.record_local_run(3, pid=os.getppid())
    assert status.run(can_start_only=True) == 1
