"""Per-repo worker setup (.fleet/worker-setup.sh via `fleet up`) and the doctor's version pin check."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fleet_lib import cli, config, doctor, mesh, pins
from fleet_lib import worker_setup as ws

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "tailscale_status.json"

SETUP = """#!/bin/sh
set -e
echo "repo=$FLEET_REPO machine=$FLEET_MACHINE sha=$FLEET_REPO_SHA"
echo "dir=$FLEET_SETUP_DIR git=$FLEET_REPO_GIT"
echo "secret=${SECRET_TOKEN:-unset} home=$HOME"
echo "stdin=$(cat 2>/dev/null | wc -c | tr -d ' ')"
[ -f "$FLEET_SETUP_DIR/done" ] && echo "already set up" || { touch "$FLEET_SETUP_DIR/done"; echo "first run"; }
exit "${FAIL_WITH:-0}"
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


def _repo(tmp_path: Path, name: str = "app", files: dict | None = None) -> Path:
    r = tmp_path / name
    (r / ".fleet").mkdir(parents=True)
    for rel, text in (files or {ws.SCRIPT: SETUP}).items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(text)
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "init")
    return r


def _cfg(**repos) -> config.Config:
    cfg = config.load()
    cfg.repos = repos
    return cfg


# ---------- reading the script ----------

def test_config_lists_setup_repos_and_ships_only_what_is_committed(tmp_path):
    r = _repo(tmp_path)
    cfg = _cfg(app={"path": str(r), "setup": True}, web={"max_lanes": 2}, data={"path": "~/nope"})
    assert [x.name for x in ws.configured(cfg)] == ["app", "data"]  # web has neither path nor setup
    [repo] = ws.setup_repos(cfg)
    (r / ws.SCRIPT).write_text("echo uncommitted edit\n")
    sha, text = ws.read_script(repo)
    assert text == SETUP and len(sha) == 40


@pytest.mark.parametrize("case,match", [
    ("no path", "no path"),
    ("missing dir", "doesn't exist"),
    ("uncommitted", "isn't committed at HEAD .it exists but is uncommitted"),
    ("sudo", "calls sudo .line 3"),
])
def test_read_script_says_what_to_do(tmp_path, case, match):
    if case == "no path":
        repo = ws.Repo("app", None, True)
    elif case == "missing dir":
        repo = ws.Repo("app", tmp_path / "gone", True, "~/gone")
    elif case == "uncommitted":
        r = _repo(tmp_path, files={"README": "x"})
        (r / ws.SCRIPT).write_text(SETUP)
        repo = ws.Repo("app", r, True)
    else:
        r = _repo(tmp_path, files={ws.SCRIPT: "#!/bin/sh\n# sudo is fine in a comment\nif true; then sudo port install gdal; fi\n"})
        repo = ws.Repo("app", r, True)
    with pytest.raises(ws.SetupError, match=match):
        ws.read_script(repo)


def test_sudo_detection_ignores_words_that_only_contain_it():
    assert ws.sudo_lines("echo pseudo\necho 'no sudo here' # sudo\nx && sudo -n true\n$(sudo id)\n") == [3, 4]


# ---------- running it on a worker ----------

