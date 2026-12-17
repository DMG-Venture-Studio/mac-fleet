import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from fleet_lib import config, discover, mesh
from fleet_lib import specs as sp

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "tailscale_status.json"

I9_SPECS = """\
arch=x86_64
model=MacBookPro16,1
cpu=Intel(R) Core(TM) i9-9980HK CPU @ 2.40GHz
cores=8
threads=16
mem_bytes=68719476736
macos=26.2
disk_free_kb=262144000
laptop=1
filevault=FileVault is On.
user=alex
home=/Users/alex
has_brew=1
has_docker=0
"""

M1_MINI_SPECS = """\
arch=arm64
model=Macmini9,1
cpu=Apple M1
cores=8
threads=8
mem_bytes=17179869184
macos=26.2
disk_free_kb=104857600
laptop=0
filevault=FileVault is Off.
user=alex
home=/Users/alex
has_brew=1
has_docker=1
"""


@pytest.fixture
def cfg():
    return config.load()


def test_discovery_keeps_only_macos_fleet_peers(cfg):
    peers, notes = discover.fleet_peers(json.loads(FIXTURE.read_text()), cfg.prefix)
    assert [(p.name, p.ip, p.online) for p in peers] == [
        ("i9a", "100.64.0.11", True),
        ("i9b", "100.64.0.12", False),
    ]
    assert any("fleet-pi" in n and "linux" in n for n in notes)


def test_parse_i9():
    s = sp.parse(I9_SPECS)
    assert (s.ram_gb, s.cores, s.threads, s.laptop, s.filevault) == (64, 8, 16, True, True)
    assert s.cpu == "Intel Core i9-9980HK @ 2.40GHz"
    assert s.disk_free_gb == 250


def test_profile_i9_laptop_worker(cfg):
    p = sp.build_profile("i9a", sp.parse(I9_SPECS), cfg)
    assert p.role == "worker"
    assert p.lanes == (64 - 8) // 4 == 14
    assert p.casks == ["orbstack", "aldente"]
    assert p.pmset.startswith("-c ")
    assert p.x86 is True
    assert any("FileVault" in w for w in p.warnings)
    assert any("AlDente" in m for m in p.manual)


def test_profile_override_infra_on_desktop(cfg):
    cfg.machines["mini"] = {"role": "infra", "brew": ["postgresql@17"]}  # old key still read
    p = sp.build_profile("mini", sp.parse(M1_MINI_SPECS), cfg)
    assert p.role == "infra" and p.lanes == 0
    assert "aldente" not in p.casks
    assert "autorestart 1" in p.pmset and p.pmset.startswith("-a ")
    assert p.packages[-1] == "postgresql@17"
    assert not p.warnings


def test_low_ram_worker_warns(cfg):
    small = I9_SPECS.replace("mem_bytes=68719476736", "mem_bytes=8589934592")
    p = sp.build_profile("tiny", sp.parse(small), cfg)
    assert p.lanes == 0
    assert any("no room for lanes" in w for w in p.warnings)


def test_unknown_role_is_an_error(cfg):
    cfg.machines["x"] = {"role": "gpu"}
    with pytest.raises(ValueError):
        sp.build_profile("x", sp.parse(I9_SPECS), cfg)


def test_ssh_config_excludes_self():
    known = {
        "i9a": {"hostname": "fleet-i9a", "ip": "100.64.0.11", "user": "alex"},
        "i9b": {"hostname": "fleet-i9b", "ip": "100.64.0.12", "user": "alex"},
    }
    text = mesh.render_config(known, "~/.ssh/fleet_ed25519", exclude="i9a")
    assert "Host i9b fleet-i9b" in text and "HostName 100.64.0.12" in text
    assert "i9a" not in text


def test_include_sh_is_idempotent_and_first(tmp_path):
    (tmp_path / ".ssh").mkdir()
    cfg_file = tmp_path / ".ssh" / "config"
    cfg_file.write_text("Host old\n  User me\n")
    for _ in range(2):
        subprocess.run(["sh", "-c", mesh.include_sh(str(tmp_path))], check=True)
    lines = cfg_file.read_text().splitlines()
    assert lines[0] == mesh.INCLUDE
    assert lines.count(mesh.INCLUDE) == 1
    assert "Host old" in lines
    assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600


def test_ensure_include_local_backs_up_once(tmp_path):
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    (ssh / "config").write_text("Host old\n")
    mesh.ensure_include_local(ssh)
    mesh.ensure_include_local(ssh)
    assert (ssh / "config").read_text().startswith(mesh.INCLUDE + "\n\nHost old")
    assert (ssh / "config.pre-fleet").read_text() == "Host old\n"


def test_remote_scripts_are_valid_sh():
    out = subprocess.run(["sh", "-c", sp.SPEC_SCRIPT], capture_output=True, text=True, check=True).stdout
    keys = set(sp.parse_kv(out))
    assert {"arch", "mem_bytes", "laptop", "home", "has_brew"} <= keys
    for script in (sp.HEALTH_SCRIPT, sp.ENV_FILE):
        subprocess.run(["sh", "-n", "-c", script], check=True)
    assert "'" not in sp.SPEC_SCRIPT + sp.HEALTH_SCRIPT


