"""Headless agent lanes ([agent] in job files), the sign-in doctor check, and `fleet roles`."""

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from fleet_lib import config, doctor, lanes, mesh, place, roles

ROOT = Path(__file__).resolve().parent.parent


def write_job(tmp_path, body: str, brief: bool = True) -> Path:
    if brief:
        (tmp_path / "brief.md").write_text("Do the thing.\n")
    p = tmp_path / "job.toml"
    p.write_text(body)
    return p


# ---------- job parsing and command building ----------

def test_agent_job_builds_quoted_command_and_needs(tmp_path):
    job = lanes.load_job(write_job(tmp_path, '''
title = "t"
brief = "brief.md"
[agent]
permission_mode = "dontAsk"
allowed_tools = ["Edit", "Bash(git commit -m *)", "Bash(make check)"]
disallowed_tools = ["WebFetch"]
max_turns = 30
max_budget_usd = 2.5
model = "sonnet"
[needs]
tools = ["uv"]
'''))
    cmd = job["command"]
    assert cmd.startswith('claude -p "$(cat "$FLEET_BRIEF")" ')
    argv = shlex.split(cmd.split('"$(cat "$FLEET_BRIEF")" ', 1)[1])
    assert argv == ["--permission-mode", "dontAsk", "--allowedTools", "Edit", "Bash(git commit -m *)", "Bash(make check)",
                    "--disallowedTools", "WebFetch", "--max-turns", "30", "--max-budget-usd", "2.5", "--model", "sonnet"]
    assert job["needs"]["tools"] == ["uv", "claude"]  # [agent] implies its cli


def test_agent_defaults_and_shell_safety(tmp_path):
    job = lanes.load_job(write_job(tmp_path, 'brief = "brief.md"\n[agent]\nallowed_tools = ["Bash(echo $(rm -rf ~); x)"]\n'))
    assert "--permission-mode acceptEdits" in job["command"]
    assert job["needs"]["tools"] == ["claude"]
    # Run the built command through a real shell with a stand-in CLI: the brief is expanded, nothing else is.
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "claude").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
    (fake / "claude").chmod(0o755)
    out = subprocess.run(["sh", "-c", job["command"]], capture_output=True, text=True,
                         env={"PATH": f"{fake}:/usr/bin:/bin", "FLEET_BRIEF": str(tmp_path / "brief.md")}).stdout.splitlines()
    assert out[:2] == ["-p", "Do the thing."]
    assert "Bash(echo $(rm -rf ~); x)" in out


def test_example_job_file_is_an_agent_job():
    job = lanes.load_job(ROOT / "examples" / "job.toml")
    assert job["command"].startswith('claude -p "$(cat "$FLEET_BRIEF")" --permission-mode acceptEdits')
    assert "claude" in job["needs"]["tools"]


@pytest.mark.parametrize("body, msg", [
    ('[agent]\n', "needs a brief"),
    ('brief = "brief.md"\n[agent]\npermission_mode = "yolo"\n', "permission_mode must be one of"),
    ('brief = "brief.md"\n[agent]\nmax_turns = 0\n', "max_turns"),
    ('brief = "brief.md"\n[agent]\nallowed_tools = "Edit"\n', "allowed_tools"),
    ('brief = "brief.md"\n[agent]\nallowed_tools = ["--dangerously-skip-permissions"]\n', "allowed_tools"),
    ('brief = "brief.md"\n[agent]\nmodel = "x; rm -rf /"\n', "agent.model"),
    ('brief = "brief.md"\n[agent]\ncli = "claude --yes"\n', "agent.cli"),
    ('brief = "brief.md"\n[agent]\nturns = 3\n', "unknown [agent] keys: turns"),
    ('brief = "brief.md"\ncommand = "claude -p hi"\n[agent]\npermission_mode = "plan"\n', "either `command` or [agent]"),
    ('title = "nothing to run"\n', "`command` is required"),
])
def test_agent_validation(tmp_path, body, msg):
    with pytest.raises(lanes.LaneError, match=__import__("re").escape(msg)):
        lanes.load_job(write_job(tmp_path, body, brief="brief.md" in body))


def test_command_with_agent_cli_only_is_kept(tmp_path):
    job = lanes.load_job(write_job(tmp_path, 'brief = "brief.md"\ncommand = "codex exec \\"$(cat $FLEET_BRIEF)\\""\n'
                                             '[agent]\ncli = "codex"\n'))
    assert job["command"].startswith("codex exec")
    assert job["needs"]["tools"] == ["codex"]