def test_setup_runs_with_a_clean_env_and_reports_its_exit_code(tmp_path, monkeypatch):
    home = tmp_path / "home"
    d = Path(ws.remote_dir(str(home), "app"))
    d.mkdir(parents=True)
    (d / "worker-setup.sh").write_text(SETUP)
    (d / "worker-setup.sh").chmod(0o700)
    monkeypatch.delenv("ZDOTDIR", raising=False)
    cmd = ws.run_command(str(home), "me", "app", "i9b", "abc1234def")
    env = {**os.environ, "SECRET_TOKEN": "hunter2", "HOME": str(home)}

    first = subprocess.run(["sh", "-c", cmd], input="typed\n", env=env, capture_output=True, text=True)
    assert first.returncode == 0
    rc, out = ws.parse_result(first.stdout)
    assert rc == 0, out
    assert "repo=app machine=i9b sha=abc1234def" in out
    assert f"dir={d} git={home}/.fleet/repos/app.git" in out
    assert "secret=unset" in out and f"home={home}" in out and "stdin=0" in out and "first run" in out

    again = subprocess.run(["sh", "-c", cmd], env={**env, "FAIL_WITH": "3"}, capture_output=True, text=True)
    rc, out = ws.parse_result(again.stdout)
    assert rc == 0 and "already set up" in out  # FAIL_WITH didn't leak in either: the env is clean
    (d / "worker-setup.sh").write_text("#!/bin/sh\necho broke >&2\nexit 3\n")
    bad = subprocess.run(["sh", "-c", cmd], env=env, capture_output=True, text=True)
    assert bad.returncode == 0 and ws.parse_result(bad.stdout) == (3, "broke")
    assert (d / "last.rc").read_text().startswith("3 abc1234def ")


def test_missing_setup_dir_still_reports(tmp_path):
    res = subprocess.run(["sh", "-c", ws.run_command(str(tmp_path / "nohome"), "me", "app", "i9b", "abc")],
                         capture_output=True, text=True)
    assert ws.parse_result(res.stdout)[0] == 127


def test_fleet_up_report_and_doctor_show_setup_results(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(tmp_path / "hosts"))
    ok = ws.record("app", "a" * 40, "installed uv 0.12.0\n\n__fleet_setup_rc=0\n", "i9b")
    bad = ws.record("data", "b" * 40, "fetching\nerror: GDAL not found\n\n__fleet_setup_rc=2\n", "i9b")
    assert Path(bad["log"]).read_text() == "fetching\nerror: GDAL not found\n"
    skipped = {"repo": "web", "sha": "", "rc": None, "ok": False, "error": "web: .fleet/worker-setup.sh isn't committed", "output": []}
    config.HOSTS.mkdir(parents=True, exist_ok=True)
    (config.HOSTS / "i9b.json").write_text(json.dumps({
        "name": "i9b", "hostname": "fleet-i9b", "specs": {"cpu": "i9", "cores": 8, "threads": 16, "ram_gb": 64, "macos": "26.1",
                                                        "laptop": False},
        "profile": {"role": "worker", "lanes": 14, "casks": [], "warnings": [], "manual": [], "setup": [ok, bad, skipped]}}))
    try:
        cli.print_table()
        text = capsys.readouterr().out
        assert "setup app @aaaaaaa: ok\n      installed uv 0.12.0" in text
        assert "setup data @bbbbbbb: FAILED (exit 2)" in text and "error: GDAL not found" in text and bad["log"] in text
        assert "setup web @: not run: web: .fleet/worker-setup.sh isn't committed" in text

        found = [f for f in doctor.check_hosts(config.load(), [{"name": "i9b", "provisioned": True, "reachable": True,
                                                                  "lane_runner": True}], 0) if f.check == "worker setup"]
        assert len(found) == 2 and "data's .fleet/worker-setup.sh failed (exit 2): error: GDAL not found" in found[0].detail
        assert "fleet up --only i9b" in found[0].fix and "not run" in found[1].detail
    finally:
        (config.HOSTS / "i9b.json").unlink()


def _fakebin(tmp_path: Path) -> Path:
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    port = b / "port"
    port.write_text('#!/bin/sh\n[ "$1 $2" = "-q installed" ] && echo "  $3 @1.0_0 (active)"\nexit 0\n')
    port.chmod(0o755)
    sudo = b / "sudo"
    sudo.write_text("#!/bin/sh\nexit 1\n")
    sudo.chmod(0o755)
    return b


