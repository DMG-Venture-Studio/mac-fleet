"""Agent policy (.fleet/agents.toml): roles, limits, the driver-wide bypass opt-in, scoped secrets for agent
lanes on the real lane runner, the audit's drafted policy, and `fleet roles` showing the policy in effect."""

import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from fleet_lib import agents, audit, cli, config, lanes, place, probe, roles
from test_offload import ROOT, needs_tmux, view, worker  # noqa: F401  (fixture)

POLICY = (ROOT / "examples" / "agents.toml").read_text()


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def make_repo(tmp_path, policy: str | None = POLICY, name="repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a\n")
    if policy is not None:
        (repo / ".fleet").mkdir()
        (repo / ".fleet" / "agents.toml").write_text(policy)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    return repo


def job_file(repo, agent: str, needs: str = "", brief: str = "Add the export endpoint and its tests.\n",
             extra: str = "") -> Path:
    (repo / "brief.md").write_text(brief)
    p = repo / "job.toml"
    p.write_text(f'title = "t"\nrepo = "."\nbrief = "brief.md"\n{extra}[agent]\n{agent}\n' + (f"[needs]\n{needs}\n" if needs else ""))
    return p


@pytest.fixture
def cfg_file(tmp_path, monkeypatch):
    def write(body: str = ""):
        toml = tmp_path / "fleet.toml"
        toml.write_text((ROOT / "fleet.toml").read_text() + "\n" + body)
        monkeypatch.setenv("FLEET_CONFIG", str(toml))
        return config.load()
    write()
    return write


# ---------- the policy file ----------

def test_example_and_builtin_policies_load():
    p = agents.parse(POLICY, "example")
    assert p.default_role == "implement" and p.roles["implement"].model == "claude-sonnet-5-5"
    assert p.roles["test"].run == "fleet-test" and p.roles["plan"].run == "chair"
    b = agents.builtin()
    assert b.builtin and b.roles["implement"].max_budget_usd == 5 and b.roles["review"].run == "chair"


@pytest.mark.parametrize("text, msg", [
    ('[roles.x]\nrun = "cloud"\n', "run must be one of"),
    ('default_role = "x"\n[roles.x]\nmodel = "gpt-9"\n', "isn't a model id fleet knows"),
    ('default_role = "x"\n[roles.x]\nmodel = "sonnet"\nmodels = ["haiku"]\n', "isn't in its own models"),
    ('default_role = "x"\n[roles.x]\nmax_budget_usd = 0\n', "max_budget_usd"),
    ('default_role = "x"\n[roles.x]\nsecrets = ["a-b"]\n', "not valid environment"),
    ('default_role = "x"\n[roles.x]\nbudget = 3\n', "unknown keys budget"),
    ('default_role = "x"\n[roles.x]\npermission_mode = "bypassPermissions"\nallow_bypass = false\n', "allow_bypass = false"),
    ('default_role = "y"\n[roles.x]\n', "default_role 'y'"),
    ('model = "opus"\n', "unknown keys model"),
])
def test_policy_validation(text, msg):
    with pytest.raises(agents.PolicyError, match=msg):
        agents.parse(text, "t")


def test_only_the_committed_policy_counts(tmp_path):
    repo = make_repo(tmp_path, policy=None)
    assert agents.load(str(repo)) is None
    (repo / ".fleet").mkdir()
    (repo / ".fleet" / "agents.toml").write_text(POLICY)  # not committed yet
    assert agents.load(str(repo)) is None
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "policy")
    assert agents.load(str(repo)).source.startswith(".fleet/agents.toml at ")


def test_model_list_comes_from_fleet_toml(cfg_file):
    cfg = cfg_file('[agent]\nmodels = ["claude-sonnet-5-5", "my-proxy-model"]\n')
    assert agents.known_models(cfg) == ["claude-sonnet-5-5", "my-proxy-model"]
    with pytest.raises(agents.PolicyError, match="add it to \\[agent\\] models"):
        agents.check_model("claude-opus-5-5", agents.known_models(cfg), "x")
    with pytest.raises(ValueError, match=r"\[agent\] models"):
        cfg_file('[agent]\nmodels = "sonnet"\n')
    with pytest.raises(ValueError, match=r"\[agent\] allow_bypass"):
        cfg_file('[agent]\nallow_bypass = "yes"\n')


