"""Plugin-only install: the plugin carries the CLI, and config and state live in a per-user home."""

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from fleet_lib import cli, config, home

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
NEEDED = {"fleet", "fleet_lib", "worker", "adapters", "deploy.py", "inventory.py", "pyproject.toml", "uv.lock", "fleet.toml"}


def _env(tmp_path, **extra) -> dict:
    """A clean environment with HOME and XDG dirs under tmp_path; never the real ones."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FLEET_", "XDG_"))}
    env.update({"HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": str(tmp_path / "config"),
                "XDG_DATA_HOME": str(tmp_path / "data"), "FLEET_NOTIFY": "0", "FLEET_NO_WATCH": "1"})
    env.update(extra)
    return env


# ---------- what the plugin ships ----------

def test_plugin_cli_is_symlinks_into_this_repo():
    """plugin/cli links to the CLI's files. When Claude Code copies the plugin into its cache it replaces
    links that point elsewhere in the marketplace with the files themselves, so the installed plugin
    carries the CLI. Links outside the marketplace would be skipped, so none may point there."""
    cli_dir = PLUGIN / "cli"
    names = {p.name for p in cli_dir.iterdir()}
    assert NEEDED <= names
    for p in cli_dir.iterdir():
        assert p.is_symlink(), p
        target = p.resolve()
        assert target.exists() and ROOT in target.parents and PLUGIN not in target.parents, p
        assert not os.path.isabs(os.readlink(p)), p
    assert os.access(cli_dir / "fleet", os.X_OK)


def test_plugin_does_not_ship_vendored_contributor_guides():
    """vendor/ (better-cli) is contributor tooling: no link in plugin/ may reach it, so plugin users don't get it."""
    vendor = ROOT / "vendor"
    for p in PLUGIN.rglob("*"):
        if p.is_symlink():
            target = p.resolve()
            assert target != vendor and vendor not in target.parents, p


