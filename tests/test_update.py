"""fleet update: version check, rollout through `fleet up`, and the hands-on steps driven by doctor."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleet_lib import config, doctor, logs, remote, update
from fleet_lib import specs as sp

ROOT = Path(__file__).resolve().parent.parent
REAL_VERSION_REPORT = update.version_report
TOKEN = "sk-ant-oat01-NEVER-PRINT-THIS-abcdefghijklmnop"


def args(**kw):
    a = {"check": False, "only": None, "yes": False, "no_pull": False}
    a.update(kw)
    return argparse.Namespace(**a)


def finding(host, check, step=None, severity="warn"):
    return {"severity": severity, "area": "host", "check": check, "detail": "d", "fix": "f", "host": host, "step": step}


def report(*findings):
    fs = list(findings)
    return {"counts": {s: sum(f["severity"] == s for f in fs) for s in doctor.SEVERITY},
            "hosts": [{"name": h, "reachable": True} for h in sorted({f["host"] for f in fs if f["host"]})],
            "findings": fs}


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Plugin install at the latest version, a terminal, canned doctor runs, and a recorder for everything."""
    rec = SimpleNamespace(up=[], interactive=[], answers=[], doctor_runs=0, reports=[report()])
    monkeypatch.setattr(update, "version_report", lambda root=config.ROOT, fetch=True: {
        "running": "0.7.0", "latest": "0.7.0", "latest_via": "test", "install": "plugin", "behind": False})
    monkeypatch.setattr(update, "has_tty", lambda: True)

    def up(a):
        rec.up.append(a)
        return 0

    rec.up_fn = up

    def fake_doctor(cfg, **kw):
        r = rec.reports[min(rec.doctor_runs, len(rec.reports) - 1)]
        rec.doctor_runs += 1
        return r

    monkeypatch.setattr(update.doctor, "run", fake_doctor)

    def interactive(host, argv):
        rec.interactive.append((host, argv))
        return 0

    monkeypatch.setattr(update.remote, "interactive", interactive)
    monkeypatch.setattr(update, "verify_token", lambda host: "ok")  # never call Anthropic from tests

    def answer(prompt=""):
        rec.answers.append(prompt)
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    return rec


# ---------- version ----------

def test_versions_compare_and_manifest_is_found():
    assert update.compare("0.7.0", "0.8.0") == -1 and update.compare("0.10.0", "0.9.9") == 1
    assert update.compare("0.7", "0.7.0") == 0 and update.compare("x", "0.7.0") is None
    assert update.running_version(ROOT) == json.loads((ROOT / update.MANIFEST_PATH).read_text())["version"]
    assert update.repo_slug(ROOT) == "DMG-Venture-Studio/mac-fleet"
    # the plugin's copy: ROOT is plugin/cli, and plugin.json is beside it
    assert update.manifest_path(ROOT / "plugin" / "cli") == ROOT / "plugin" / ".claude-plugin" / "plugin.json"


def test_latest_version_tolerates_offline(monkeypatch):
    monkeypatch.setattr(update.shutil, "which", lambda name: None)

    def offline(*a, **kw):
        raise OSError("network unreachable")

    monkeypatch.setattr(update.urllib.request, "urlopen", offline)
    v, why = update.latest_version("DMG-Venture-Studio/mac-fleet", timeout=1)
    assert v is None and "network unreachable" in why


def test_behind_plugin_says_plugin_update_and_skips_rollout_without_a_terminal(env, monkeypatch, capsys):
    monkeypatch.setattr(update, "version_report", lambda root=config.ROOT, fetch=True: {
        "running": "0.7.0", "latest": "0.8.0", "latest_via": "test", "install": "plugin", "behind": True})
    monkeypatch.setattr(update, "has_tty", lambda: False)
    assert update.run(args(), up=env.up_fn) == 0
    out = capsys.readouterr().out
    assert "/plugin update fleet@mac-fleet" in out and "Skipped: update the plugin first" in out
    assert env.up == []


