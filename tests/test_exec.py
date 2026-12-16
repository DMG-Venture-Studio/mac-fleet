"""`fleet exec`: working-tree snapshots that touch nothing, quoting, placement, --pull, on the real lane runner."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from fleet_lib import cli, config, exec_, lanes, wait
from fleet_lib.place import Decision, Needs, place
from test_offload import needs_tmux, view, worker  # noqa: F401  (fixture)
from test_run_wait import _hook_sleep


def git(repo, *args, **kw):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, **kw).stdout


def _exec(*argv):
    return cli.main(["exec", "--interval", "0.2", *argv])


def _state(repo: Path) -> dict:
    """Everything a snapshot must leave alone: refs, reflogs, the index, the stash, HEAD and every file."""
    gd = Path(git(repo, "rev-parse", "--absolute-git-dir").strip())
    files = {}
    for p in sorted(repo.rglob("*")):
        if ".git" in p.relative_to(repo).parts or not p.is_file():
            continue
        files[str(p.relative_to(repo))] = hashlib.sha256(p.read_bytes()).hexdigest()
    logs = {str(p.relative_to(gd)): p.read_bytes() for p in sorted((gd / "logs").rglob("*")) if p.is_file()}
    return {
        "index": (gd / "index").read_bytes(),
        "HEAD": (gd / "HEAD").read_bytes(),
        "refs": git(repo, "for-each-ref", "--format=%(refname) %(objectname)"),
        "packed": (gd / "packed-refs").read_bytes() if (gd / "packed-refs").exists() else b"",
        "stash": git(repo, "stash", "list", "--format=%H %gs"),
        "logs": logs,
        "files": files,
    }


@pytest.fixture
def messy(worker):
    """The worker repo with one of everything: staged, unstaged, untracked, ignored, deleted, a stash."""
    r = worker
    (r / "gone.txt").write_text("delete me\n")
    (r / ".gitignore").write_text("*.log\n")
    git(r, "add", "gone.txt", ".gitignore")
    git(r, "commit", "-qm", "more")
    (r / "a.txt").write_text("stashed\n")
    git(r, "stash", "push", "-q", "-m", "someone else's")
    (r / "staged.txt").write_text("staged\n")
    git(r, "add", "staged.txt")
    (r / "a.txt").write_text("edited, not staged\n")
    (r / "new dir").mkdir()
    (r / "new dir" / "untracked.txt").write_text("untracked\n")
    (r / "build.log").write_text("ignored\n")
    (r / "gone.txt").unlink()
    return r


def test_snapshot_leaves_refs_index_stash_and_files_untouched(messy):
    before = _state(messy)
    head = git(messy, "rev-parse", "HEAD").strip()
    sha, changed = exec_.snapshot(str(messy))
    assert _state(messy) == before
    assert changed and git(messy, "rev-parse", f"{sha}^").strip() == head
    tree = set(git(messy, "ls-tree", "-r", "--name-only", sha).split("\n")) - {""}
    assert tree == {".gitignore", "a.txt", "staged.txt", "new dir/untracked.txt"}
    assert git(messy, "show", f"{sha}:a.txt") == "edited, not staged\n"
    # No ref, reflog or stash entry points at it: it's a loose, unreachable object.
    assert sha not in git(messy, "for-each-ref", "--format=%(objectname)")
    assert git(messy, "branch", "--contains", sha) == ""


def test_snapshot_of_a_clean_tree_is_head(worker):
    before = _state(worker)
    assert exec_.snapshot(str(worker)) == (git(worker, "rev-parse", "HEAD").strip(), False)
    assert _state(worker) == before


def test_snapshot_without_a_commit_or_identity(tmp_path, monkeypatch):
    repo = tmp_path / "fresh"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "x.txt").write_text("x\n")
    monkeypatch.setenv("HOME", str(tmp_path))  # no global user.name / user.email
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    sha, changed = exec_.snapshot(str(repo))
    assert changed and git(repo, "ls-tree", "--name-only", sha) == "x.txt\n"
    assert git(repo, "rev-list", "--parents", "-n1", sha).split() == [sha]
    assert git(repo, "status", "--porcelain") == "?? x.txt\n"


@pytest.mark.parametrize("argv,line", [
    (["--", "make test && echo $HOME"], "make test && echo $HOME"),  # one argument: a shell line, as written
    (["pytest", "-k", "a and b"], "pytest -k 'a and b'"),            # several: an exact argv
    (["printf", "%s|", "it's", "$HOME"], "printf '%s|' 'it'\"'\"'s' '$HOME'"),
])
def test_join_command(argv, line):
    assert exec_.join_command(argv) == line


@pytest.mark.parametrize("argv", [[], ["--"], ["--", " "]])
def test_join_command_needs_a_command(argv):
    with pytest.raises(ValueError):
        exec_.join_command(argv)


@pytest.mark.parametrize("cmd,docker", [
    ("docker build .", True), ("docker compose up --wait", True), ("docker-compose run tests", True),
    ("make test", False), ("uv run pytest tests/test_docker.py", False), ("decompose", False),
])
def test_docker_is_detected(cmd, docker):
    assert exec_.needs_docker(cmd) is docker


def test_job_runs_in_your_subdir_and_always_offloads(worker, monkeypatch):
    (worker / "pkg").mkdir()
    monkeypatch.chdir(worker / "pkg")
    job = exec_.build_job(["--", "docker compose up"])
    assert job["command"] == "cd pkg && docker compose up" and job["needs"] == {"docker": True, "cpus": exec_.DEFAULT_EXEC_CPUS}
    assert job["local"] == {"cwd": str((worker / "pkg").resolve()), "command": "docker compose up"}
    assert job["title"] == "docker compose up" and job["repo"] == git(worker, "rev-parse", "--show-toplevel").strip()
    d = place(Needs.from_dict(job["needs"]), [view("w1")], local_below_min=1e9)
    assert d.host == "w1"  # no est_min, so never "stay local"


# ---------- end to end on the real lane runner ----------

@needs_tmux
def test_exec_runs_the_working_tree_and_exits_with_its_code(messy, monkeypatch, capsys):
    monkeypatch.chdir(messy)
    before = _state(messy)
    cmd = 'cat a.txt staged.txt "new dir/untracked.txt"; ls build.log gone.txt 2>/dev/null; exit 7'
    assert _exec("--host", "w1", "--id", "e1", "--", cmd) == 7
    out, err = capsys.readouterr()
    assert out == "edited, not staged\nstaged\nuntracked\n"
    assert "sending your working tree" in err and "uncommitted changes; the lane got" not in err
    assert _state(messy) == before
    lease = lanes.get("e1")
    assert lease["exec"]["uncommitted"] and lease["base_sha"] == lease["exec"]["snapshot"]


@needs_tmux
def test_exec_quiet_drops_progress_but_keeps_what_needs_acting_on(messy, monkeypatch, capsys):
    """-q: a success prints only the command's output; a failure still says where the kept lane is."""
    monkeypatch.chdir(messy)
    config.load()  # the one-time "created fleet.toml" note isn't progress; get it out of the way
    capsys.readouterr()
    assert _exec("--host", "w1", "-q", "--", "echo ok") == 0
    out, err = capsys.readouterr()
    assert out == "ok\n" and err == ""
    assert _exec("--host", "w1", "-q", "--", "exit 4") == 4
    err = capsys.readouterr().err
    assert "sending your working tree" not in err and "waiting" not in err
    assert "fleet: log: " in err and "kept lane" in err and "(the command failed)" in err


