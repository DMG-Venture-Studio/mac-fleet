"""A worker with claude_max_pct starts no Claude job once the account has used that much of a plan limit.
`claude` is a stand-in throughout: no test reads the real account."""

import json
import os
import shutil
import subprocess
import time

import pytest

from fleet_lib import config, lanes, mesh, place, probe
from fleet_lib.place import Needs
from test_lane_env import new_repo
from test_offload import view
from timing import within

CLAUDE = """#!/bin/bash
d="$(cd "$(dirname "$0")" && pwd)"
echo "$*" >> "$d/claude-calls"
sleep "$(cat "$d/claude-sleep" 2>/dev/null || echo 0)"
cat "$d/claude-says"
"""


def says(limits) -> str:
    rate = None if limits is None else {"limits": [{"kind": k, "percent": v} for k, v in limits.items()]}
    return "not json\n" + json.dumps({"type": "system"}) + "\n" + json.dumps(
        {"type": "assistant", "usage_report": {"rate_limits": rate}}) + "\n" + json.dumps({"type": "result"}) + "\n"


class Mac:
    def __init__(self, home):
        self.home, self.bin = home, home / ".local" / "bin"
        self.bin.mkdir(parents=True)
        (self.bin / "claude").write_text(CLAUDE)
        (self.bin / "claude").chmod(0o755)
        self.uses(weekly_all=20)

    def uses(self, **limits):
        (self.bin / "claude-says").write_text(says(limits))

    def calls(self) -> int:
        p = self.bin / "claude-calls"
        return len(p.read_text().splitlines()) if p.exists() else 0

    def check(self, *args) -> dict:
        res = subprocess.run([str(self.home / ".fleet/bin/lane"), "claude-check", *args], capture_output=True, text=True,
                             timeout=60, env={**os.environ, "HOME": str(self.home)})
        assert res.returncode == 0, res.stderr
        return probe.parse_claude(probe.parse_kv(res.stdout))

    def age(self, seconds):
        p = self.home / ".fleet" / "claude-state"
        rest = p.read_text().splitlines()[1:]
        p.write_text("\n".join([f"claude_epoch={int(time.time()) - seconds}", *rest]) + "\n")


@pytest.fixture
def mac(tmp_path, monkeypatch):
    home = tmp_path / "hosts" / "w1"
    monkeypatch.setenv("FLEET_TRANSPORT", "local")
    monkeypatch.setenv("FLEET_FAKE_HOME", str(home.parent))
    monkeypatch.setattr(mesh, "KNOWN", tmp_path / "known.json")
    monkeypatch.setattr(config, "LANES", tmp_path / "leases")
    (home / ".fleet" / "bin").mkdir(parents=True)
    shutil.copy(config.ROOT / "worker" / "lane", home / ".fleet" / "bin" / "lane")
    return Mac(home)


@pytest.fixture
def cfg():
    c = config.load(config.DEFAULT_CONFIG)
    c.machines = {"w1": {"claude_max_pct": 50}}
    return c


# ---------- the reading ----------

def test_the_reading_has_both_limits_and_leaves_one_models_limit_out(mac):
    mac.uses(weekly_all=20, session=7.5, weekly_scoped=99)
    u = mac.check("--wait")
    assert (u["weekly"], u["session"], u["why"]) == (20, 7.5, "")


@pytest.mark.parametrize("text", [says(None), says({}), says({"session": 3}), says({"weekly_all": None}), "", "garbage"])
def test_no_weekly_figure_is_unknown_not_zero(mac, text):
    (mac.bin / "claude-says").write_text(text)
    u = mac.check("--wait")
    assert u["weekly"] is None and "no weekly usage" in u["why"]


def test_the_probe_never_waits_for_claude(mac):
    (mac.bin / "claude-sleep").write_text("2")
    assert mac.check()["pending"]
    end = time.time() + 20
    while mac.check()["pending"] and time.time() < end:
        time.sleep(0.2)
    assert mac.check()["weekly"] == 20 and mac.calls() == 1


def test_a_reading_is_reused_for_a_minute_and_dropped_after_ten(mac):
    mac.check("--wait")
    mac.age(30)
    mac.uses(weekly_all=60)
    assert mac.check("--wait")["weekly"] == 20
    mac.age(61)
    assert mac.check("--wait")["weekly"] == 60
    mac.age(601)
    assert mac.check()["pending"]
    mac.check("--wait")  # let the background reading end before the folder goes