def test_plain_command_jobs_unchanged(tmp_path):
    job = lanes.load_job(write_job(tmp_path, 'command = "make test"\n', brief=False))
    assert job["command"] == "make test" and "agent" not in job and "needs" not in job


# ---------- bypass refusal ----------

@pytest.mark.parametrize("body", [
    'brief = "brief.md"\n[agent]\npermission_mode = "bypassPermissions"\n',
    'command = "claude -p hi --dangerously-skip-permissions"\n',
    'command = "claude -p hi --permission-mode bypassPermissions"\n',
    'command = "claude -p hi --allow-dangerously-skip-permissions"\n',
])
def test_bypass_refused_without_allow_bypass(tmp_path, body):
    with pytest.raises(lanes.LaneError, match="allow_bypass = true"):
        lanes.load_job(write_job(tmp_path, body, brief="brief.md" in body))


def test_bypass_allowed_when_job_says_so(tmp_path):
    job = lanes.load_job(write_job(tmp_path, 'brief = "brief.md"\n[agent]\npermission_mode = "bypassPermissions"\nallow_bypass = true\n'))
    assert "--permission-mode bypassPermissions" in job["command"]
    job = lanes.load_job(write_job(tmp_path, 'brief = "brief.md"\ncommand = "claude -p x --dangerously-skip-permissions"\n'
                                             '[agent]\nallow_bypass = true\n'))
    assert "--dangerously-skip-permissions" in job["command"]


def test_allow_bypass_must_be_a_real_boolean(tmp_path):
    with pytest.raises(lanes.LaneError, match="allow_bypass"):
        lanes.load_job(write_job(tmp_path, 'brief = "brief.md"\n[agent]\npermission_mode = "bypassPermissions"\nallow_bypass = "yes"\n'))


def test_dispatch_refuses_bypass_from_queued_job(monkeypatch):
    monkeypatch.delenv("FLEET_LANE", raising=False)
    with pytest.raises(lanes.LaneError, match="allow_bypass"):
        lanes.dispatch(config.load(), {"command": "claude -p x --dangerously-skip-permissions"}, "i9a")


def test_permission_modes_match_claude_help():
    # From `claude --help` (2.1.348): --permission-mode choices.
    assert set(place.PERMISSION_MODES) == {"acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"}


# ---------- doctor: claude signed in on workers ----------

def test_parse_agent_auth_and_findings():
    signed_in = doctor.parse_agent_auth("claude=present\nstatus_rc=0\nlogged_in=true\n")
    assert doctor.agent_auth_finding("i9a", signed_in) is None
    out = doctor.parse_agent_auth("claude=present\nstatus_rc=1\nlogged_in=false\n")
    f = doctor.agent_auth_finding("i9b", out)
    assert f.severity == "warn" and f.host == "i9b" and "ssh -t i9b claude" in f.fix and "setup-token" in f.fix
    old = doctor.parse_agent_auth("claude=present\nstatus_rc=1\nlogged_in=unknown\ncred_file=1\n")
    assert doctor.agent_auth_finding("i9a", old).severity == "info"
    unknown = doctor.parse_agent_auth("claude=present\nstatus_rc=127\nlogged_in=unknown\n")
    assert doctor.agent_auth_finding("i9a", unknown).severity == "warn"
    assert doctor.agent_auth_finding("i9a", doctor.parse_agent_auth("claude=missing\n")) is None


def test_agent_auth_script_never_prints_secrets():
    s = doctor.AGENT_AUTH_SCRIPT
    assert "echo $" not in s and "cat " not in s and "printf" not in s
    assert 'echo "$out"' not in s and "$CLAUDE_CODE_OAUTH_TOKEN" not in s and "$ANTHROPIC_API_KEY" not in s


def test_agent_auth_check_over_fake_ssh(monkeypatch):
    monkeypatch.delenv("FLEET_TRANSPORT", raising=False)
    answers = {"i9a": b"claude=present\nstatus_rc=0\nlogged_in=true\n", "i9b": b"claude=present\nstatus_rc=1\nlogged_in=false\n"}
    seen = []

    def fake(host, script, timeout=20):
        seen.append(host)
        return subprocess.CompletedProcess([], 0, answers[host], b"")

    monkeypatch.setattr(doctor.remote, "run_script", fake)
    views = [{"name": "i9a", "reachable": True, "tools": {"claude": True}},
             {"name": "i9b", "reachable": True, "tools": {"claude": True}},
             {"name": "i9c", "reachable": False},
             {"name": "i9d", "reachable": True, "tools": {"claude": False}}]
    found = doctor.check_agent_auth(config.load(), views)
    assert sorted(seen) == ["i9a", "i9b"]
    assert [(f.host, f.check) for f in found] == [("i9b", "claude signed in")]