# ---------- jobs against the policy ----------

def test_role_defaults_fill_the_command(tmp_path, cfg_file):
    repo = make_repo(tmp_path)
    job = lanes.load_job(job_file(repo, 'role = "implement"\nmax_budget_usd = 2'))
    assert "--model claude-sonnet-5-5" in job["command"] and "--max-budget-usd 2 " in job["command"] + " "
    assert "--max-turns 80" in job["command"] and "--permission-mode acceptEdits" in job["command"]
    assert "--disallowedTools 'Bash(git push:*)' WebFetch" in job["command"]
    assert job["agent"]["role"] == "implement" and job["agent"]["policy"].startswith(".fleet/agents.toml at ")
    # No role: the policy's default_role.
    job = lanes.load_job(job_file(repo, 'model = "claude-haiku-5-5"'))
    assert job["agent"]["role"] == "implement" and "--model claude-haiku-5-5" in job["command"]


@pytest.mark.parametrize("agent, needs, msg", [
    ('model = "claude-fable-5-2"', "", "doesn't allow model 'claude-fable-5-2'"),
    ('model = "gpt-5"', "", "isn't a model id fleet knows"),
    ('max_budget_usd = 50', "", "above the role's budget of 5"),
    ('max_turns = 500', "", "above the role's turn limit of 80"),
    ('permission_mode = "auto"', "", "looser than the role's 'acceptEdits'"),
    ('allowed_tools = ["Bash(rm -rf:*)"]', "", "doesn't allow tools Bash(rm -rf:*)"),
    ('role = "implement"', 'secrets = ["AWS_SECRET_ACCESS_KEY"]', "doesn't allow secrets AWS_SECRET_ACCESS_KEY"),
    ('role = "test"', "", "fleet test -- <pytest args>"),
    ('role = "plan"', "", "stays in the driver session (the chair)"),
    ('role = "nope"', "", "no role 'nope'"),
    ('permission_mode = "bypassPermissions"', "", "looser than the role's"),
])
def test_job_overrides_stay_within_the_role(tmp_path, cfg_file, agent, needs, msg):
    repo = make_repo(tmp_path)
    with pytest.raises(lanes.LaneError, match=__import__("re").escape(msg)):
        lanes.load_job(job_file(repo, agent, needs))


def test_stricter_choices_and_allowed_secrets_pass(tmp_path, cfg_file):
    repo = make_repo(tmp_path)
    job = lanes.load_job(job_file(repo, 'permission_mode = "plan"\nallowed_tools = ["Bash(make check)"]\n'
                                        'disallowed_tools = ["Bash(curl:*)"]', 'secrets = ["GH_TOKEN"]'))
    a = job["agent"]
    assert a["permission_mode"] == "plan" and a["allowed_tools"] == ["Bash(make check)"]
    assert a["disallowed_tools"] == ["Bash(git push:*)", "WebFetch", "Bash(curl:*)"]


def test_a_brief_that_only_runs_the_tests_is_refused(tmp_path, cfg_file):
    repo = make_repo(tmp_path)
    for brief in ("Run the tests.", "please run the full test suite and report", "Run pytest"):
        with pytest.raises(lanes.LaneError, match="only asks to run the tests"):
            lanes.load_job(job_file(repo, 'role = "implement"', brief=brief))
    # Fixing what fails is work.
    lanes.load_job(job_file(repo, 'role = "implement"', brief="Run the tests and fix whatever fails in export.py"))


def test_policy_needs_its_own_command(tmp_path, cfg_file):
    repo = make_repo(tmp_path)
    with pytest.raises(lanes.LaneError, match="remove `command`"):
        lanes.load_job(job_file(repo, 'role = "implement"', extra='command = "claude -p hi --model opus"\n'))


