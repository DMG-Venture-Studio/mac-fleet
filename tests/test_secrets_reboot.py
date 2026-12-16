"""Secrets for lanes without the login Keychain (#4) and the unattended-reboot verdict (#5)."""

import json
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleet_lib import config, doctor, lanes, mesh, probe, remote
from fleet_lib import specs as sp
from fleet_lib.place import Needs, place

ROOT = Path(__file__).resolve().parent.parent
needs_tmux = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")
VALUE = "s3cr3t-value-never-logged"


def view(name="i9a", **kw):
    v = {
        "name": name, "provisioned": True, "reachable": True, "lane_runner": True, "arch": "x86_64",
        "on_ac": True, "docker": True, "tools": {"claude": True}, "lanes_capacity": 14,
        "lanes_running": 2, "mem_total_gb": 64, "mem_free_pct": 60, "load1": 1.0, "cpus": 16,
        "cpu_speed_limit": 100, "repos": [], "link": {"class": "lan", "ms": 1.0},
    }
    v.update(kw)
    return v


def cfg_with(**secrets):
    cfg = config.load()
    cfg.secrets = config.load_secrets(secrets)
    return cfg


# ---------- config and needs ----------

def test_secrets_config_and_needs_validation():
    s = config.load_secrets({"provider": "doppler", "project": "prove-land", "config": "ci", "names": ["A", "A", "B_2"]})
    assert s.provider == "doppler" and s.names == ["A", "B_2"]
    assert config.load().secrets.provider == ""  # default: ~/.fleet/secrets.env only
    for bad in ({"provider": "keychain"}, {"names": ["NOT-A-NAME"]}, {"project": "x; rm -rf ~"}):
        with pytest.raises(ValueError):
            config.load_secrets(bad)
    assert Needs.from_dict({"secrets": ["OPENAI_API_KEY"]}).secrets == ["OPENAI_API_KEY"]
    with pytest.raises(ValueError):
        Needs.from_dict({"secrets": ["$(whoami)"]})


# ---------- probe ----------

def test_parse_probe_reads_secret_names_and_sources_only():
    text = ("arch=x86_64\ncpus=16\nmem_bytes=68719476736\nsecrets_file_mode=600\nsecrets_provider=ok\n"
            "secret_GH_TOKEN=env\nsecret_DB_URL=doppler\nsecret_MAPBOX=\n")
    p = probe.parse_probe(text, [], cfg_with(provider="doppler"))
    assert p["secrets"] == {"GH_TOKEN": "env", "DB_URL": "doppler", "MAPBOX": ""}
    assert p["secrets_provider"] == "ok" and p["secrets_via"] == "Doppler" and p["secrets_file_mode"] == "600"
    assert "secrets" not in probe.parse_probe("arch=arm64\n", [])  # older probes: nothing claimed


def _fake_doppler(bin_dir: Path, names=("DB_URL",), fail=False) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    listing = json.dumps({n: {} for n in names}, indent=2)
    script = bin_dir / "doppler"
    list_secrets = "exit 1" if fail else "cat <<'J'\n" + listing + "\nJ"
    script.write_text(f"""#!/bin/bash
echo "$@" >> "{bin_dir}/doppler.args"
if [ "$1" = secrets ]; then {list_secrets}
fi
if [ "$1" = run ]; then
  while [ $# -gt 0 ] && [ "$1" != -- ]; do shift; done; shift
  export DB_URL={VALUE}
  exec "$@"
fi
""")
    script.chmod(0o755)
    return script


def _run_secrets_probe(tmp_path, cfg, names, env_lines="", doppler=None):
    home = tmp_path / "home"
    (home / ".fleet").mkdir(parents=True, exist_ok=True)
    if env_lines:
        f = home / ".fleet" / "secrets.env"
        f.write_text(env_lines)
        f.chmod(0o600)
    path = f"{doppler}:/usr/bin:/bin" if doppler else "/usr/bin:/bin"
    res = subprocess.run(["sh", "-s"], input=probe.secrets_script(cfg, names), capture_output=True, text=True,
                         env={"HOME": str(home), "PATH": path})
    assert res.returncode == 0, res.stderr
    return res.stdout


def test_secrets_probe_script_reports_names_never_values(tmp_path):
    cfg = cfg_with(provider="doppler")
    fake = tmp_path / "dbin"
    _fake_doppler(fake, names=("DB_URL", "OTHER"))
    out = _run_secrets_probe(tmp_path, cfg, ["GH_TOKEN", "DB_URL", "MAPBOX"], f"export GH_TOKEN={VALUE}\n", fake)
    assert VALUE not in out
    p = probe.parse_probe(out, [], cfg)
    assert p["secrets"] == {"GH_TOKEN": "env", "DB_URL": "doppler", "MAPBOX": ""}
    assert p["secrets_provider"] == "ok" and p["secrets_file_mode"] == "600"
    assert "secrets --only-names --json" in (fake / "doppler.args").read_text()


