"""Intel Macs on MacPorts: package manager choice, app downloads, and the fleet up plan."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fleet_lib import apps, config
from fleet_lib import specs as sp

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "tailscale_status.json"

ORB = {
    "token": "orbstack", "version": "2.2.5",
    "url": "https://cdn-updates.orbstack.dev/arm64/OrbStack_v2.2.5_21124_arm64.dmg", "sha256": "a" * 64,
    "artifacts": [{"uninstall": []}, {"app": ["OrbStack.app"], "target": "/Applications/OrbStack.app"}],
    "variations": {
        "tahoe": {"url": "https://cdn-updates.orbstack.dev/amd64/OrbStack_v2.2.5_21124_amd64.dmg", "sha256": "b" * 64},
        "sequoia": {"url": "https://cdn-updates.orbstack.dev/amd64/OrbStack_v2.2.5_21124_amd64.dmg", "sha256": "b" * 64},
    },
}


def _specs(arch: str, macos: str = "26.1") -> sp.Specs:
    return sp.Specs(arch=arch, model="m", cpu="c", cores=8, threads=16, ram_gb=64, macos=macos, disk_free_gb=200,
                    laptop=True, filevault=False, user="u", home="/Users/u", has_brew=False, has_docker=False, has_port=True)


def test_auto_picks_macports_on_intel_and_brew_on_apple_silicon():
    cfg = config.load()
    assert sp.package_manager(_specs("x86_64"), cfg) == "macports"
    assert sp.package_manager(_specs("arm64"), cfg) == "brew"
    cfg.machines["i9b"] = {"package_manager": "brew"}
    assert sp.package_manager(_specs("x86_64"), cfg, "i9b") == "brew"
    cfg.package_manager = "macports"
    assert sp.package_manager(_specs("arm64"), cfg) == "macports"


def test_profile_maps_port_names_on_macports_only():
    cfg = config.load()
    cfg.machines["i9a"] = {"packages": ["postgresql@17"]}
    intel = sp.build_profile("i9a", _specs("x86_64"), cfg)
    assert intel.pm == "macports" and intel.packages[-1] == "postgresql17" and "git" in intel.packages
    arm = sp.build_profile("i9a", _specs("arm64"), cfg)
    assert arm.pm == "brew" and arm.packages[-1] == "postgresql@17"


def test_pick_intel_build_from_cask_variations():
    s = apps.pick(ORB, "x86_64", "26.1")
    assert "amd64" in s["url"] and s["sha256"] == "b" * 64 and s["app"] == "OrbStack.app"
    assert "arm64" in apps.pick(ORB, "arm64", "26.1")["url"]
    with pytest.raises(apps.AppError, match="no Intel build"):
        apps.pick(ORB, "x86_64", "14.7")  # no sonoma variation in this fixture
    with pytest.raises(apps.AppError, match="checksum"):
        apps.pick({**ORB, "variations": {}, "url": "https://x/AlDente.dmg", "sha256": "no_check"}, "x86_64", "26.1")
    with pytest.raises(apps.AppError, match="isn't a .dmg"):
        apps.pick({**ORB, "variations": {}, "url": "https://x/App.zip"}, "x86_64", "26.1")
    with pytest.raises(apps.AppError, match="plain .app"):
        apps.pick({**ORB, "artifacts": [{"pkg": ["x.pkg"]}]}, "x86_64", "26.1")


def test_pinned_app_skips_the_network():
    s = apps.resolve("orbstack", "x86_64", "26.1", {"url": "https://x/O.dmg", "sha256": "c" * 64})
    assert s["app"] == "OrbStack.app" and s["version"] == "pinned"
    with pytest.raises(apps.AppError, match="set app"):
        apps.resolve("someapp", "x86_64", "26.1", {"url": "https://x/O.dmg", "sha256": "c" * 64})


FAKE_CURL = '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done\ncp "$FAKE_DMG" "$out"\n'
FAKE_HDIUTIL = ('#!/bin/sh\nif [ "$1" = attach ]; then while [ $# -gt 0 ]; do [ "$1" = "-mountpoint" ] && mp="$2"; shift; done\n'
                'mkdir -p "$mp/OrbStack.app/Contents"; echo bin > "$mp/OrbStack.app/Contents/x"; fi\nexit 0\n')
FAKE_DITTO = '#!/bin/sh\ncp -R "$1" "$2"\n'


def test_install_script_verifies_checksum_and_copies_app(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for n, body in (("curl", FAKE_CURL), ("hdiutil", FAKE_HDIUTIL), ("ditto", FAKE_DITTO)):
        (bin_ / n).write_text(body)
        (bin_ / n).chmod(0o755)
    dmg = tmp_path / "src.dmg"
    dmg.write_bytes(b"pretend disk image")
    good = hashlib.sha256(dmg.read_bytes()).hexdigest()
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_DMG": str(dmg), "FLEET_APPS_DIR": str(tmp_path / "Apps")}
    (tmp_path / "Apps").mkdir()
    spec = {"url": "https://x/O.dmg", "sha256": good, "app": "OrbStack.app", "version": "2.2.5"}

    r = subprocess.run(["sh", "-c", apps.install_script(spec)], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "Apps" / "OrbStack.app" / "Contents" / "x").exists()

    bad = subprocess.run(["sh", "-c", apps.install_script({**spec, "sha256": "0" * 64, "app": "Other.app"})],
                         env=env, capture_output=True, text=True)
    assert bad.returncode != 0 and "checksum mismatch" in bad.stderr
    assert not (tmp_path / "Apps" / "Other.app").exists()


def _fakebin(tmp_path, sudo_ok: bool) -> Path:
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    port = b / "port"
    # git and tmux installed; everything else missing
    port.write_text('#!/bin/sh\n[ "$1 $2" = "-q installed" ] && case "$3" in git|tmux) echo "  $3 @1.0_0 (active)";; esac\nexit 0\n')
    port.chmod(0o755)
    sudo = b / "sudo"
    sudo.write_text(f"#!/bin/sh\nexit {0 if sudo_ok else 1}\n")
    sudo.chmod(0o755)
    return b


@pytest.mark.skipif(Path("/Applications/OrbStack.app").exists(),
                    reason="deploy checks the real /Applications, and this Mac already has OrbStack")
@pytest.mark.parametrize("sudo_ok", [True, False])
def test_fleet_up_plan_on_a_macports_mac(tmp_path, sudo_ok):
    toml = tmp_path / "fleet.toml"
    toml.write_text((ROOT / "fleet.toml").read_text().replace('package_manager = "auto"', 'package_manager = "macports"')
                    + '\n[apps.orbstack]\nurl = "https://x/OrbStack.dmg"\nsha256 = "' + "d" * 64 + '"\n')
    b = _fakebin(tmp_path, sudo_ok)
    env = {**os.environ, "FLEET_TAILSCALE_JSON": str(FIXTURE), "FLEET_SSH_DIR": os.environ["FLEET_STATE"] + "/ssh",
           "FLEET_CONFIG": str(toml), "PATH": f"{b}:/usr/bin:/bin"}
    plan = subprocess.run([sys.executable, "-m", "fleet_lib", "up", "--plan"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert plan.returncode == 0, plan.stdout + plan.stderr
    dep = subprocess.run(
        [sys.executable, "-m", "pyinfra", "--dry", "@local", "deploy.py",
         "--data", "fleet_name=i9a", "--data", "fleet_hostname=fleet-i9a", "--data", "ssh_hostname=100.64.0.11"],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    out = dep.stdout + dep.stderr
    assert dep.returncode == 0, out
    assert "Homebrew packages" not in out
    assert "Installer for OrbStack.app" in out and "App OrbStack.app (checksum-verified DMG)" in out
    if sudo_ok:
        assert "MacPorts packages" in out
    else:
        assert "MacPorts packages" not in out and "needs your password" in out and "uv" in out


def test_bootstrap_and_env_file_agree():
    text = (ROOT / "bootstrap.sh").read_text()
    body = text.split("cat > \"$HOME/.fleet/env\" <<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0] + "\n"
    assert body == sp.ENV_FILE
    assert sp.ENV_FILE.index("/usr/local/bin") < sp.ENV_FILE.index("/opt/local/bin")  # later wins: MacPorts first on PATH
    assert json.dumps("26-Tahoe") and "26) OS=26-Tahoe" in text and "spctl --assess --type install" in text
