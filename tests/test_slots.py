"""Warm slots (~/.fleet/slots/<repo>/<n>), the lane-pre/lane-post hooks, and `fleet gc`, on the real lane runner."""

import json
import subprocess
import time
from pathlib import Path

import pytest

from fleet_lib import cli, config, gc, lanes, slots
from test_offload import ROOT, _wait, needs_tmux, worker  # noqa: F401  (fixture)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def commit(repo: Path, files: dict[str, str], msg: str = "c") -> None:
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        if name.endswith(".sh"):
            p.chmod(0o755)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", msg)


def _exec(*argv):
    return cli.main(["exec", "--interval", "0.2", "--host", "w1", *argv])


def _config(tmp_path, monkeypatch, extra: str) -> None:
    toml = tmp_path / "fleet.toml"
    toml.write_text((ROOT / "fleet.toml").read_text() + "\n" + extra)
    monkeypatch.setenv("FLEET_CONFIG", str(toml))


@pytest.fixture
def home(worker, tmp_path):
    return tmp_path / "hosts" / "w1"


WARMUP = ('if [ -d .venv ]; then echo "warm"; else echo "warming up"; sleep 1; mkdir .venv; fi; '
          'echo "at=$FLEET_WORKTREE slot=$FLEET_SLOT"; ls')


# ---------- settings ----------

def test_slot_count_and_keep_list(tmp_path, monkeypatch):
    cfg = config.load()
    assert slots.count(cfg, "web", "nowhere") == slots.DEFAULT_CAPACITY  # no `fleet up` record yet
    config.HOSTS.mkdir(parents=True, exist_ok=True)
    (config.HOSTS / "big.json").write_text(json.dumps({"profile": {"lanes": 14, "role": "worker"}}))
    (config.HOSTS / "small.json").write_text(json.dumps({"profile": {"lanes": 2, "role": "worker"}}))
    try:
        assert slots.count(cfg, "web", "big") == 8 and slots.count(cfg, "web", "small") == 2
        cfg.repos = {"web": {"slots": False}, "api": {"slots": 3, "keep": ["data/cache"]}, "bad": {"slots": "lots"}}
        assert slots.count(cfg, "web", "big") == 0 and slots.count(cfg, "api", "big") == 3
        with pytest.raises(slots.SlotError):
            slots.count(cfg, "bad", "big")
        assert slots.keep_list(cfg, "api")[-1] == "data/cache" and ".venv" in slots.keep_list(cfg, "api")
        conf = slots.lane_conf(cfg, "api", "big", 6)
        assert conf.startswith("cpus=6\nslots=3\nkeep=.venv\n") and "keep=data/cache\n" in conf
        assert slots.lane_conf(cfg, "web", "big", 1) == "cpus=1\nslots=0\n"
        cfg.slots = False
        assert slots.count(cfg, "other", "big") == 0
    finally:
        for n in ("big", "small"):
            (config.HOSTS / f"{n}.json").unlink()


# ---------- slots end to end ----------