def test_secrets_probe_without_doppler_or_token(tmp_path):
    cfg = cfg_with(provider="doppler", project="pl", config="ci")
    out = _run_secrets_probe(tmp_path, cfg, ["DB_URL"])
    assert "secrets_provider=missing" in out and "secret_DB_URL=\n" in out
    fake = tmp_path / "dbin"
    _fake_doppler(fake, fail=True)
    out = _run_secrets_probe(tmp_path / "b", cfg, ["DB_URL"], doppler=fake)
    assert "secrets_provider=failed" in out
    assert "--project pl --config ci" in (fake / "doppler.args").read_text()
    assert probe.secrets_script(cfg, []) == ""  # nothing asked, nothing added to the probe


# ---------- placement ----------

def test_place_rejects_worker_missing_a_secret_and_says_which():
    views = [view("i9a", secrets={"DB_URL": "", "GH_TOKEN": "env"}, secrets_via="Doppler"),
             view("i9b", secrets={"DB_URL": "doppler", "GH_TOKEN": "env"}),
             view("old")]  # probed before the job named any secrets
    d = place(Needs(secrets=["DB_URL", "GH_TOKEN"]), views)
    assert d.host == "i9b"
    assert "DB_URL" in d.rejected["i9a"] and "GH_TOKEN" not in d.rejected["i9a"] and "Doppler" in d.rejected["i9a"]
    assert "not checked by the last probe" in d.rejected["old"]
    assert place(Needs(), views).host  # jobs without secrets don't care


def test_cached_probe_is_refreshed_when_it_never_checked_a_needed_secret(monkeypatch):
    from fleet_lib import cli
    calls = []
    monkeypatch.setattr(probe, "cached", lambda cfg: [view("i9a", secrets={})])
    monkeypatch.setattr(probe, "probe_all", lambda cfg, secrets=None, **kw: calls.append(secrets) or [view("i9a", secrets={"X": "env"})])
    views, _ = cli._views(config.load(), False, ["X"])
    assert calls == [["X"]] and views[0]["secrets"] == {"X": "env"}
    calls.clear()
    cli._views(config.load(), False, [])
    assert calls == []


# ---------- doctor ----------

def test_doctor_warns_per_job_and_worker(monkeypatch):
    monkeypatch.setattr(doctor.queue, "all_proposals", lambda states=None: [
        {"id": "q1", "job": {"title": "pipeline suite", "needs": {"secrets": ["DB_URL"]}}}])
    cfg = cfg_with(provider="doppler", names=["GH_TOKEN"])
    views = [view("i9a", secrets={"DB_URL": "", "GH_TOKEN": "env"}, secrets_provider="failed", secrets_file_mode="644"),
             view("i9b", secrets={"DB_URL": "doppler", "GH_TOKEN": "env"}, secrets_provider="ok", secrets_file_mode="600"),
             view("down", reachable=False)]
    jobs = [{"command": "make check", "_path": "jobs/check.toml", "needs": {"secrets": ["MAPBOX"]}}]
    found = doctor.check_secrets(cfg, views, jobs)
    by = {(f.check, f.host, f.detail.split(" needs")[0]) for f in found}
    assert ("secret not readable over SSH", "i9a", "queued job q1 (pipeline suite)") in by
    assert ("secret not checked", "i9a", "job jobs/check.toml") in by
    assert ("secrets file mode", "i9a", "~/.fleet/secrets.env is mode 644; other users can read it") in by
    assert ("secrets provider", "i9a", "doppler couldn't list secret names over SSH (no DOPPLER_TOKEN, or the token can't read this project/config)") in by
    assert not [f for f in found if f.host == "i9b" and f.severity == "warn"]
    assert not [f for f in found if f.host == "down"]
    miss = next(f for f in found if f.check == "secret not readable over SSH")
    assert "Keychain" in miss.fix and "secrets.env" in miss.fix


# ---------- unattended reboot ----------

REBOOT_OK = ("filevault=FileVault is Off.\nauthrestart=true\nautologin=\nautorestart=1\nlaptop=0\n"
             "ts_daemon=org.macports.tailscale\nts_daemon_running=1\nts_app=0\n")
REBOOT_FV = ("filevault=FileVault is On.\nauthrestart=true\nautologin=\nautorestart=1\nlaptop=0\n"
             "ts_daemon=\nts_daemon_running=0\nts_app=1\n")