def test_checkout_pull_restarts_with_new_code(tmp_path, monkeypatch, env, capsys):
    upstream = tmp_path / "up.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(upstream)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(upstream), str(seed)], check=True, capture_output=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C"]
    (seed / "plugin" / ".claude-plugin").mkdir(parents=True)
    (seed / update.MANIFEST_PATH).write_text('{"version": "0.7.0"}\n')
    subprocess.run(git + [str(seed), "add", "."], check=True)
    subprocess.run(git + [str(seed), "commit", "-qm", "one"], check=True)
    subprocess.run(git + [str(seed), "push", "-q", "origin", "HEAD:main"], check=True, capture_output=True)
    co = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(upstream), str(co)], check=True, capture_output=True)
    (seed / "new.txt").write_text("x\n")
    subprocess.run(git + [str(seed), "add", "."], check=True)
    subprocess.run(git + [str(seed), "commit", "-qm", "two"], check=True)
    subprocess.run(git + [str(seed), "push", "-q", "origin", "HEAD:main"], check=True, capture_output=True)

    monkeypatch.setattr(config, "ROOT", co)
    monkeypatch.setattr(update, "latest_version", lambda slug, timeout=8: ("0.7.0", "test"))
    monkeypatch.setattr(update, "version_report", lambda root=None, fetch=True: REAL_VERSION_REPORT(co, fetch))
    monkeypatch.setattr(update, "has_tty", lambda: True)
    monkeypatch.setattr(update.doctor, "run", lambda cfg, **kw: report())
    reexec = []
    monkeypatch.setattr(update, "_reexec", lambda argv: reexec.append(argv))
    assert update.run(args(only="i9a"), up=env.up_fn) == 0
    out = capsys.readouterr().out
    assert "1 commit(s) behind origin/main" in out and "Restarting with the new code" in out
    assert (co / "new.txt").exists()
    assert reexec == [["update", "--no-pull", "--only", "i9a"]]
    assert env.up == []  # the new process does the rollout


def test_dirty_checkout_is_not_pulled(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "f").write_text("a")
    subprocess.run(["git", "-C", str(tmp_path), "add", "f"], check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(tmp_path), "commit", "-qm", "x"], check=True)
    (tmp_path / "f").write_text("b")
    st = update.checkout_state(tmp_path, fetch=False)
    assert st["dirty"] is True and st["upstream"] is None


# ---------- rollout ----------

def test_rollout_calls_fleet_up_with_only(env, capsys):
    assert update.run(args(only="i9a,i9b"), up=env.up_fn) == 0
    assert len(env.up) == 1 and env.up[0].only == "i9a,i9b" and not env.up[0].plan and not env.up[0].dry
    assert "No hands-on steps pending" in capsys.readouterr().out


def test_cli_wires_update_to_cmd_up(monkeypatch):
    from fleet_lib import cli
    seen = {}
    monkeypatch.setattr(update, "run", lambda a, up: seen.update(up=up, a=a) or 0)
    monkeypatch.setattr(logs, "command", lambda *a, **k: None)
    assert cli.main(["update", "--check", "--only", "i9a"]) == 0
    assert seen["up"] is cli.cmd_up and seen["a"].check and seen["a"].only == "i9a"


def test_check_changes_nothing(env, monkeypatch, capsys):
    monkeypatch.setattr(update.discover, "tailscale_status", lambda: {"Peer": {
        "a": {"HostName": "fleet-i9a", "OS": "macOS", "TailscaleIPs": ["100.64.0.1"], "Online": True}}})
    env.reports = [report(finding("i9a", "screen lock", "screen_lock_off", "info"))]
    assert update.run(args(check=True), up=env.up_fn) == 0
    out = capsys.readouterr().out
    assert env.up == [] and env.interactive == [] and env.answers == []
    assert "Would run `fleet up` on: i9a" in out
    assert "sysadminctl -screenLock off -password -" in out


# ---------- hands-on steps ----------

def test_pending_steps_from_doctor_findings():
    r = report(finding("i9b", "unattended reboot", "filevault_off"), finding("i9b", "screen lock", "screen_lock_off"),
               finding("i9a", "claude signed in", "claude_token"), finding("i9a", "claude signed in", "claude_token"),
               finding("i9a", "power"), finding(None, "admin key"))
    assert update.pending_steps(r) == {"i9a": ["claude_token"], "i9b": ["screen_lock_off", "filevault_off"]}
    assert update.pending_steps(r, {"i9a"}) == {"i9a": ["claude_token"]}


def test_no_terminal_lists_steps_and_exits_zero(env, monkeypatch, capsys):
    monkeypatch.setattr(update, "has_tty", lambda: False)
    env.reports = [report(finding("i9a", "unattended reboot", "filevault_off"))]
    assert update.run(args(yes=True), up=env.up_fn) == 0
    out = capsys.readouterr().out
    assert "no terminal here" in out and "sudo fdesetup disable" in out
    assert env.interactive == [] and env.answers == []


def test_yes_never_answers_password_token_or_filevault(env, monkeypatch, capsys):
    env.reports = [report(finding("i9a", "screen lock", "screen_lock_off", "info"),
                          finding("i9a", "claude signed in", "claude_token"),
                          finding("i9a", "unattended reboot", "filevault_off"))]
    monkeypatch.setattr("builtins.input", lambda prompt="": env.answers.append(prompt) or "")  # Enter = default
    assert update.run(args(yes=True), up=env.up_fn) == 0
    assert len(env.answers) == 3 and all("[y/N]" in a for a in env.answers)
    assert env.interactive == []
    assert env.doctor_runs == 1  # nothing done, no second run