def test_fleet_up_plans_the_setup_ops(tmp_path):
    r = _repo(tmp_path)
    toml = tmp_path / "fleet.toml"
    toml.write_text((ROOT / "fleet.toml").read_text().replace('package_manager = "auto"', 'package_manager = "macports"')
                    + f'\n[repos.app]\npath = "{r}"\nsetup = true\n\n[repos.data]\npath = "{tmp_path}/missing"\nsetup = true\n')
    env = {**os.environ, "FLEET_TAILSCALE_JSON": str(FIXTURE), "FLEET_SSH_DIR": os.environ["FLEET_STATE"] + "/ssh",
           "FLEET_CONFIG": str(toml), "PATH": f"{_fakebin(tmp_path)}:/usr/bin:/bin"}
    before = mesh.load_known()
    try:
        plan = subprocess.run([sys.executable, "-m", "fleet_lib", "up", "--plan"], cwd=ROOT, env=env, capture_output=True, text=True)
    finally:
        mesh.save_known(before)
    assert plan.returncode == 0, plan.stdout + plan.stderr
    sha = subprocess.run(["git", "-C", str(r), "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert f"app              @{sha}  from {r}" in plan.stdout and "data             skipped:" in plan.stdout
    dep = subprocess.run(
        [sys.executable, "-m", "pyinfra", "--dry", "@local", "deploy.py",
         "--data", "fleet_name=i9a", "--data", "fleet_hostname=fleet-i9a", "--data", "ssh_hostname=100.64.0.11"],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    out = dep.stdout + dep.stderr
    assert dep.returncode == 0, out
    assert f"Setup script for app @{sha}" in out and "Worker setup for app" in out
    assert "Worker setup for data" not in out


# ---------- version pins ----------

PYPROJECT = '[project]\nname = "x"\n[tool.uv]\nrequired-version = "==0.12.0"\n'


def test_read_pins_from_every_source(tmp_path):
    r = _repo(tmp_path, files={"pyproject.toml": PYPROJECT, ".tool-versions": "nodejs 26.5.0\npython 3.12.1 # comment\nawscli latest\n",
                               ".nvmrc": "v26.5.0\n", "package.json": json.dumps({"engines": {"node": ">=26 <27"}})})
    (r / ".node-version").write_text("25\n")  # uncommitted: ignored
    got = [(p.tool, p.spec, p.kind, p.source) for p in pins.read_pins(r)]
    assert got == [
        ("uv", "==0.12.0", "pep440", "pyproject.toml [tool.uv] required-version"),
        ("node", "26.5.0", "prefix", ".tool-versions (nodejs)"),
        ("python3", "3.12.1", "prefix", ".tool-versions (python)"),
        ("node", "v26.5.0", "prefix", ".nvmrc"),
        ("node", ">=26 <27", "semver", "package.json engines.node"),
    ]


@pytest.mark.parametrize("version,kind,spec,ok", [
    ("uv 0.13.10 (Homebrew 2026-11-02)", "pep440", "==0.12.0", False),
    ("uv 0.12.0", "pep440", "==0.12.0", True),
    ("uv 0.12.0", "pep440", "0.12.0", True),
    ("uv 0.12.7", "pep440", ">=0.12,<0.13", True),
    ("uv 0.13.0", "pep440", "~=0.12.0", False),
    ("uv 0.12.9", "pep440", "==0.12.*", True),
    ("v26.5.0", "prefix", "26.5.0", True),
    ("v26.4.1", "prefix", "26", True),
    ("v26.4.1", "prefix", "26.5.0", False),
    ("Python 3.12.1", "prefix", "3.12", True),
    ("v26.5.0", "semver", "^26.1.0", True),
    ("v27.0.0", "semver", "^26.1.0", False),
    ("v0.3.1", "semver", "^0.2.0", False),
    ("v26.5.0", "semver", "~26.5.0", True),
    ("v26.6.0", "semver", "~26.5.0", False),
    ("v20.1.0", "semver", ">= 18 < 20", False),
    ("v26.5.0", "semver", "18.x || 26.x", True),
    ("v22.0.0", "semver", "20 - 22", True),
    ("v21.0.0", "semver", ">20", True),
    ("v26.5.0", "semver", "lts/iron", None),
    ("no version here", "prefix", "1", None),
])
def test_satisfies(version, kind, spec, ok):
    assert pins.satisfies(version, pins.Pin("t", spec, kind, "")) is ok


def _tool(path: Path, version: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho '{version}'\n")
    path.chmod(0o755)


def test_doctor_reports_the_binary_that_wins_in_each_shell(tmp_path, monkeypatch):
    """i9b on 2026-12-15: SSH commands found MacPorts' uv 0.13.10; the pinned 0.12.0 was in ~/.local/bin."""
    r = _repo(tmp_path, files={"pyproject.toml": PYPROJECT, ".nvmrc": "26.5.0\n", ".tool-versions": "zig 0.13.0\n"})
    hosts = tmp_path / "hosts"
    home = hosts / "i9b"
    ports = tmp_path / "opt-local-bin"
    _tool(ports / "uv", "uv 0.13.10")
    _tool(ports / "node", "v26.5.0")
    _tool(home / ".local" / "bin" / "uv", "uv 0.12.0 (abc 2026-10-01)")
    # Lanes run zsh -l, which also reads ~/.zprofile; the fix was made there, so lanes get the right uv.
    # (bash -l stands in for zsh -l where there's no zsh, as on Linux CI; it reads ~/.bash_profile instead.)
    for profile in (".zprofile", ".bash_profile"):
        (home / profile).write_text(f'export PATH="$HOME/.local/bin:{ports}:/usr/bin:/bin"\n')
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(hosts))
    monkeypatch.setenv("PATH", f"{ports}:{home}/.local/bin:/usr/bin:/bin")
    monkeypatch.delenv("ZDOTDIR", raising=False)

    cfg = _cfg(app={"path": str(r)}, gone={"path": str(tmp_path / "gone")})
    found = doctor.check_pins(cfg, [{"name": "i9b", "reachable": True}, {"name": "down", "reachable": False}])
    by = {(f.check, f.detail.split(" pins ")[-1].split(" (")[0] if f.check == "version pins" else f.check): f for f in found}

    uv = by[("version pins", "uv ==0.12.0")]
    assert uv.severity == "warn" and uv.host == "i9b"
    assert f"over SSH {ports}/uv (0.13.10) wins" in uv.detail and f"{home}/.local/bin/uv (0.12.0)" in uv.detail
    assert uv.fix.startswith(f"Put {home}/.local/bin ahead of {ports} on PATH in ~/.zshenv")
    assert "in lanes" not in uv.detail  # the lane shell resolves the pinned copy
    assert ("version pins", "node 26.5.0") not in by  # node matches in both shells
    py = by[("version pins", "zig 0.13.0")]
    assert "over SSH and in lanes there is no zig on PATH" in py.detail and ws.SCRIPT in py.fix
    assert by[("repo path", "repo path")].area == "driver"
    assert all(f.host != "down" for f in found)


def test_doctor_pins_quiet_without_configured_repos():
    assert doctor.check_pins(_cfg(web={"max_lanes": 3}), [{"name": "i9b", "reachable": True}]) == []


def test_setup_timeout_is_configurable_and_reported(tmp_path):
    r = _repo(tmp_path)
    [repo] = ws.setup_repos(_cfg(app={"path": str(r), "setup": True, "setup_timeout": 30}))
    assert repo.setup_timeout == 30 and ws.read_script(repo)
    assert ws.setup_repos(_cfg(app={"path": str(r), "setup": True}))[0].setup_timeout == ws.DEFAULT_TIMEOUT == 600
    for bad in (0, -5, "10m", True):
        with pytest.raises(ws.SetupError, match="setup_timeout"):
            ws.read_script(ws.setup_repos(_cfg(app={"path": str(r), "setup": True, "setup_timeout": bad}))[0])
    rec = ws.record("app", "c" * 40, "", "i9b", timeout=30)  # pyinfra keeps no output when the call times out
    assert rec["ok"] is False and rec["rc"] is None
    assert "no exit code within 30 s (timed out" in ws.summary_lines(rec)[0] and "setup_timeout" in ws.summary_lines(rec)[0]