def test_a_bounded_command_ends_at_its_limit_and_keeps_its_exit_code():
    text = (config.ROOT / "worker" / "lane").read_text()
    body = text[text.index("bounded() {"):text.index("docker_group()")]
    t = time.time()
    assert subprocess.run(["bash", "-c", body + "\nbounded 1 sleep 20"]).returncode == 124
    within(time.time() - t, 1, "the command is cut at its limit")
    assert subprocess.run(["bash", "-c", body + "\nbounded 5 sh -c 'exit 7'"]).returncode == 7


# ---------- placement ----------

def limited(weekly=None, session=None, **kw):
    return view("w1", claude_max_pct=50, claude_usage={"weekly": weekly, "session": session, "asked": True, **kw})


@pytest.mark.parametrize("v,word,kind", [
    (limited(50), "50% of its weekly limit", "misfit"),
    (limited(10, 50), "50% of its 5-hour limit", "misfit"),
    (limited(why="claude is not installed"), "claude is not installed", "misfit"),
    (limited(pending=True), "being read", "capacity"),
    (view("w1", claude_max_pct=50, claude_usage={"asked": False}), "fleet up", "misfit"),
    (view("w1", claude_max_pct=0, claude_usage={"weekly": 0.0}), "stops at 0%", "misfit"),
])
def test_a_claude_job_is_not_placed(v, word, kind):
    d = place.place(Needs(uses_claude=True), [v])
    assert d.host is None and word in d.rejected["w1"] and d.rejected_kinds["w1"] == kind
    assert place.place(Needs(), [v]).host == "w1"  # other work still goes there


def test_under_the_limit_or_with_none_a_claude_job_is_placed():
    for v in (limited(49.9), limited(10, 49), view("w1")):
        assert place.place(Needs(uses_claude=True), [v]).host == "w1"


@pytest.mark.parametrize("job,yes", [
    ({"agent": {"cli": "claude"}, "command": "x"}, True),
    ({"agent": {"cli": "codex"}, "command": "codex exec hi"}, False),
    ({"needs": {"tools": ["claude"]}, "command": "make review"}, True),
    ({"command": "cd a && claude -p hi"}, True),
    ({"command": "~/.local/bin/claude -p hi"}, True),
    ({"command": "bash -c 'claude --print hi'"}, True),
    ({"command": "pytest tests/test_claude.py"}, False),
    ({"command": "cat .claude/settings.json"}, False),
])
def test_which_jobs_start_claude(job, yes):
    assert lanes.uses_claude(job) is yes


@pytest.mark.parametrize("bad", ['"50"', "true", "-1", "101", "nan"])
def test_a_bad_limit_is_refused(tmp_path, bad):
    f = tmp_path / "fleet.toml"
    f.write_text(f"[machines]\nm2 = {{ claude_max_pct = {bad} }}\n")
    with pytest.raises(ValueError, match="m2: claude_max_pct"):
        config.load(f)


# ---------- driver and worker together ----------

def test_the_probe_carries_the_limit_only_for_a_worker_that_has_one(mac, cfg):
    mac.check("--wait")
    v = probe.probe_host("w1", cfg)
    assert v["reachable"] and v["claude_max_pct"] == 50 and v["claude_usage"]["weekly"] == 20
    cfg.machines = {}
    v = probe.probe_host("w1", cfg)
    assert v["reachable"] and "claude_max_pct" not in v


def test_an_older_lane_runner_is_reachable_and_unknown(mac, cfg):
    (mac.home / ".fleet/bin/lane").write_text("#!/bin/bash\necho usage\nexit 2\n")
    v = probe.probe_host("w1", cfg)
    assert v["reachable"] and "fleet up" in place.claude_reason(v)[0]


def test_dispatch_reads_the_usage_again_and_starts_nothing_over_the_limit(mac, cfg, tmp_path):
    mac.uses(weekly_all=51)
    job = {"repo": str(new_repo(tmp_path / "repo")), "command": "claude -p hi", "title": "t"}
    with pytest.raises(lanes.ClaudeLimitError, match="51% of its weekly limit") as e:
        lanes.dispatch(cfg, job, "w1", "host chosen by caller", "cl-1")
    assert e.value.started is False
    assert not (mac.home / ".fleet" / "lanes" / "cl-1").exists() and not (mac.home / ".fleet" / "repos").exists()


def test_other_jobs_and_unlimited_workers_are_never_asked(mac, cfg):
    lanes.check_claude_limit(cfg, {"command": "make test"}, "w1")
    lanes.check_claude_limit(cfg, {"command": "claude -p hi"}, "w2")
    assert mac.calls() == 0
    lanes.check_claude_limit(cfg, {"command": "claude -p hi"}, "w1")  # 20%: allowed
    assert mac.calls() == 1