def test_role_without_a_policy_file_uses_the_builtin(tmp_path, cfg_file):
    repo = make_repo(tmp_path, policy=None)
    job = lanes.load_job(job_file(repo, 'role = "implement"'))
    assert job["agent"]["policy"].startswith("built in") and "--max-budget-usd 5" in job["command"]
    with pytest.raises(lanes.LaneError, match="doesn't allow model"):
        lanes.load_job(job_file(repo, 'role = "implement"\nmodel = "claude-opus-5-5"'))
    # No role, no policy: any known model, but the built-in implement caps.
    job = lanes.load_job(job_file(repo, 'model = "opus"'))
    assert "role" not in job["agent"] and "--model opus" in job["command"]
    assert "--max-budget-usd 5" in job["command"] and "--max-turns 80" in job["command"]
    assert "--permission-mode acceptEdits" in job["command"]
    assert "--max-budget-usd 2" in lanes.load_job(job_file(repo, 'max_budget_usd = 2'))["command"]
    assert "--permission-mode plan" in lanes.load_job(job_file(repo, 'permission_mode = "plan"'))["command"]
    with pytest.raises(lanes.LaneError, match="isn't a model id fleet knows"):
        lanes.load_job(job_file(repo, 'model = "gpt-5"'))
    with pytest.raises(lanes.LaneError, match="above the budget of 5"):
        lanes.load_job(job_file(repo, 'max_budget_usd = 20'))
    with pytest.raises(lanes.LaneError, match="above the turn limit of 80"):
        lanes.load_job(job_file(repo, 'max_turns = 200'))
    with pytest.raises(lanes.LaneError, match="looser than 'acceptEdits'"):
        lanes.load_job(job_file(repo, 'permission_mode = "auto"'))


# ---------- bypass ----------

BYPASS_POLICY = POLICY.replace('permission_mode = "acceptEdits"', 'permission_mode = "bypassPermissions"', 1)


def test_bypass_needs_the_job_or_the_driver_and_the_policy_can_forbid(tmp_path, cfg_file):
    repo = make_repo(tmp_path, BYPASS_POLICY)
    with pytest.raises(lanes.LaneError, match="allow_bypass = true in fleet.toml"):
        lanes.load_job(job_file(repo, 'role = "implement"'))
    assert "bypassPermissions" in lanes.load_job(job_file(repo, 'role = "implement"\nallow_bypass = true'))["command"]
    cfg_file("[agent]\nallow_bypass = true\n")
    assert "bypassPermissions" in lanes.load_job(job_file(repo, 'role = "implement"'))["command"]
    # The repo's policy says no: nothing overrides it.
    forbid = make_repo(tmp_path, "allow_bypass = false\n" + BYPASS_POLICY.replace(
        'permission_mode = "bypassPermissions"', 'permission_mode = "acceptEdits"'), name="forbid")
    raw = agents.load(str(forbid))
    ok, why = agents.bypass_ok(raw, raw.roles["implement"], True, True)
    assert not ok and "forbids it" in why
    # A hand-written bypass command without an [agent] role: the driver opt-in is enough, as allow_bypass was.
    legacy = make_repo(tmp_path, None, name="legacy")
    (legacy / "job.toml").write_text('repo = "."\ncommand = "claude -p x --dangerously-skip-permissions"\n')
    assert lanes.load_job(legacy / "job.toml")["command"].endswith("--dangerously-skip-permissions")
    with pytest.raises(lanes.LaneError, match="forbids it"):
        (forbid / "job.toml").write_text('repo = "."\ncommand = "claude -p x --dangerously-skip-permissions"\n')
        lanes.load_job(forbid / "job.toml")


def test_dispatch_rechecks_the_policy_and_the_built_command(tmp_path, cfg_file, monkeypatch):
    monkeypatch.delenv("FLEET_LANE", raising=False)
    repo = make_repo(tmp_path)
    job = {**lanes.load_job(job_file(repo, 'role = "implement"')), "repo": str(repo)}
    tampered = {**job, "command": job["command"].replace("claude-sonnet-5-5", "claude-fable-5-2")}
    with pytest.raises(lanes.LaneError, match="doesn't match"):
        lanes.dispatch(config.load(), tampered, "w1")
    over = {**job, "agent": {**job["agent"], "max_budget_usd": 99}}
    with pytest.raises(lanes.LaneError, match="above the role's budget"):
        lanes.dispatch(config.load(), over, "w1")
    # A plain command that starts a headless Claude in a repo with a policy goes through [agent] instead.
    with pytest.raises(lanes.LaneError, match="use an \\[agent\\] table"):
        lanes.dispatch(config.load(), {"command": "claude -p 'fix it' --model opus", "repo": str(repo)}, "w1")