def test_steps_run_over_ssh_tty_and_doctor_reruns(env, monkeypatch, capsys):
    env.reports = [report(finding("i9a", "screen lock", "screen_lock_off", "info"),
                          finding("i9b", "unattended reboot", "filevault_off")),
                   report(finding("i9a", "power"))]
    assert update.run(args(), up=env.up_fn) == 0
    assert env.interactive == [("i9a", ["sysadminctl", "-screenLock", "off", "-password", "-"]),
                               ("i9b", ["sudo", "fdesetup", "disable"])]
    out = capsys.readouterr().out
    assert env.doctor_runs == 2 and "Checking again" in out
    assert "encrypted at rest" in out  # the FileVault tradeoff is explained before asking
    left = out.split("== What's left")[1]
    assert "power [i9a]" in left and "screen lock" not in left


def test_claude_token_is_captured_and_saved_on_the_worker(env, monkeypatch, tmp_path, capsys):
    """The real capture script, run locally against a fake `script` and a fake `claude` whose output is
    full of terminal escapes: the token lands in secrets.env without crossing a command line or stdout."""
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(tmp_path / "hosts"))
    home = remote.fake_home("i9a")
    (home / ".fleet").mkdir()
    (home / ".fleet" / "secrets.env").write_text("export GH_TOKEN=keep\nexport CLAUDE_CODE_OAUTH_TOKEN=old\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "script").write_text('#!/bin/sh\nshift; f=$1; shift; "$@" > "$f"\n')
    (bin_ / "claude").write_text(
        "#!/bin/sh\nprintf '\\033[2K\\033[1GPaste code here > \\r\\n\\033]0;title\\007'\n"
        f"printf '\\033[32m{TOKEN[:20]}\\033[39m{TOKEN[20:]}\\r\\n\\r\\nStore this token securely.\\n'\n")
    for f in ("script", "claude"):
        (bin_ / f).chmod(0o755)
    calls = []

    def interactive(host, argv):
        calls.append(argv)
        return subprocess.call(argv, cwd=home, env={**os.environ, "HOME": str(home), "TMPDIR": str(tmp_path),
                                                    "PATH": f"{bin_}:{os.environ['PATH']}"},
                               stdout=subprocess.DEVNULL)

    monkeypatch.setattr(update.remote, "interactive", interactive)
    monkeypatch.setattr(update, "ask", lambda q: True)
    assert update.step_claude_token("i9a") == "done (token works)"
    f = home / ".fleet" / "secrets.env"
    assert f.read_text() == f"export GH_TOKEN=keep\nexport CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n"
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    assert all(TOKEN not in " ".join(c) for c in calls)  # never on a command line
    out = capsys.readouterr()
    assert TOKEN not in out.out and TOKEN not in out.err


def test_token_rejected_by_anthropic_is_reported(env, monkeypatch):
    monkeypatch.setattr(update, "ask", lambda q: True)
    monkeypatch.setattr(update, "verify_token", lambda host: "invalid")
    assert update.step_claude_token("i9a").startswith("failed (Anthropic rejected")


def test_verify_token_reads_only_the_verdict(monkeypatch):
    for out, want in ((b"token=ok\n", "ok"), (b"token=invalid\n", "invalid"), (b"", "unknown")):
        monkeypatch.setattr(update.remote, "run", lambda h, argv, timeout=0, o=out:
                            subprocess.CompletedProcess(argv, 0, o, b""))
        assert update.verify_token("i9a") == want


def feed(monkeypatch, lines):
    """Answer every y/N with yes and feed these lines to the token prompt."""
    monkeypatch.setattr(update, "ask", lambda q: True)
    it = iter(lines)

    def fake_input(prompt=""):
        try:
            return next(it)
        except StopIteration:
            raise EOFError
    monkeypatch.setattr("builtins.input", fake_input)


def test_bad_or_empty_token_is_not_saved(env, monkeypatch, tmp_path):
    saved = []
    monkeypatch.setattr(update, "save_token", lambda h, t: saved.append(t) or (True, ""))
    monkeypatch.setattr(update.remote, "interactive", lambda h, argv: update.CAPTURE_NO_TOKEN)
    feed(monkeypatch, ["not a token; rm -rf ~", "", "nope", "", "still; no", ""])
    assert update.step_claude_token("i9a").startswith("failed")
    feed(monkeypatch, [""])
    assert update.step_claude_token("i9a").startswith("skipped")
    assert saved == []


def test_wrapped_bracketed_paste_token_is_cleaned_and_retry_works(env, monkeypatch):
    saved = []
    monkeypatch.setattr(update, "save_token", lambda h, t: saved.append(t) or (True, ""))
    monkeypatch.setattr(update.remote, "interactive", lambda h, argv: update.CAPTURE_NO_TOKEN)
    half = len(TOKEN) // 2
    # first try is junk, second is the token as a terminal pastes it: bracketed-paste markers,
    # wrapped over two lines with an indent
    feed(monkeypatch, ["oops", "", "\x1b[200~ " + TOKEN[:half], "   " + TOKEN[half:] + "\x1b[201~", ""])
    assert update.step_claude_token("i9a") == "done (token works)"
    assert saved == [TOKEN]


def test_screen_lock_retries_after_a_wrong_password(env, monkeypatch):
    rcs = iter([1, 0])
    monkeypatch.setattr(update.remote, "interactive", lambda h, cmd: next(rcs))
    monkeypatch.setattr(update, "ask", lambda q: True)
    assert update.step_screen_lock("i9a") == "done"


def test_screen_lock_refused_over_ssh_does_not_retry(env, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(update.remote, "interactive", lambda h, cmd: calls.append(h) or 242)
    monkeypatch.setattr(update, "ask", lambda q: True)
    result = update.step_screen_lock("i9a")
    assert len(calls) == 1 and result.startswith("failed (exit 242)")
    assert "isn't your password" in capsys.readouterr().out


# ---------- doctor checks ----------

def test_screen_lock_check_and_parse(monkeypatch):
    monkeypatch.delenv("FLEET_TRANSPORT", raising=False)
    answers = {"i9a": b"screenlock=on\n", "i9b": b"screenlock=off\n", "i9c": b"screenlock=unknown\n"}
    monkeypatch.setattr(doctor.remote, "run_script",
                        lambda host, script, timeout=20: subprocess.CompletedProcess([], 0, answers[host], b""))
    views = [{"name": n, "reachable": True} for n in answers] + [{"name": "off", "reachable": False}]
    found = doctor.check_screen_lock(config.load(), views)
    assert [(f.host, f.step) for f in found] == [("i9a", "screen_lock_off")]
    assert "fleet update" in found[0].fix


def test_screen_lock_script_reads_without_a_password(tmp_path):
    fake = tmp_path / "sysadminctl"
    fake.write_text('#!/bin/sh\necho "2026-12-16 sysadminctl[1:2] screenLock delay is immediate" >&2\n')
    fake.chmod(0o755)
    res = subprocess.run(["sh", "-s"], input=doctor.SCREEN_LOCK_SCRIPT, capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert doctor.parse_screen_lock(res.stdout) == "on"
    fake.write_text('#!/bin/sh\necho "screenLock is off" >&2\n')
    res = subprocess.run(["sh", "-s"], input=doctor.SCREEN_LOCK_SCRIPT, capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert doctor.parse_screen_lock(res.stdout) == "off"
    assert doctor.parse_screen_lock("") == "unknown"


def test_filevault_and_claude_findings_carry_steps(monkeypatch):
    fv = "filevault=FileVault is On.\nauthrestart=true\nts_daemon=org.macports.tailscale\nts_daemon_running=1\n"
    monkeypatch.setattr(remote, "run_script", lambda host, script, timeout=20: SimpleNamespace(returncode=0, stdout=fv.encode()))
    found = doctor.check_reboot(config.load(), [{"name": "i9a", "reachable": True}])
    assert found[0].step == "filevault_off" and "fleet update" in found[0].fix
    ts_only = "filevault=FileVault is Off.\nts_daemon=\nts_app=1\n"
    monkeypatch.setattr(remote, "run_script", lambda host, script, timeout=20: SimpleNamespace(returncode=0, stdout=ts_only.encode()))
    assert doctor.check_reboot(config.load(), [{"name": "i9a", "reachable": True}])[0].step is None
    f = doctor.agent_auth_finding("i9a", {"claude": "present", "logged_in": "false", "env_token": False, "cred_file": False})
    assert f.step == "claude_token"
    assert sp.parse_reboot(fv)["filevault"] is True


def test_token_accepted_on_one_enter(monkeypatch):
    token = "sk-ant-oat01-" + "a" * 95
    feed(monkeypatch, [token])  # no empty line follows: one Enter must be enough
    monkeypatch.setattr(update, "stdin_pending", lambda wait=0.3: False)
    assert update.read_token() == token


def test_wrapped_token_keeps_reading_while_paste_is_pending(monkeypatch):
    token = "sk-ant-oat01-" + "b" * 95
    feed(monkeypatch, [token[:60], token[60:], ""])
    pending = iter([True, False])
    monkeypatch.setattr(update, "stdin_pending", lambda wait=0.3: next(pending))
    assert update.read_token() == token


def test_rechecks_after_a_step_that_is_done_with_a_detail(env, monkeypatch):
    env.reports = [report(finding("i9a", "claude signed in", "claude_token")), report()]
    monkeypatch.setattr(update, "step_claude_token", lambda host: "done (token works)")
    assert update.run(args(), up=env.up_fn) == 0
    assert env.doctor_runs == 2