def test_reboot_verdicts():
    ok = sp.reboot_verdict(sp.parse_reboot(REBOOT_OK), "fleet-i9a")
    assert ok == {"unattended": True, "reasons": [], "fixes": [], "notes": []}
    assert sp.reboot_verdict(sp.parse_reboot(REBOOT_OK), docker=True)["notes"]  # OrbStack waits for a login

    fv = sp.reboot_verdict(sp.parse_reboot(REBOOT_FV), "fleet-i9b")
    assert not fv["unattended"]
    assert any("FileVault is on" in r for r in fv["reasons"]) and any("only as the app" in r for r in fv["reasons"])
    assert any("ssh -t fleet-i9b sudo fdesetup authrestart" in f for f in fv["fixes"])

    no_auth = sp.parse_reboot(REBOOT_FV.replace("authrestart=true", "authrestart=false"))
    assert any("doesn't support" in f for f in sp.reboot_verdict(no_auth)["fixes"])

    stopped = sp.parse_reboot(REBOOT_OK.replace("ts_daemon_running=1", "ts_daemon_running=0").replace("autorestart=1", "autorestart=0"))
    v = sp.reboot_verdict(stopped)
    assert not v["unattended"] and any("isn't running" in r for r in v["reasons"])
    assert not any("autorestart" in r for r in v["reasons"]) and any("autorestart" in n for n in v["notes"])
    power = sp.reboot_verdict(sp.parse_reboot(REBOOT_OK.replace("autorestart=1", "autorestart=0")))
    assert power["unattended"] and any("power cut" in n for n in power["notes"])  # a note, not a "no"
    laptop = sp.parse_reboot(REBOOT_OK.replace("laptop=0", "laptop=1").replace("autorestart=1", "autorestart="))
    assert sp.reboot_verdict(laptop)["unattended"]
    assert not sp.reboot_verdict(sp.parse_reboot("ts_daemon=x\nts_daemon_running=1\n"))["unattended"]  # unreadable FileVault