def test_a_dereferenced_copy_runs_without_a_checkout(tmp_path):
    """What the plugin cache holds: plugin/ with every link replaced by its target. It runs from there,
    keeps nothing in its own folder, and creates the per-user fleet.toml on first run."""
    cache = tmp_path / "cache" / "fleet" / "9.9.9"
    shutil.copytree(PLUGIN, cache, symlinks=False, ignore=shutil.ignore_patterns("__pycache__", ".venv"))
    assert not (cache / "cli" / "fleet").is_symlink() and (cache / "cli" / "fleet_lib" / "config.py").is_file()
    env = _env(tmp_path, PYTHONPATH=str(cache / "cli"), PYTHONDONTWRITEBYTECODE="1")
    (tmp_path / "home").mkdir()
    before = sorted(str(p.relative_to(cache)) for p in cache.rglob("*"))
    paths = subprocess.run([sys.executable, "-c", "from fleet_lib import config as c; "
                            "print(c.ROOT); print(c.CONFIG); print(c.STATE); print(c.HOME.mode)"],
                           cwd=tmp_path, env=env, capture_output=True, text=True, check=True).stdout.split("\n")
    assert paths[:4] == [str((cache / "cli").resolve()), str(tmp_path / "config" / "fleet" / "fleet.toml"),
                         str(tmp_path / "data" / "fleet" / "state"), "user"]
    out = subprocess.run([sys.executable, "-m", "fleet_lib", "roles", "--user"], cwd=tmp_path, env=env,
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.startswith("## Extra compute (fleet)")
    made = tmp_path / "config" / "fleet" / "fleet.toml"
    assert made.read_text() == (ROOT / "fleet.toml").read_text() and "created" in out.stderr
    assert (tmp_path / "data" / "fleet" / "state").is_dir()
    assert sorted(str(p.relative_to(cache)) for p in cache.rglob("*")) == before
    # Second run: the config exists, so nothing is said about it.
    again = subprocess.run([sys.executable, "-m", "fleet_lib", "roles"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert again.returncode == 0 and "created" not in again.stderr


# ---------- the plugin's bin/fleet ----------

def _plugin_copy(tmp_path, with_cli=True) -> Path:
    p = tmp_path / "plugin"
    (p / "bin").mkdir(parents=True)
    shutil.copy(PLUGIN / "bin" / "fleet", p / "bin" / "fleet")
    if with_cli:
        (p / "cli").mkdir()
        (p / "cli" / "fleet").write_text('#!/bin/sh\necho "bundled home=${FLEET_HOME:-} args=$*"\n')
        (p / "cli" / "fleet").chmod(0o755)
    return p / "bin" / "fleet"


def _checkout(path: Path) -> Path:
    (path / "fleet_lib").mkdir(parents=True)
    (path / "fleet").write_text(f'#!/bin/sh\necho "checkout {path.name} args=$*"\n')
    (path / "fleet").chmod(0o755)
    return path.resolve()


def _shim(tmp_path, shim, hostname="studio", **extra):
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    for tool in ("scutil", "hostname"):
        (bin_dir / tool).write_text(f"#!/bin/sh\necho {hostname}\n")
        (bin_dir / tool).chmod(0o755)
    env = {"HOME": str(tmp_path / "home"), "PATH": f"{bin_dir}:/usr/bin:/bin", **extra}
    return subprocess.run([str(shim), "ls", "-x"], env=env, capture_output=True, text=True)


def test_shim_runs_the_bundled_cli_with_no_checkout(tmp_path):
    res = _shim(tmp_path, _plugin_copy(tmp_path))
    assert res.returncode == 0 and res.stdout == "bundled home= args=ls -x\n"


def test_shim_passes_a_plain_fleet_home_to_the_bundled_cli(tmp_path):
    res = _shim(tmp_path, _plugin_copy(tmp_path), FLEET_HOME=str(tmp_path / "myhome"))
    assert res.stdout == f"bundled home={tmp_path / 'myhome'} args=ls -x\n"


def test_shim_prefers_a_checkout(tmp_path):
    shim = _plugin_copy(tmp_path)
    co = _checkout(tmp_path / "co")
    assert _shim(tmp_path, shim, FLEET_HOME=str(co)).stdout == "checkout co args=ls -x\n"
    rec = _checkout(tmp_path / "recorded")
    (tmp_path / "home" / ".config" / "fleet").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "fleet" / "home").write_text(f"{rec}\n")
    assert _shim(tmp_path, shim).stdout == "checkout recorded args=ls -x\n"
    shutil.rmtree(rec)  # a recorded checkout that's gone falls back to the bundled CLI
    assert _shim(tmp_path, shim).stdout.startswith("bundled")


def test_shim_on_a_worker_refuses_even_with_the_bundled_cli(tmp_path):
    res = _shim(tmp_path, _plugin_copy(tmp_path), hostname="fleet-i9a")
    assert res.returncode == 127 and "this Mac is fleet worker i9a" in res.stderr and not res.stdout


def test_shim_without_a_cli_says_to_update(tmp_path):
    res = _shim(tmp_path, _plugin_copy(tmp_path, with_cli=False))
    assert res.returncode == 127 and "/plugin update" in res.stderr


# ---------- where config and state live ----------

@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    for k in ("FLEET_HOME", "FLEET_STATE", "FLEET_CONFIG"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    root = tmp_path / "root"
    root.mkdir()
    (root / "fleet.toml").write_text("# shipped\n")
    return root


def test_resolve_xdg(clean_env, tmp_path):
    h = config.resolve(clean_env)
    assert (h.config, h.state, h.mode) == (tmp_path / "config/fleet/fleet.toml", tmp_path / "data/fleet/state", "user")


def test_resolve_xdg_defaults_to_home_dirs(clean_env, tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("XDG_DATA_HOME", "relative/is/ignored")
    h = config.resolve(clean_env)
    assert h.config == tmp_path / "home/.config/fleet/fleet.toml" and h.state == tmp_path / "home/.local/share/fleet/state"


def test_resolve_fleet_home(clean_env, tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOME", str(tmp_path / "fh"))
    (clean_env / "state").mkdir()  # FLEET_HOME wins over a checkout's own state
    h = config.resolve(clean_env)
    assert (h.config, h.state, h.mode) == (tmp_path / "fh/fleet.toml", tmp_path / "fh/state", "fleet_home")


def test_resolve_legacy_checkout_until_migrated(clean_env, tmp_path):
    (clean_env / "state").mkdir()
    h = config.resolve(clean_env)
    assert (h.config, h.state, h.mode) == (clean_env / "fleet.toml", clean_env / "state", "checkout")
    (tmp_path / "data/fleet/state").mkdir(parents=True)  # once the per-user state exists, it wins
    assert config.resolve(clean_env).mode == "user"


def test_resolve_env_overrides_one_by_one(clean_env, tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_STATE", str(tmp_path / "s"))
    h = config.resolve(clean_env)
    assert h.state == tmp_path / "s" and h.config == tmp_path / "config/fleet/fleet.toml"
    monkeypatch.setenv("FLEET_CONFIG", str(tmp_path / "c.toml"))
    assert config.resolve(clean_env).config == tmp_path / "c.toml"


def test_migrate_hint_is_shown_once(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "HOME", config.Home(tmp_path / "fleet.toml", tmp_path / "state", "checkout"))
    monkeypatch.setattr(cli, "STATE", tmp_path / "state")
    (tmp_path / "state").mkdir()
    cli._migrate_hint("ls")
    assert "fleet migrate-home --dry-run" in capsys.readouterr().err
    cli._migrate_hint("ls")
    assert capsys.readouterr().err == ""
    monkeypatch.setattr(config, "HOME", config.Home(tmp_path / "x", tmp_path / "y", "user"))
    (tmp_path / "state" / ".migrate-hint-shown").unlink()
    cli._migrate_hint("ls")
    assert capsys.readouterr().err == ""


# ---------- fleet migrate-home ----------

@pytest.fixture
def old_checkout(clean_env, tmp_path, monkeypatch):
    """A checkout with state the old way: keys (private, mode 600), lanes, logs, a symlink."""
    root = clean_env
    st = root / "state"
    (st / "keys").mkdir(parents=True)
    (st / "keys").chmod(0o700)
    for name in ("admin", "i9a"):
        (st / "keys" / name).write_text("not a real key\n")
        (st / "keys" / name).chmod(0o600)
        (st / "keys" / f"{name}.pub").write_text("ssh-ed25519 AAAA test\n")
    (st / "lanes").mkdir()
    (st / "lanes" / "a1.json").write_text("{}")
    (st / "logs" / "lanes").mkdir(parents=True)
    (st / "logs" / "lanes" / "a1.log").write_text("ok\n")
    (st / "known.json").write_text(json.dumps({"i9a": {}}))
    (st / "latest").symlink_to("lanes/a1.json")
    (root / "fleet.toml").write_text("[fleet]\nprefix = 'fleet-'\n")
    ssh = tmp_path / "ssh"
    (ssh / "config.d").mkdir(parents=True)
    (ssh / "config.d" / "fleet").write_text(f"Host i9a\n  IdentityFile {st / 'keys' / 'admin'}\n  IdentitiesOnly yes\n")
    (ssh / "config.d" / "fleet").chmod(0o600)
    monkeypatch.setenv("FLEET_SSH_DIR", str(ssh))
    return root


def _tree(path: Path) -> dict:
    return {str(p.relative_to(path)): (stat.S_IMODE(p.lstat().st_mode), p.is_symlink(),
                                       os.readlink(p) if p.is_symlink() else (p.read_bytes() if p.is_file() else None))
            for p in sorted(path.rglob("*"))}


def test_migrate_dry_run_changes_nothing(old_checkout, tmp_path):
    before, ssh_before = _tree(old_checkout), (tmp_path / "ssh/config.d/fleet").read_text()
    r = home.migrate(old_checkout, dry_run=True)
    assert r["dry_run"] and r["changes"]
    assert [(s["what"], s["action"]) for s in r["steps"]] == [("state", "move"), ("fleet.toml", "copy"), ("ssh config", "rewrite")]
    assert r["steps"][0]["files"] == 8
    assert _tree(old_checkout) == before and (tmp_path / "ssh/config.d/fleet").read_text() == ssh_before
    assert not (tmp_path / "data").exists() and not (tmp_path / "config").exists()


@pytest.mark.parametrize("same_fs", [True, False])
def test_migrate_moves_state_keeps_modes_and_is_idempotent(old_checkout, tmp_path, monkeypatch, same_fs):
    if not same_fs:
        monkeypatch.setattr(home, "_same_device", lambda a, b: False)
    before = _tree(old_checkout / "state")
    toml = (old_checkout / "fleet.toml").read_text()
    r = home.migrate(old_checkout)
    new_state = tmp_path / "data/fleet/state"
    assert r["steps"][0]["how"] == ("renamed" if same_fs else "copied")
    assert not (old_checkout / "state").exists()
    assert _tree(new_state) == before  # same files, bytes, modes (keys stay 600, keys/ 700) and symlinks
    assert stat.S_IMODE(new_state.joinpath("keys", "admin").stat().st_mode) == 0o600
    assert (tmp_path / "config/fleet/fleet.toml").read_text() == toml
    assert (old_checkout / "fleet.toml").read_text() == toml  # tracked in git; the checkout keeps it
    ssh = (tmp_path / "ssh/config.d/fleet")
    assert f"IdentityFile {new_state / 'keys' / 'admin'}\n" in ssh.read_text() and stat.S_IMODE(ssh.stat().st_mode) == 0o600
    assert not list(new_state.parent.glob("*.partial"))
    assert config.resolve(old_checkout).state == new_state
    # Again: nothing to do.
    again = home.migrate(old_checkout)
    assert not again["changes"] and _tree(new_state) == before


def test_migrate_never_prints_key_contents(old_checkout, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(config, "ROOT", old_checkout)
    for argv in (["migrate-home", "--dry-run"], ["migrate-home", "--dry-run", "--json"], ["migrate-home"], ["migrate-home"]):
        assert cli.main(argv) == 0
        out = capsys.readouterr()
        assert "not a real key" not in out.out + out.err and "AAAA" not in out.out + out.err
    assert (tmp_path / "data/fleet/state/keys/admin").exists()


def test_migrate_refuses_to_merge_two_states(old_checkout, tmp_path, monkeypatch, capsys):
    (tmp_path / "data/fleet/state/lanes").mkdir(parents=True)
    with pytest.raises(home.MigrateError, match="won't merge"):
        home.migrate(old_checkout)
    assert (old_checkout / "state" / "keys" / "admin").exists()
    monkeypatch.setattr(config, "ROOT", old_checkout)
    assert cli.main(["migrate-home"]) == 1 and "won't merge" in capsys.readouterr().err


def test_migrate_keeps_a_different_user_config(old_checkout, tmp_path):
    (tmp_path / "config/fleet").mkdir(parents=True)
    (tmp_path / "config/fleet/fleet.toml").write_text("# mine\n")
    r = home.migrate(old_checkout)
    step = next(s for s in r["steps"] if s["what"] == "fleet.toml")
    assert step["action"] == "none" and "differs" in step["why"]
    assert (tmp_path / "config/fleet/fleet.toml").read_text() == "# mine\n"


def test_migrate_refuses_when_fleet_home_is_the_checkout(old_checkout, monkeypatch):
    monkeypatch.setenv("FLEET_HOME", str(old_checkout))
    with pytest.raises(home.MigrateError, match="unset FLEET_HOME"):
        home.plan(old_checkout)


def test_migrate_refuses_while_a_watcher_runs(old_checkout):
    (old_checkout / "state" / "watch.pid").write_text(str(os.getpid()))
    with pytest.raises(home.MigrateError, match="fleet watch"):
        home.migrate(old_checkout)
    assert (old_checkout / "state").is_dir()


# ---------- ./fleet recording its checkout ----------

def _script_checkout(path):
    """A stand-in checkout: the real ./fleet script, a .git marker and a fleet_lib folder."""
    path.mkdir(parents=True)
    shutil.copy(ROOT / "fleet", path / "fleet")
    (path / ".git").mkdir()
    (path / "fleet_lib").mkdir()
    return path.resolve()


def _run_fleet(checkout, home, **env):
    stub = home.parent / "stub-bin"
    stub.mkdir(exist_ok=True)
    (stub / "uv").write_text("#!/bin/sh\nexit 0\n")  # never actually starts fleet
    (stub / "uv").chmod(0o755)
    e = {"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(home), **env}
    return subprocess.run(["bash", str(checkout / "fleet"), "status"], env=e, capture_output=True, text=True)


def test_checkout_records_itself_only_when_nothing_valid_is_recorded(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    rec = home / ".config" / "fleet" / "home"
    mine = _script_checkout(tmp_path / "mine")
    other = _script_checkout(tmp_path / "other")
    assert _run_fleet(mine, home).returncode == 0
    assert rec.read_text().strip() == str(mine)  # nothing recorded: record it
    _run_fleet(other, home)
    assert rec.read_text().strip() == str(mine)  # a valid one is kept: no hijack
    agent = _script_checkout(tmp_path / "proj" / ".claude" / "worktrees" / "agent-1")
    rec.write_text("/no/such/checkout\n")
    _run_fleet(agent, home)
    assert rec.read_text().strip() == "/no/such/checkout"  # never from an agent worktree
    _run_fleet(other, home, FLEET_NO_RECORD="1")
    assert rec.read_text().strip() == "/no/such/checkout"  # opted out
    _run_fleet(other, home)
    assert rec.read_text().strip() == str(other)  # the recorded one is gone: replace it