# ---------- scoped secrets ----------

def test_payload_for_an_agent_lane_scopes_secrets():
    data = lanes._payload("STUB", None, ["GH_TOKEN"], None, None, None,
                          scoped=(["CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN"], "claude -p hi"))
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = set(tar.getnames())
        assert {"cmd.sh", "cmd-scoped.sh", "scoped", "secrets"} <= names
        assert tar.extractfile("scoped").read().decode().split() == ["CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN"]
        assert tar.extractfile("cmd.sh").read() == b"STUB\n"


def test_old_runner_refuses_a_scoped_lane():
    # cmd.sh of a scoped lane is what an old runner (which knows nothing of `scoped`) runs.
    stub = lanes.SCOPED_STUB
    res = subprocess.run(["sh", "-c", stub], capture_output=True, text=True)
    assert res.returncode == 78 and "fleet up" in res.stderr


def test_env_file_skips_secrets_in_a_scoped_lane():
    from fleet_lib import specs
    assert 'FLEET_SECRETS_SCOPED' in specs.ENV_FILE
    boot = (ROOT / "bootstrap.sh").read_text()
    assert specs.ENV_FILE.strip() in boot  # bootstrap.sh writes the same file


def test_placement_skips_runners_without_scoped_secrets():
    needs = place.Needs.from_dict({})
    needs.scoped_secrets = True
    d = place.place(needs, [view("old", lane_features=[]), view("new", lane_features=["scoped-secrets"]),
                            view("unknown")])
    assert d.host in ("new", "unknown") and "predates scoped secrets" in d.rejected["old"]


def test_probe_reads_runner_features():
    p = probe.parse_probe("lane_runner=1\nlane_features=scoped-secrets payload-files\n", [])
    assert p["lane_features"] == ["scoped-secrets", "payload-files"]
    assert probe.parse_probe("lane_runner=1\n", []).get("lane_features") is None


FAKE_CLAUDE = """#!/bin/sh
for n in GH_TOKEN CLAUDE_CODE_OAUTH_TOKEN OTHER_SECRET DOPPLER_TOKEN; do
  eval "v=\\${$n:-}"; if [ -n "$v" ]; then echo "has $n"; else echo "no $n"; fi
done
"""


def _secrets_worker(worker, extra_env: str = ""):
    home = worker.parent / "hosts" / "w1"
    (home / ".fleet" / "secrets.env").write_text(
        "export GH_TOKEN=gh-value\nexport CLAUDE_CODE_OAUTH_TOKEN=tok\nexport OTHER_SECRET=nope\n")
    from fleet_lib import specs
    (home / ".fleet" / "env").write_text(specs.ENV_FILE + extra_env)
    (home / ".zshenv").write_text('. "$HOME/.fleet/env"\n')
    (home / ".bash_profile").write_text('. "$HOME/.fleet/env"\n')
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "claude").write_text(FAKE_CLAUDE)
    (bin_dir / "claude").chmod(0o755)
    return home


@needs_tmux
def test_agent_lane_sees_only_its_named_secrets(worker, cfg_file, monkeypatch, capsys):
    from fleet_lib import wait
    home = _secrets_worker(worker)
    (worker / "brief.md").write_text("Add the export endpoint.\n")
    (worker / "job.toml").write_text('title = "agent"\nrepo = "."\nbrief = "brief.md"\n[agent]\nmodel = "sonnet"\n'
                                      '[needs]\nsecrets = ["GH_TOKEN"]\n')
    git(worker, "add", "-A")
    git(worker, "commit", "-qm", "job")
    # The runner process itself has every secret in its environment (as one started over SSH would).
    monkeypatch.setenv("OTHER_SECRET", "leaked-from-ssh-env")
    monkeypatch.setattr(probe, "cached", lambda cfg, *a: [view("w1", lanes_running=0, docker=False,
                                                                secrets={"GH_TOKEN": "env"})])
    rc = cli.main(["run", "--wait", "--interval", "0.2", str(worker / "job.toml")])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "has GH_TOKEN" in out and "has CLAUDE_CODE_OAUTH_TOKEN" in out
    assert "no OTHER_SECRET" in out and "no DOPPLER_TOKEN" in out
    # A plain lane is unchanged: it still gets the whole file.
    (worker / "plain.toml").write_text('repo = "."\ncommand = "echo other=${OTHER_SECRET:-unset}"\n')
    git(worker, "add", "-A")
    git(worker, "commit", "-qm", "plain")
    rc = cli.main(["run", "--wait", "--interval", "0.2", str(worker / "plain.toml")])
    assert rc == 0 and "other=nope" in capsys.readouterr().out
    assert home.exists()