@needs_tmux
def test_exec_quoting(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    monkeypatch.delenv("FLEET_LANE", raising=False)
    # Several arguments arrive as exactly those words; $HOME stays literal.
    assert _exec("--host", "w1", "--id", "q1", "--", "printf", "[%s]", "a b", "it's", '"q"', "$HOME") == 0
    assert capsys.readouterr().out == "[a b][it's][\"q\"][$HOME]"
    # One argument is a shell line run by the worker's shell: $FLEET_LANE expands there, not here.
    assert _exec("--host", "w1", "--id", "q2", "--", 'echo "lane=$FLEET_LANE" && echo \'single $x\'') == 0
    assert capsys.readouterr().out == "lane=q2\nsingle $x\n"


@needs_tmux
def test_exec_from_a_subdir(worker, monkeypatch, capsys):
    (worker / "sub dir").mkdir()
    (worker / "sub dir" / "f.txt").write_text("in sub\n")
    monkeypatch.chdir(worker / "sub dir")
    assert _exec("--host", "w1", "--id", "s1", "--", "cat", "f.txt") == 0
    assert capsys.readouterr().out == "in sub\n"


@needs_tmux
def test_exec_pull_applies_to_the_working_tree_only(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    (worker / "mine.txt").write_text("untracked, mine\n")
    index = (worker / ".git" / "index").read_bytes()
    cmd = "echo changed >> a.txt && echo new > made.txt && printf '\\0\\1' > bin.dat && rm mine.txt"
    assert _exec("--host", "w1", "--id", "p1", "--pull", "--", cmd) == 0
    assert "applied the lane's changes" in capsys.readouterr().err
    assert (worker / "a.txt").read_text() == "base\nchanged\n"
    assert (worker / "made.txt").read_text() == "new\n" and (worker / "bin.dat").read_bytes() == b"\0\1"
    assert not (worker / "mine.txt").exists()
    assert (worker / ".git" / "index").read_bytes() == index  # nothing staged
    assert git(worker, "for-each-ref", "--format=%(refname)").split() == ["refs/heads/" + git(worker, "branch", "--show-current").strip()]
    assert lanes.get("p1")["state"] == "collected"


@needs_tmux
def test_exec_pull_keeps_a_branch_when_it_wont_apply(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    _hook_sleep(monkeypatch, lambda lid: (worker / "a.txt").write_text("edited here meanwhile\n"))
    assert _exec("--host", "w1", "--id", "p2", "--pull", "--json", "--", "sleep 1; echo lane > a.txt") == 0
    r = json.loads(capsys.readouterr().out)
    assert r["pull"]["pulled"] == "branch" and r["pull"]["branch"] == "lane/p2"
    assert (worker / "a.txt").read_text() == "edited here meanwhile\n"
    assert git(worker, "show", "lane/p2:a.txt") == "lane\n"
    assert not git(worker, "for-each-ref", "refs/fleet")


@needs_tmux
def test_exec_pull_skips_a_failed_lane(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    assert _exec("--host", "w1", "--id", "p3", "--pull", "--", "echo x > a.txt; exit 3") == 3
    assert "nothing was pulled" in capsys.readouterr().err
    assert (worker / "a.txt").read_text() == "base\n"


@needs_tmux
def test_exec_ctrl_c_stops_the_lane(worker, monkeypatch):
    monkeypatch.chdir(worker)

    def interrupt(_):
        raise KeyboardInterrupt

    _hook_sleep(monkeypatch, interrupt)
    assert _exec("--host", "w1", "--id", "c1", "--", "sleep 60") == wait.INTERRUPTED
    lease = lanes.get("c1")  # stopped on the worker, then cleaned up there
    assert lease["outcome"] == "stopped" and lease["state"] == "collected" and not _lane_dir(worker, "c1").exists()


def test_exec_placement(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    (worker / "a.txt").write_text("dirty\n")
    seen = []

    def decide(cfg, job, fresh, reserve=None, fast=False):
        seen.append((job, fast))
        return Decision(None, "no host fits", [], {"w1": "on battery"})

    monkeypatch.setattr(cli, "_decide", decide)
    before = _state(worker)
    assert _exec("--remote-only", "--", "docker build .") == wait.NOTHING_FITS
    assert seen[0][0]["needs"] == {"docker": True, "cpus": 4} and seen[0][1] and lanes.all_leases() == []
    assert _state(worker) == before  # no snapshot when nothing was sent
    capsys.readouterr()
    # By default it runs here instead, and --local-ok (the old opt-in) still parses.
    for flags in ([], ["--local-ok"]):
        assert _exec(*flags, "--", 'cat a.txt; echo "local=$FLEET_LOCAL"; exit 4') == 4
        out, err = capsys.readouterr()
        assert out == "dirty\nlocal=1\n"
        assert err == "fleet: no worker fits (w1: on battery); running here instead\n"
    assert _state(worker) == before and lanes.all_leases() == []


def test_exec_dispatch_errors(worker, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    assert _exec("--host", "nope", "--", "true") == wait.DISPATCH_ERROR
    assert _exec("--host", "w1") == wait.DISPATCH_ERROR
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert _exec("--host", "w1", "--json", "--", "true") == wait.DISPATCH_ERROR
    assert json.loads(capsys.readouterr().out)["state"] == "dispatch_error"
    assert config.LANES.exists() is False or lanes.all_leases() == []


# ---------- secrets, cleanup, big untracked files ----------

def _lane_dir(worker, lid):
    return worker.parent / "hosts" / "w1" / ".fleet" / "lanes" / lid


@needs_tmux
def test_exec_secret_reaches_the_command(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    env = worker.parent / "hosts" / "w1" / ".fleet" / "secrets.env"
    env.write_text("export EXEC_TOKEN=s3cret\n")
    env.chmod(0o600)
    assert _exec("--host", "w1", "--id", "k1", "--secret", "EXEC_TOKEN", "--secret", "EXEC_TOKEN", "--",
                 'test "$EXEC_TOKEN" = s3cret && echo ok') == 0
    assert capsys.readouterr().out.endswith("ok\n")
    assert lanes.get("k1")["needs"]["secrets"] == ["EXEC_TOKEN"]
    assert _exec("--host", "w1", "--id", "k2", "--secret", "NOT_THERE", "--", "true") != 0


def test_exec_secret_names_are_checked(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    assert _exec("--host", "w1", "--secret", "bad-name", "--", "true") == wait.DISPATCH_ERROR
    assert "--secret: not valid" in capsys.readouterr().err
    assert exec_.build_job(["true"], secrets=["A", "B", "A"])["needs"]["secrets"] == ["A", "B"]


@needs_tmux
def test_exec_cleans_up_after_success_and_keeps_failures(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    assert _exec("--host", "w1", "--id", "d1", "--", "true") == 0
    assert not _lane_dir(worker, "d1").exists() and lanes.get("d1")["state"] == "collected"
    err = capsys.readouterr().err
    # The last word is what happened to the lane, not a branch to collect that no longer exists.
    assert "cleaned up lane d1 on w1" in err and "fleet collect d1" not in err and "result on branch" not in err
    assert _exec("--host", "w1", "--id", "d2", "--", "exit 2") == 2
    err = capsys.readouterr().err
    assert "kept lane d2" in err and "the command failed" in err and "result on branch" not in err
    assert _lane_dir(worker, "d2").exists() and lanes.get("d2")["state"] == "failed"
    assert _exec("--host", "w1", "--id", "d3", "--keep", "--json", "--", "true") == 0
    r = json.loads(capsys.readouterr().out)
    assert r["kept"] == "--keep" and _lane_dir(worker, "d3").exists()
    assert _exec("--host", "w1", "--id", "d4", "--pull", "--", "echo x > a.txt") == 0
    assert not _lane_dir(worker, "d4").exists() and lanes.get("d4")["state"] == "collected"


@needs_tmux
def test_exec_keeps_the_lane_when_pull_falls_back_to_a_branch(worker, monkeypatch, capsys):
    monkeypatch.chdir(worker)
    _hook_sleep(monkeypatch, lambda lid: (worker / "a.txt").write_text("edited here meanwhile\n"))
    assert _exec("--host", "w1", "--id", "d5", "--pull", "--", "sleep 1; echo lane > a.txt") == 0
    assert "kept lane d5" in capsys.readouterr().err and _lane_dir(worker, "d5").exists()


def test_big_untracked_files_warn(worker):
    (worker / "small.txt").write_text("x")
    assert exec_.big_untracked_warning(str(worker)) is None
    with open(worker / "huge.bin", "wb") as f:
        f.truncate(40 * 1024 * 1024)
    with open(worker / "big.bin", "wb") as f:
        f.truncate(20 * 1024 * 1024)
    (worker / ".gitignore").write_text("ignored.bin\n")
    with open(worker / "ignored.bin", "wb") as f:
        f.truncate(100 * 1024 * 1024)
    w = exec_.big_untracked_warning(str(worker))
    assert w.startswith("untracked files add 60 MB") and "huge.bin (40 MB), big.bin (20 MB)" in w
    assert "ignored.bin" not in w