def test_reboot_script_runs_without_sudo():
    res = subprocess.run(["sh", "-s"], input=sp.REBOOT_SCRIPT, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0
    r = sp.parse_reboot(res.stdout)
    assert set(r) >= {"filevault", "authrestart", "autologin", "autorestart", "ts_daemon", "ts_app"}


def test_doctor_gives_each_worker_a_reboot_verdict(monkeypatch):
    canned = {"i9a": REBOOT_OK, "i9b": REBOOT_FV}
    monkeypatch.setattr(remote, "run_script", lambda host, script, timeout=20: SimpleNamespace(
        returncode=0 if host in canned else 255, stdout=canned.get(host, "").encode()))
    found = doctor.check_reboot(config.load(), [view("i9a"), view("i9b", hostname="fleet-i9b"), view("gone"),
                                                 view("off", reachable=False)])
    by = {f.host: f for f in found}
    assert by["i9a"].severity == "info" and "unattended after reboot: yes" in by["i9a"].detail
    assert by["i9b"].severity == "warn" and "unattended after reboot: no" in by["i9b"].detail
    assert "fdesetup authrestart" in by["i9b"].fix
    assert "Couldn't read" in by["gone"].detail and "off" not in by


# ---------- lanes end to end with secrets (local transport, real runner) ----------

@pytest.fixture
def worker(tmp_path, monkeypatch):
    hosts = tmp_path / "hosts"
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(hosts))
    monkeypatch.setenv("FLEET_NO_WATCH", "1")
    monkeypatch.setenv("FLEET_NOTIFY", "0")
    for d in (config.LANES, config.HOSTS):
        shutil.rmtree(d, ignore_errors=True)
    fleet = hosts / "w1" / ".fleet"
    (fleet / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "worker" / "lane", fleet / "bin" / "lane")
    (fleet / "env").write_text(f'PATH="{fleet / "bin"}:$PATH"; export PATH\n')
    for profile in (".zprofile", ".bash_profile"):  # zsh on macOS, bash on Linux CI: lanes run a login shell
        (hosts / "w1" / profile).write_text('. "$HOME/.fleet/env"\n')
    (fleet / "secrets.env").write_text(f"export GH_TOKEN={VALUE}\n")
    (fleet / "secrets.env").chmod(0o600)
    before = mesh.load_known()
    mesh.save_known({"w1": {"hostname": "fleet-w1", "ip": "100.64.0.21", "user": "me"}})
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    (repo / "a.txt").write_text("base\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    yield SimpleNamespace(repo=repo, fleet=fleet)
    subprocess.run(["tmux", "kill-server"], capture_output=True)
    mesh.save_known(before)


def _wait(cfg, lane_id, states, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        lanes.reconcile(cfg)
        lease = lanes.get(lane_id)
        if lease["state"] in states:
            return lease
        time.sleep(0.3)
    raise AssertionError(f"lane {lane_id} stuck in {lanes.get(lane_id)['state']}")


def _no_value_anywhere(fleet: Path):
    for root in (config.STATE, fleet / "lanes"):
        for p in root.rglob("*"):
            if p.is_file() and p.name != "secrets.env":
                assert VALUE.encode() not in p.read_bytes(), p


# The command must not contain the value either (it's stored in the lease), so it checks the length.
CHECK = '[ ${{#GH_TOKEN}} -eq {n} ] && echo has-gh; [ ${{#DB_URL}} -eq {n} ] && echo has-db; true'.format(n=len(VALUE))


@needs_tmux
def test_lane_gets_env_and_doppler_secrets(worker):
    cfg = cfg_with(provider="doppler")
    _fake_doppler(worker.fleet / "bin")
    job = {"repo": str(worker.repo), "command": CHECK, "needs": {"secrets": ["GH_TOKEN", "DB_URL"]}}
    lanes.dispatch(cfg, job, "w1", "", "s1")
    lease = _wait(cfg, "s1", {"done", "failed"})
    log = lanes.lane_log("s1")
    assert lease["state"] == "done", log
    assert "has-gh" in log and "has-db" in log and "reading DB_URL from Doppler" in log
    args = (worker.fleet / "bin" / "doppler.args").read_text()
    assert "run --no-fallback --only-secrets DB_URL" in args and "GH_TOKEN" not in args  # env-provided names stay local
    assert lease["needs"]["secrets"] == ["GH_TOKEN", "DB_URL"]
    payload = worker.fleet / "lanes" / "s1" / "payload"
    assert (payload / "secrets").read_text() == "GH_TOKEN\nDB_URL\n"
    _no_value_anywhere(worker.fleet)


@needs_tmux
def test_lane_fails_fast_naming_a_missing_secret(worker):
    cfg = config.load()
    job = {"repo": str(worker.repo), "command": "echo should-not-run", "needs": {"secrets": ["GH_TOKEN", "NOPE"]}}
    lanes.dispatch(cfg, job, "w1", "", "s2")
    lease = _wait(cfg, "s2", {"done", "failed"})
    log = lanes.lane_log("s2")
    assert lease["state"] == "failed" and lease["rc"] == "78"
    assert "can't provide secret(s) NOPE" in log and "should-not-run" not in log and "GH_TOKEN" not in log
    _no_value_anywhere(worker.fleet)


def test_dispatch_rejects_bad_secret_names(worker):
    with pytest.raises(lanes.LaneError):
        lanes.dispatch(config.load(), {"repo": str(worker.repo), "command": "true", "needs": {"secrets": ["A B"]}}, "w1", "", "s3")


def test_container_lane_passes_secret_names_not_values():
    cmd = lanes.container_command("make check", "python:3.12-slim", ["GH_TOKEN", "DB_URL"])
    assert " -e GH_TOKEN -e DB_URL" in cmd and "GH_TOKEN=" not in cmd and "DB_URL=" not in cmd
    job = {"command": "make check", "needs": {"image": "python:3.12-slim", "secrets": ["GH_TOKEN"]}}
    assert "-e GH_TOKEN" in lanes.lane_command(job, ["GH_TOKEN"])
    assert "-e GH_TOKEN" not in lanes.lane_command(job)
    with pytest.raises(ValueError):
        lanes.container_command("true", "alpine", ["BAD NAME"])


def test_agent_job_with_secrets(tmp_path):
    (tmp_path / "b.md").write_text("fix it")
    (tmp_path / "job.toml").write_text(
        'title = "t"\nbrief = "b.md"\n[agent]\npermission_mode = "acceptEdits"\n'
        '[needs]\nsecrets = ["CLAUDE_CODE_OAUTH_TOKEN"]\n')
    job = lanes.load_job(tmp_path / "job.toml")
    n = Needs.from_dict(job["needs"])
    assert n.secrets == ["CLAUDE_CODE_OAUTH_TOKEN"] and "claude" in n.tools
    views = [view("i9a", secrets={"CLAUDE_CODE_OAUTH_TOKEN": ""}), view("i9b", secrets={"CLAUDE_CODE_OAUTH_TOKEN": "env"})]
    assert place(n, views).host == "i9b"


def test_agent_auth_fix_points_to_secrets_env():
    assert "~/.fleet/secrets.env" in doctor.AGENT_AUTH_FIX and "CLAUDE_CODE_OAUTH_TOKEN" in doctor.AGENT_AUTH_FIX