# ---------- fleet roles ----------

@pytest.fixture
def fleet_state(tmp_path, monkeypatch):
    known = tmp_path / "known.json"
    hosts = tmp_path / "hosts"
    hosts.mkdir()
    known.write_text(json.dumps({n: {"hostname": f"fleet-{n}", "ip": "100.64.0.1", "user": "u"} for n in ("i9a", "i9b", "ci")}))
    (hosts / "i9a.json").write_text(json.dumps({"profile": {"role": "worker", "lanes": 14}}))
    (hosts / "ci.json").write_text(json.dumps({"profile": {"role": "infra", "lanes": 0}}))
    monkeypatch.setattr(mesh, "KNOWN", known)
    monkeypatch.setattr(config, "HOSTS", hosts)
    return tmp_path


def test_roles_paragraph_markdown(fleet_state):
    cfg = config.load()
    cfg.driver_name = "m1"
    md = roles.paragraph(cfg)
    assert md.startswith("## Machines\n\n")
    assert "The driver Mac (**m1**) is the only seat" in md
    assert "Workers (**i9a**, **i9b**) run fleet lanes only: no interactive sessions, no unique state" in md
    assert "**ci** run services only" in md
    assert "`fleet run --wait <job.toml>`" in md and "`[agent]`" in md
    plain = roles.paragraph(cfg, markdown=False)
    assert "**" not in plain and "`" not in plain and "The driver Mac (m1)" in plain
    assert "(fleet run --wait <job.toml>)" in plain


def test_roles_driver_from_config_and_cli(fleet_state, tmp_path, monkeypatch):
    toml = tmp_path / "fleet.toml"
    toml.write_text((ROOT / "fleet.toml").read_text().replace('# driver = "m1"', 'driver = "m1"'))
    assert config.load(toml).driver_name == "m1"
    monkeypatch.setenv("FLEET_CONFIG", str(toml))
    r = roles.report(config.load())
    assert r["driver"] == "m1" and r["workers"] == ["i9a", "i9b"] and r["other"] == ["ci"]


def test_roles_user_paragraph(fleet_state):
    cfg = config.load()
    cfg.driver_name = "m1"
    md = roles.user_paragraph(cfg)
    assert md.startswith("## Extra compute (fleet)\n\n")
    assert "This Mac (m1) has 2 worker Macs: i9a (14 lanes), i9b." in md
    assert "`fleet exec -q -- <command>`" in md and "`fleet test -q -- <pytest args>`" in md and "more than 3 minutes" in md and "one per shard" in md
    assert "Docker and compose builds" in md and "Stay local for quick checks" in md and "`fleet: FLEET-ERROR`" in md
    plain = roles.user_paragraph(cfg, markdown=False)
    assert "`" not in plain and not plain.startswith("##")
    r = roles.report(cfg, user=True)
    assert r["scope"] == "user" and r["markdown"] == md


def test_roles_cli_prints_and_writes_nothing(tmp_path):
    env = {**__import__("os").environ, "FLEET_STATE": str(tmp_path / "s")}
    before = sorted(p.name for p in ROOT.iterdir())
    out = subprocess.run([sys.executable, "-m", "fleet_lib", "roles", "--plain"], cwd=ROOT, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "is the only seat" in out.stdout and "Workers (none yet)" in out.stdout
    js = json.loads(subprocess.run([sys.executable, "-m", "fleet_lib", "roles", "--json"], cwd=ROOT, capture_output=True,
                                   text=True, env=env).stdout)
    assert js["markdown"].startswith("## Machines")
    user = subprocess.run([sys.executable, "-m", "fleet_lib", "roles", "--user"], cwd=ROOT, capture_output=True, text=True,
                          env=env)
    assert user.returncode == 0 and user.stdout.startswith("## Extra compute (fleet)") and "fleet exec" in user.stdout
    assert sorted(p.name for p in ROOT.iterdir()) == before