@needs_tmux
def test_second_exec_reuses_the_slot_and_skips_setup(worker, home, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    commit(worker, {".gitignore": ".venv/\n*.log\n"})
    assert _exec("--id", "s1", "--", WARMUP + "; echo junk > junk.log; mkdir -p build; echo b > build/out") == 0
    first = capsys.readouterr().out
    slot = home / ".fleet" / "slots" / "repo" / "1"
    assert "warming up" in first and f"at={slot} slot=1" in first
    # Your working tree changes between runs; the slot is reset to the new snapshot.
    (worker / "a.txt").write_text("edited\n")
    assert _exec("--id", "s2", "--", WARMUP + "; cat a.txt") == 0
    second = capsys.readouterr().out
    assert "warm\n" in second and "warming up" not in second and f"at={slot} slot=1" in second
    assert "edited" in second
    assert "junk.log" not in second and not (slot / "build").exists()  # untracked and ignored files go, .venv stays
    assert (slot / ".venv").is_dir()
    assert not (slot / "1.lock").exists() and not (slot.parent / "1.lock").exists()  # exec cleanup released it
    assert not (home / ".fleet" / "work" / "s1").exists()
    for lid in ("s1", "s2"):
        assert lanes.get(lid)["state"] == "collected" and lanes.get(lid)["slot"] == "1"


@needs_tmux
def test_keep_list_from_config_and_repo(worker, home, tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, '[repos.repo]\nkeep = ["data/cache"]\n')
    # Kept paths are ignored ones: anything else the lane leaves is committed to its branch, then reset away.
    commit(worker, {".fleet/keep": "# mine\n  models/  \n\n", ".gitignore": "data/\nmodels/\nother/\n"})
    cfg = config.load()
    for lid, cmd in (("k1", "mkdir -p data/cache models other && touch data/cache/x models/y other/z data/w"),
                     ("k2", "ls -R data models other 2>&1 | tr '\\n' ' '; echo")):
        lanes.dispatch(cfg, {"title": lid, "repo": str(worker), "command": cmd}, "w1", "t", lid)
        assert _wait(cfg, lid, {"done", "failed"})["state"] in ("done", "failed")
        lanes.collect(cfg, lid, clean=True)
    slot = home / ".fleet" / "slots" / "repo" / "1"
    assert (slot / "data" / "cache" / "x").exists() and (slot / "models" / "y").exists()
    assert not (slot / "other").exists() and not (slot / "data" / "w").exists()


@needs_tmux
def test_slots_off_uses_a_fresh_worktree(worker, home, tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch, "[repos.repo]\nslots = false\n")
    monkeypatch.chdir(worker)
    assert _exec("--id", "f1", "--keep", "--", 'echo "at=$FLEET_WORKTREE slot=[$FLEET_SLOT]"') == 0
    assert f"at={home / '.fleet' / 'work' / 'f1'} slot=[]" in capsys.readouterr().out
    assert not (home / ".fleet" / "slots").exists()
    lanes.collect(config.load(), "f1", clean=True)
    assert not (home / ".fleet" / "work" / "f1").exists()


@needs_tmux
def test_busy_slots_fall_back_to_a_fresh_worktree_and_finished_lanes_give_theirs_up(worker, home, tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, "[repos.repo]\nslots = 1\n")
    cfg = config.load()
    run = lambda lid, cmd: lanes.dispatch(cfg, {"title": lid, "repo": str(worker), "command": cmd}, "w1", "t", lid)  # noqa: E731
    run("b1", "sleep 3")
    run("b2", "true")  # slot 1 is busy: a fresh worktree
    _wait(cfg, "b2", {"done"})
    status = lambda lid: (home / ".fleet" / "lanes" / lid / "status").read_text()  # noqa: E731
    assert "slot=1\n" in status("b1") and "worktree=" + str(home / ".fleet" / "work" / "b2") in status("b2")
    _wait(cfg, "b1", {"done"})
    # b1 finished but was never cleaned: it holds slot 1 only until another lane needs it.
    run("b3", "true")
    _wait(cfg, "b3", {"done"})
    lock = home / ".fleet" / "slots" / "repo" / "1.lock"
    assert "slot=1\n" in status("b3") and lock.read_text().strip() == "b3"
    lanes.collect(cfg, "b1", clean=True)  # no longer the holder: its clean leaves b3's lock alone
    assert lock.read_text().strip() == "b3"
    assert git(home / ".fleet" / "repos" / "repo.git", "for-each-ref", "--format=%(refname:short)",
               "refs/heads/lane/").split() == ["lane/b1", "lane/b2", "lane/b3"]
    lanes.collect(cfg, "b3", clean=True)
    assert not lock.exists() and (home / ".fleet" / "slots" / "repo" / "1" / "a.txt").exists()


# ---------- hooks ----------

HOOKS = {
    ".fleet/lane-pre.sh": 'echo "pre slot=$FLEET_SLOT lane=$FLEET_LANE cpus=$FLEET_CPUS"\n[ -f fail-pre ] && exit 9\ntrue\n',
    ".fleet/lane-post.sh": 'echo "post rc=$FLEET_RC slot=$FLEET_SLOT lane=$FLEET_LANE" | tee -a "$HOME/post.log"\n',
}


@needs_tmux
def test_hooks_run_around_the_command_and_post_runs_on_failure(worker, home, monkeypatch, capsys):
    commit(worker, HOOKS)
    monkeypatch.chdir(worker)
    assert _exec("--id", "h1", "--cpus", "3", "--", "echo cmd; exit 4") == 4
    out = capsys.readouterr().out
    assert out.index("pre slot=1 lane=h1 cpus=3") < out.index("cmd") < out.index("post rc=4 slot=1 lane=h1")
    (worker / "fail-pre").write_text("")
    assert _exec("--id", "h2", "--", "echo should-not-run") == 9
    out = capsys.readouterr().out
    assert "should-not-run" not in out and "lane-pre.sh exited 9" in out and "post rc=9" in out
    assert (home / "post.log").read_text().count("post rc=") == 2


@needs_tmux
def test_post_hook_runs_when_the_lane_is_stopped(worker, home):
    commit(worker, {".fleet/lane-post.sh": 'sleep 1; echo "torn down rc=$FLEET_RC" > "$HOME/teardown"\n'})
    cfg = config.load()
    lanes.dispatch(cfg, {"title": "st", "repo": str(worker), "command": "echo started; sleep 30"}, "w1", "t", "st1")
    _wait(cfg, "st1", {"running"})
    time.sleep(1)
    lease = lanes.stop(cfg, "st1")
    assert lease["state"] == "stopped"
    assert (home / "teardown").read_text().startswith("torn down rc=")


# ---------- fleet gc ----------

FAKE_DOCKER = r"""#!/bin/bash
# ps rows in $HOME/compose.tsv: project<TAB>working_dir<TAB>container id
echo "$*" >> "$HOME/docker.calls"
rows="$HOME/compose.tsv"
case "$1" in
  ps)
    want=""
    for a in "$@"; do case "$a" in label=com.docker.compose.project=*) want="${a#label=com.docker.compose.project=}" ;; esac; done
    quiet=0; for a in "$@"; do [ "$a" = -aq ] && quiet=1; done
    fmt_wd=0; for a in "$@"; do case "$a" in *project.working_dir*) fmt_wd=1 ;; esac; done
    fmt_both=0; for a in "$@"; do case "$a" in *'"com.docker.compose.project"}}'*) fmt_both=1 ;; esac; done
    while IFS="$(printf '\t')" read -r p w id; do
      [ -n "$want" ] && [ "$p" != "$want" ] && continue
      if [ "$quiet" = 1 ]; then echo "$id"
      elif [ "$fmt_both" = 1 ]; then printf '%s\t%s\n' "$p" "$w"
      elif [ "$fmt_wd" = 1 ]; then echo "$w"; fi
    done < "$rows" ;;
  rm) shift 2; for id in "$@"; do grep -v "	$id\$" "$rows" > "$rows.n"; mv "$rows.n" "$rows"; done ;;
  *) ;;
esac
"""


def _fake_docker(tmp_path, monkeypatch, home, rows):
    fake = tmp_path / "fakebin"
    fake.mkdir(exist_ok=True)
    (fake / "docker").write_text(FAKE_DOCKER)
    (fake / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{subprocess.os.environ['PATH']}")
    (home / "compose.tsv").write_text("".join(f"{p}\t{w}\t{i}\n" for p, w, i in rows))


def test_gc_plan_rules():
    now = time.time()
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 10 * 86400))
    new = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600))
    scan = gc.parse_scan("\n".join([
        "lane\told\tdone\t\t\trepo\tlane/old\t2", "lane\tnew\tdone\t\t\trepo\tlane/new\t",
        "lane\tlive\trunning\t\t\trepo\tlane/live\t1", "lane\tstranger\tdone\t\t\trepo\tlane/stranger\t",
        "branch\trepo\tlane/old", "branch\trepo\tlane/gone", "branch\trepo\tmain",
        "compose\tleaked\t/w/.fleet/work/x",
    ]))
    leases = {"old": {"state": "collected", "collected": old}, "new": {"state": "collected", "collected": new},
              "live": {"state": "running"}, "gone": {"state": "done", "cleaned": old, "ended": old}}
    items = {(i.kind, i.target): i for i in gc.plan("w1", scan, leases, days=7, now=now)}
    assert items[("compose", "leaked")].remove
    assert items[("lane", "old")].remove and "slot 2 of repo" in items[("lane", "old")].detail
    assert not items[("lane", "new")].remove and "under 7" in items[("lane", "new")].why
    assert ("lane", "live") not in items
    assert not items[("lane", "stranger")].remove and "another driver" in items[("lane", "stranger")].why
    assert items[("branch", "repo lane/old")].remove and items[("branch", "repo lane/gone")].remove
    assert ("branch", "repo main") not in items