def _ensure_keys():
    """The machine keys `fleet up --plan` makes, so a deploy test doesn't depend on running after one."""
    if not (config.KEYS / "i9a").exists():
        plan = subprocess.run([sys.executable, "-m", "fleet_lib", "up", "--plan"], cwd=ROOT, env=_env(),
                              capture_output=True, text=True)
        assert plan.returncode == 0, plan.stdout + plan.stderr


def _env():
    return {**os.environ, "FLEET_TAILSCALE_JSON": str(FIXTURE), "FLEET_SSH_DIR": os.environ["FLEET_STATE"] + "/ssh"}


@pytest.mark.skipif(sys.platform == "darwin" or not os.environ.get("CI"),
                    reason="applies the real deploy (keys, ~/.ssh, authorized_keys) to the machine it runs on: "
                           "only on a throwaway CI runner, never on a fleet Mac")
def test_cli_plan_then_pyinfra_inventory_and_deploy():
    env = _env()
    plan = subprocess.run(
        [sys.executable, "-m", "fleet_lib", "up", "--plan"], cwd=ROOT, env=env, capture_output=True, text=True
    )
    assert plan.returncode == 0, plan.stdout + plan.stderr
    assert "i9a" in plan.stdout and "offline" in plan.stdout

    targets = json.loads(config.TARGETS.read_text())
    assert [t["name"] for t in targets] == ["i9a"]
    known = mesh.load_known()
    assert set(known) == {"i9a", "i9b"}
    for k in ("admin", "i9a", "i9b"):
        assert (config.KEYS / k).exists() and (config.KEYS / f"{k}.pub").exists()

    inv = subprocess.run(
        [sys.executable, "-m", "pyinfra", "inventory.py", "debug-inventory"],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert inv.returncode == 0, inv.stdout + inv.stderr
    assert "fleet-i9a" in inv.stdout + inv.stderr and "100.64.0.11" in inv.stdout + inv.stderr

    # Run the real deploy against this Linux box. No package manager here, so it must take the
    # "run bootstrap first" path, which still exercises the spec fact and state recording.
    dep = subprocess.run(
        [sys.executable, "-m", "pyinfra", "-y", "@local", "deploy.py",
         "--data", "fleet_name=i9a", "--data", "fleet_hostname=fleet-i9a", "--data", "ssh_hostname=100.64.0.11"],
        cwd=ROOT, env={**env, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True,
    )
    assert dep.returncode == 0, dep.stdout + dep.stderr
    rec = json.loads((config.HOSTS / "i9a.json").read_text())
    assert "bootstrap" in rec["error"] and rec["specs"]["home"]


def _toml(tmp_path, extra_fleet: str = "", extra: str = "") -> Path:
    src = (ROOT / "fleet.toml").read_text().replace('package_manager = "auto"', f'package_manager = "auto"\n{extra_fleet}')
    out = tmp_path / "fleet.toml"
    out.write_text(src + "\n" + extra)
    return out


def test_deploy_builds_full_plan_with_brew_present(tmp_path):
    """With a stand-in brew on PATH, the full operation graph must build in --dry mode."""
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    brew = fakebin / "brew"
    brew.write_text('#!/bin/sh\n[ "$1" = "--version" ] && echo "Homebrew 4.6.0"\nexit 0\n')
    brew.chmod(0o755)
    toml = _toml(tmp_path).read_text().replace('package_manager = "auto"', 'package_manager = "brew"')
    (tmp_path / "fleet.toml").write_text(toml)
    env = {**_env(), "PATH": f"{fakebin}:/usr/bin:/bin", "FLEET_CONFIG": str(tmp_path / "fleet.toml")}
    _ensure_keys()
    dep = subprocess.run(
        [sys.executable, "-m", "pyinfra", "--dry", "@local", "deploy.py",
         "--data", "fleet_name=i9a", "--data", "fleet_hostname=fleet-i9a", "--data", "ssh_hostname=100.64.0.11"],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    out = dep.stdout + dep.stderr
    assert dep.returncode == 0, out
    for op in ("Homebrew packages", "Homebrew casks", "Lane runner ~/.fleet/bin/lane", "pmset", "Machine key", "Authorize fleet-admin",
               "Peer hosts in ~/.ssh/config.d/fleet", "Health check"):
        assert op in out, f"missing op {op!r}\n{out}"


def test_lid_closed_disables_sleep_on_laptops_only(cfg):
    cfg.lid_closed = True
    p = sp.build_profile("i9a", sp.parse(I9_SPECS), cfg)
    assert p.pmset_more == ["-a disablesleep 1"]
    assert any("Lid closed" in w for w in p.warnings)
    desk = sp.build_profile("mini", sp.parse(M1_MINI_SPECS), cfg)
    assert desk.pmset_more == []  # desktops have no lid


def test_lid_closed_per_machine_override_and_unset(cfg):
    cfg.lid_closed = True
    cfg.machines["i9a"] = {"lid_closed": False}
    assert sp.build_profile("i9a", sp.parse(I9_SPECS), cfg).pmset_more == ["-a disablesleep 0"]
    cfg.lid_closed = None
    cfg.machines["i9a"] = {}
    assert sp.build_profile("i9a", sp.parse(I9_SPECS), cfg).pmset_more == []