@needs_tmux
def test_scoped_lane_refused_when_the_worker_env_file_is_old(worker, cfg_file, monkeypatch, capsys):
    home = _secrets_worker(worker)
    (home / ".fleet" / "env").write_text('if [ -f "$HOME/.fleet/secrets.env" ]; then . "$HOME/.fleet/secrets.env"; fi\n')
    (worker / "brief.md").write_text("Add the export endpoint.\n")
    (worker / "job.toml").write_text('title = "agent"\nrepo = "."\nbrief = "brief.md"\n[agent]\nmodel = "sonnet"\n')
    git(worker, "add", "-A")
    git(worker, "commit", "-qm", "job")
    monkeypatch.setattr(probe, "cached", lambda cfg, *a: [view("w1", lanes_running=0)])
    rc = cli.main(["run", "--wait", "--interval", "0.2", str(worker / "job.toml")])
    out = capsys.readouterr().out
    assert rc == 78 and "run `fleet up`" in out and "has " not in out


# ---------- audit drafts, roles shows ----------

def test_audit_drafts_a_policy_when_the_repo_has_none(tmp_path, cfg_file):
    repo = make_repo(tmp_path, policy=None)
    (repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (repo / "uv.lock").write_text("")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text("def test_x():\n    pass\n")
    (repo / "docker-compose.yml").write_text("services: {}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "py")
    r = audit.audit(str(repo), use_gh=False)
    pol = r["agent_policy"]
    assert pol["present"] is False and pol["path"].endswith(".fleet/agents.toml")
    p = agents.parse(pol["draft"], "draft")
    assert p.roles["test"].run == "fleet-test" and p.roles["test"].runner == "uv run pytest"
    assert p.roles["test"].needs == {"docker": True}
    assert p.roles["implement"].model == "claude-sonnet-5-5" and p.roles["implement"].max_budget_usd == 5
    assert p.roles["plan"].run == "chair" and p.roles["review"].run == "chair"
    assert not (repo / ".fleet" / "agents.toml").exists()  # never written by the audit
    # With a committed policy, no draft.
    with_policy = make_repo(tmp_path, name="withp")
    r = audit.audit(str(with_policy), use_gh=False)
    assert r["agent_policy"]["present"] is True and r["agent_policy"]["draft"] is None


def test_audit_cli_prints_the_draft(tmp_path, cfg_file, monkeypatch, capsys):
    repo = make_repo(tmp_path, policy=None)
    monkeypatch.chdir(repo)
    assert cli.main(["audit", "--no-gh"]) == 0
    out = capsys.readouterr().out
    assert "No .fleet/agents.toml" in out and "[roles.implement]" in out and "only with the user's OK" in out


def test_roles_shows_the_effective_policy(tmp_path, cfg_file, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    assert cli.main(["roles", "--policy"]) == 0
    out = capsys.readouterr().out
    assert "implement" in out and "claude-sonnet-5-5" in out and "$5" in out and "chair" in out
    assert cli.main(["roles", "--json"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["policy"]["roles"]["implement"]["max_budget_usd"] == 5
    none = make_repo(tmp_path, policy=None, name="none")
    monkeypatch.chdir(none)
    assert cli.main(["roles", "--policy"]) == 0
    assert "no .fleet/agents.toml" in capsys.readouterr().out.lower()


def test_fleet_test_takes_runner_and_needs_from_the_policy(tmp_path, cfg_file, monkeypatch):
    import argparse
    from fleet_lib import testrun
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    run = testrun.Run(argparse.Namespace(pytest_args=[], runner=None, junitxml=None, timeout=None, docker=False,
                                         secret=["X"]))
    assert run.runner == ["uv", "run", "--group", "dev", "pytest"]
    assert run.needs == {"docker": True, "secrets": ["DATABASE_URL", "X"]}
    assert os.path.isdir(run.dir)
    shutil.rmtree(run.dir)