@needs_tmux
def test_gc_removes_only_fleet_leftovers_and_only_with_yes(worker, home, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    assert _exec("--id", "g1", "--", "true") == 0
    assert _exec("--id", "g2", "--", "true") == 0
    fleet_dir = home / ".fleet"
    _fake_docker(tmp_path, monkeypatch, home, [
        ("lanegone", f"{fleet_dir}/work/g9", "c1"),           # a worktree that was removed: leaked
        ("laneslot", f"{fleet_dir}/slots/repo/1", "c2"),        # the slot is still there: in use, kept
        ("mine", str(tmp_path / "Dev" / "app"), "c3"),          # the user's own stack, gone dir or not: never
        ("mixed", f"{fleet_dir}/work/g8", "c4"), ("mixed", str(tmp_path / "Dev" / "x"), "c5"),
    ])
    # Age g1's lease past the cutoff; g2 stays recent.
    lease = lanes.get("g1")
    lease["collected"] = lease["cleaned"] = "2020-01-01T00:00:00Z"
    lanes.save(lease)

    assert cli.main(["gc", "--json"]) == 0
    r = json.loads(capsys.readouterr().out)
    marked = {(i["kind"], i["target"]) for i in r["items"] if i["remove"]}
    assert marked == {("compose", "lanegone"), ("branch", "repo lane/g1")}
    assert r["dry_run"] and "rm -f" not in (home / "docker.calls").read_text()
    assert git(fleet_dir / "repos" / "repo.git", "for-each-ref", "--format=%(refname:short)", "refs/heads/lane/").split() == ["lane/g1", "lane/g2"]

    # The runner refuses a project with any container outside ~/.fleet, whatever the driver asks.
    from fleet_lib import remote
    res = remote.run("w1", [config.LANE_BIN, "gc-compose", "mixed"])
    assert res.returncode != 0 and b"outside ~/.fleet" in res.stderr
    res = remote.run("w1", [config.LANE_BIN, "gc-compose", "laneslot"])
    assert res.returncode != 0 and b"still exists" in res.stderr

    assert cli.main(["gc", "--yes", "--dry-run"]) == 0  # --dry-run wins
    assert "rm -f" not in (home / "docker.calls").read_text()
    capsys.readouterr()
    assert cli.main(["gc", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "lanegone" in out and "[removed]" in out
    assert "rm -f -v c1" in (home / "docker.calls").read_text()
    left = (home / "compose.tsv").read_text()
    assert "lanegone" not in left and "mine" in left and "mixed" in left and "laneslot" in left
    assert git(fleet_dir / "repos" / "repo.git", "for-each-ref", "--format=%(refname:short)", "refs/heads/lane/").split() == ["lane/g2"]
    assert (fleet_dir / "slots" / "repo" / "1").is_dir()  # slots stay: they're the cache


def test_doctor_reports_leaks(worker, home, tmp_path, monkeypatch):
    from fleet_lib import doctor
    _fake_docker(tmp_path, monkeypatch, home, [("lanegone", f"{home}/.fleet/work/z", "c1")])
    view = {"name": "w1", "reachable": True, "lane_runner": True}
    found = doctor.check_leaks(config.load(), [view])
    assert len(found) == 1 and found[0].check == "leaked compose stacks" and "lanegone" in found[0].detail
    assert "fleet gc --host w1" in found[0].fix


def test_warm_slots_example(tmp_path):
    ex = ROOT / "examples" / "warm-slots"
    for hook in ("lane-pre.sh", "lane-post.sh"):
        assert subprocess.run(["sh", "-n", str(ex / ".fleet" / hook)]).returncode == 0
    import importlib.util
    spec = importlib.util.spec_from_file_location("stacks", ex / "tools" / "stacks.py")
    stacks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stacks)
    a = stacks.identity(Path("/Users/me/.fleet/slots/app/1"))
    assert a == stacks.identity(Path("/Users/me/.fleet/slots/app/1"))  # same slot, same stack
    b = stacks.identity(Path("/Users/me/.fleet/slots/app/2"))
    assert a["COMPOSE_PROJECT_NAME"] != b["COMPOSE_PROJECT_NAME"] and a["DB_PORT"] != b["DB_PORT"]
    assert a["COMPOSE_PROJECT_NAME"].startswith("app-") and 20000 <= int(a["DB_PORT"]) < 24000
