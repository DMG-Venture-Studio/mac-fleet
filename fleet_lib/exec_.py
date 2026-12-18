"""`fleet exec`: run one command on a worker against your working tree, as if it ran here.

No job file. The working tree, uncommitted and untracked-but-not-ignored files included, is
snapshotted into a commit that no ref points at, handed off like any lane (lanes.hand_off),
placed by fleet_lib/place.py, and followed like `fleet run --wait` (fleet_lib/wait.py).

Where the snapshot's objects live: in your repo's object store, as loose objects that no ref,
index or reflog points at. Nothing you can see changes (refs, index, stash, working tree, HEAD's
reflog); `git gc` prunes them after gc.pruneExpire (two weeks by default). They have to be
there: the hand-off's scratch repo borrows your object store through alternates, and
`--pull` diffs and applies against the snapshot locally.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import config, events, lanes, remote

# CPU threads an exec holds on its worker unless --cpus says otherwise: test suites and builds use
# several. Placement counts them against the worker's hardware threads; the command sees $FLEET_CPUS.
DEFAULT_EXEC_CPUS = 4
DOCKER_RE = re.compile(r"(?<![\w-])(docker|docker-compose|compose|buildx)(?![\w-])")
_IDENTITY = {
    "GIT_AUTHOR_NAME": "fleet exec", "GIT_AUTHOR_EMAIL": "fleet-exec@localhost",
    "GIT_COMMITTER_NAME": "fleet exec", "GIT_COMMITTER_EMAIL": "fleet-exec@localhost",
}


def join_command(argv: list[str]) -> str:
    """The shell line the worker runs.

    One argument is taken as a shell line, as written: `fleet exec -- 'make test && echo $HOME'`
    expands $HOME on the worker. Several arguments are an exact argv: each is quoted, so
    `fleet exec -- pytest -k "a and b"` reaches the worker as three words, and anything your
    shell already expanded stays expanded.
    """
    argv = [a for a in argv]
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv or not "".join(argv).strip():
        raise ValueError("fleet exec needs a command, e.g. `fleet exec -- make test`")
    return argv[0] if len(argv) == 1 else shlex.join(argv)


def needs_docker(command: str) -> bool:
    return bool(DOCKER_RE.search(command))


def _git(repo: str, *args: str, env: dict | None = None, input: str | None = None) -> str:
    res = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, input=input,
                         env={**os.environ, **(env or {})})
    if res.returncode != 0:
        raise lanes.LaneError(f"git {' '.join(args)}: {res.stderr.strip()}")
    return res.stdout.strip()


def head_sha(repo: str) -> str | None:
    res = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", "HEAD^{commit}"],
                         capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else None


def snapshot(repo: str, message: str = "fleet exec snapshot") -> tuple[str, bool]:
    """Commit the working tree as it is, without touching refs, the index, the stash or any file.

    Returns (sha, changed). `changed` is False when the tree matches HEAD; then sha is HEAD.
    Works on a copy of the index (GIT_INDEX_FILE), so staged-but-ignored files stay in and
    the real index is never locked or rewritten.
    """
    head = head_sha(repo)
    index = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    with tempfile.TemporaryDirectory(prefix="fleet-exec-", suffix=config.NOINDEX) as tmp:
        tmp_index = str(Path(tmp) / "index")
        env = {"GIT_INDEX_FILE": tmp_index, "GIT_OPTIONAL_LOCKS": "0", **_IDENTITY}
        if index.exists():
            shutil.copyfile(index, tmp_index)
        elif head:
            _git(repo, "read-tree", head, env=env)
        _git(repo, "add", "-A", "--", ":/", env=env)
        tree = _git(repo, "write-tree", env=env)
    if head and tree == _git(repo, "rev-parse", f"{head}^{{tree}}"):
        return head, False
    parents = ["-p", head] if head else []
    return _git(repo, "commit-tree", tree, *parents, env=_IDENTITY, input=message + "\n"), True


BIG_UNTRACKED = 50 * 1024 * 1024


def untracked_sizes(repo: str) -> list[tuple[int, str]]:
    """(bytes, path) of untracked, not-ignored files, biggest first. Read-only (never writes the index)."""
    res = subprocess.run(["git", "--no-optional-locks", "-C", repo, "ls-files", "--others", "--exclude-standard", "-z"],
                         capture_output=True)
    out = []
    for rel in filter(None, res.stdout.decode(errors="replace").split("\0")):
        try:
            out.append((os.lstat(os.path.join(repo, rel)).st_size, rel))
        except OSError:
            pass
    return sorted(out, reverse=True)


def big_untracked_warning(repo: str, limit: int = BIG_UNTRACKED, show: int = 3) -> str | None:
    """A warning when untracked files would add more than `limit` bytes to the snapshot."""
    files = untracked_sizes(repo)
    total = sum(n for n, _ in files)
    if total <= limit:
        return None
    mb = lambda n: f"{n / 1048576:.0f} MB"  # noqa: E731
    top = ", ".join(f"{p} ({mb(n)})" for n, p in files[:show])
    return (f"untracked files add {mb(total)} to the snapshot; biggest: {top}. "
            "Add them to .gitignore if the command doesn't need them.")


def subdir(repo: str, cwd: str) -> str:
    """cwd relative to the repo root ('' at the root), so the lane runs where you are."""
    try:
        rel = Path(os.path.realpath(cwd)).relative_to(os.path.realpath(repo))
    except ValueError:
        return ""
    return "" if str(rel) == "." else rel.as_posix()


def build_job(argv: list[str], cwd: str | None = None, secrets: list[str] | None = None,
              cpus: int | None = None, docker: bool = False) -> dict:
    """The in-memory job for `fleet exec`: title and command from argv, needs guessed from it.

    est_min is left unset on purpose: place() keeps a job local only when est_min is set and
    under the threshold, so an exec always goes to a worker unless none fits. `local` is how it
    runs here when no worker can take it: the command as typed, in your directory.
    """
    cwd = cwd or os.getcwd()
    repo, _ = lanes.repo_info(cwd)
    command = join_command(argv)
    rel = subdir(repo, cwd)
    run = f"cd {shlex.quote(rel)} && {command}" if rel else command
    title = " ".join(command.split())
    if cpus is not None and (isinstance(cpus, bool) or not isinstance(cpus, int) or cpus < 1):
        raise ValueError(f"--cpus must be a whole number of at least 1, not {cpus!r}")
    needs: dict = {"docker": bool(docker) or needs_docker(command), "cpus": cpus or DEFAULT_EXEC_CPUS}
    if secrets:
        needs["secrets"] = config.check_secret_names(list(dict.fromkeys(secrets)), "--secret")
    return {
        "title": (title[:57] + "...") if len(title) > 60 else title,
        "repo": repo,
        "command": run,
        "exec_command": command,
        "needs": needs,
        "local": {"cwd": os.path.realpath(cwd), "command": command},
    }


# ---------- --pull ----------

def pull(cfg, lease: dict) -> dict:
    """Bring the lane's changes into the working tree.

    The lane's branch is diffed against the snapshot it started from and applied to the working
    tree only (the index is left alone). If it doesn't apply cleanly, it's kept as branch
    lane/<id> instead and nothing in the working tree changes.
    """
    repo, base, lane_id = lease["repo_path"], lease["base_sha"], lease["id"]
    tmp_ref = f"refs/fleet/pull/{lane_id}"
    url = remote.repo_url(lease["host"], lease["repo_name"])
    res = subprocess.run(["git", "-C", repo, "fetch", "--quiet", "--no-write-fetch-head", url,
                          f"+refs/heads/{lease['branch']}:{tmp_ref}"], capture_output=True, text=True)
    if res.returncode != 0:
        raise lanes.LaneError(f"fetch from {lease['host']}: {res.stderr.strip()}")
    try:
        tip = _git(repo, "rev-parse", tmp_ref)
        patch = subprocess.run(["git", "-C", repo, "diff", "--binary", "--no-ext-diff", "--no-textconv", base, tip],
                               capture_output=True, check=True).stdout
        files = _git(repo, "diff", "--name-only", base, tip).splitlines()
        if not patch.strip():
            out = {"pulled": "nothing", "files": []}
        else:
            check = subprocess.run(["git", "-C", repo, "apply", "--check", "--binary", "-"], input=patch,
                                   capture_output=True)
            if check.returncode == 0:
                subprocess.run(["git", "-C", repo, "apply", "--binary", "-"], input=patch, capture_output=True, check=True)
                out = {"pulled": "applied", "files": files}
            else:
                branch = f"lane/{lane_id}"
                if subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}"],
                                  capture_output=True).returncode == 0:
                    branch = f"lane/{lane_id}-pull"
                _git(repo, "update-ref", f"refs/heads/{branch}", tip)
                out = {"pulled": "branch", "branch": branch, "files": files,
                       "why": check.stderr.decode(errors="replace").strip().splitlines()[:5],
                       "review": f"git diff {base[:12]} {branch}"}
    finally:
        subprocess.run(["git", "-C", repo, "update-ref", "-d", tmp_ref], capture_output=True)
    lease = lanes.get(lane_id)
    if lease["state"] in lanes.TERMINAL:
        lease["outcome"] = lease["state"]
        lease["collected"] = events.now_iso()
        lease["collected_ts"] = time.time()
        what = {"applied": f"applied {len(out['files'])} file(s) to the working tree", "nothing": "no changes",
                "branch": f"kept as {out.get('branch')}"}[out["pulled"]]
        lanes._transition(cfg, lease, "collected", f"fleet exec --pull: {what}")
    return out


# ---------- cleanup ----------

def clean(cfg, lane_id: str) -> None:
    """Release the lane's warm slot (or remove its fresh worktree) and its directory on the worker,
    and mark the lane collected here.

    The worker's `lane clean`. A slot's files stay for the next lane on the repo; the bare repo keeps
    the branch, which costs nothing and lets the next hand-off of this repo be smaller (`fleet gc`
    removes old ones).
    """
    lease = lanes.get(lane_id)
    lanes._check(remote.run(lease["host"], [config.LANE_BIN, "clean", lane_id], timeout=60),
                 f"{lease['host']}: clean")
    lease = lanes.get(lane_id)
    lease["cleaned"] = events.now_iso()
    if lease["state"] in lanes.TERMINAL:
        lease["outcome"] = lease["state"]
        lease["collected"] = lease["cleaned"]
        lanes._transition(cfg, lease, "collected", "fleet exec: cleaned up on the worker")
    else:
        lanes.save(lease)
