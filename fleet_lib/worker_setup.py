"""Per-repo worker setup: `fleet up` runs each repo's committed .fleet/worker-setup.sh on every worker.

fleet.toml says which repos, and where they are on the driver:

    [repos.prove-land]
    path = "~/Dev/prove-land"
    setup = true

The script is read from the repo at HEAD (`git show HEAD:.fleet/worker-setup.sh`), so uncommitted
edits are never shipped. On the worker it runs as the normal SSH user, with a clean environment and
the same login shell lanes use, with stdin closed. It must be idempotent and must not use sudo:
anything that needs root belongs in fleet.toml's package lists, which `fleet up` installs.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import config

SCRIPT = ".fleet/worker-setup.sh"
NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
RC_MARK = "__fleet_setup_rc="
DEFAULT_TIMEOUT = 600  # seconds; [repos.<name>] setup_timeout overrides it
TAIL_LINES = 200  # lines of output brought back to the driver
# A sudo command word outside a comment. Root work goes through fleet.toml, never the setup script.
SUDO_RE = re.compile(r"(^|[;&|(`!{]|\$\(|\b(?:then|do|else|exec|if|while|until|time)\b)\s*sudo\b")


class SetupError(Exception):
    pass


@dataclass
class Repo:
    name: str
    path: Path | None  # on the driver
    setup: bool
    raw_path: str = ""
    setup_timeout: object = DEFAULT_TIMEOUT  # validated by read_script


def configured(cfg: config.Config) -> list[Repo]:
    """Every [repos.<name>] entry that has a path (pins, setup) or asks for setup."""
    out = []
    for name, rc in sorted(cfg.repos.items()):
        if not isinstance(rc, dict):
            continue
        raw = str(rc.get("path") or "")
        setup = bool(rc.get("setup", False))
        if not raw and not setup:
            continue
        out.append(Repo(name=name, path=Path(raw).expanduser() if raw else None, setup=setup, raw_path=raw,
                        setup_timeout=rc.get("setup_timeout", DEFAULT_TIMEOUT)))
    return out


def setup_repos(cfg: config.Config) -> list[Repo]:
    return [r for r in configured(cfg) if r.setup]


def git_show(path: Path, rel: str) -> str | None:
    """A file's contents at HEAD, or None if it isn't committed there."""
    res = subprocess.run(["git", "-C", str(path), "show", f"HEAD:{rel}"], capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else None


def head_sha(path: Path) -> str:
    res = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else ""


def sudo_lines(text: str) -> list[int]:
    """Line numbers that call sudo (comments ignored)."""
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        code = line.split("#", 1)[0] if not line.lstrip().startswith("#") else ""
        if SUDO_RE.search(code):
            out.append(i)
    return out


def read_script(repo: Repo) -> tuple[str, str]:
    """(commit sha, script text) from the repo at HEAD. Raises SetupError with what to do."""
    if not NAME_RE.match(repo.name):
        raise SetupError(f"[repos.{repo.name}]: repo names may only use letters, digits and . _ -")
    t = repo.setup_timeout
    if isinstance(t, bool) or not isinstance(t, int) or t <= 0:
        raise SetupError(f"[repos.{repo.name}] setup_timeout must be a whole number of seconds, not {t!r}")
    if repo.path is None:
        raise SetupError(f'[repos.{repo.name}] has setup = true but no path; add path = "~/Dev/{repo.name}"')
    if not repo.path.is_dir():
        raise SetupError(f"[repos.{repo.name}] path {repo.raw_path} doesn't exist on this Mac")
    sha = head_sha(repo.path)
    if not sha:
        raise SetupError(f"[repos.{repo.name}] path {repo.raw_path} isn't a git repo with a commit")
    text = git_show(repo.path, SCRIPT)
    if text is None:
        on_disk = (repo.path / SCRIPT).exists()
        raise SetupError(f"{repo.name}: {SCRIPT} isn't committed at HEAD" + (" (it exists but is uncommitted)" if on_disk else "")
                         + "; commit it, or set setup = false")
    bad = sudo_lines(text)
    if bad:
        raise SetupError(f"{repo.name}: {SCRIPT} calls sudo (line {', '.join(map(str, bad))}). It runs unattended with no "
                         "password; put packages that need root in fleet.toml ([base], [roles.*] or [machines]) instead")
    return sha, text


def remote_dir(home: str, repo: str) -> str:
    return f"{home}/.fleet/setup/{repo}"


def run_command(home: str, user: str, repo: str, machine: str, sha: str) -> str:
    """Shell run on the worker. Never fails the deploy: the script's exit code comes back as a marker line."""
    d = remote_dir(home, repo)
    env = {
        "HOME": home, "USER": user, "LOGNAME": user, "SHELL": "/bin/zsh", "TERM": "dumb", "LANG": "en_US.UTF-8",
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "FLEET_REPO": repo, "FLEET_MACHINE": machine, "FLEET_REPO_SHA": sha,
        "FLEET_SETUP_DIR": d, "FLEET_REPO_GIT": f"{home}/.fleet/repos/{repo}.git",
    }
    assigns = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
    q = shlex.quote
    # Same shell lanes use: zsh as a login shell (reads ~/.zshenv and ~/.zprofile), bash if zsh is missing.
    return (
        f"cd {q(d)} || {{ echo {RC_MARK}127; exit 0; }}; sh=/bin/zsh; [ -x $sh ] || sh=/bin/bash; "
        f"env -i {assigns} $sh -lc ./worker-setup.sh </dev/null > last.log 2>&1; rc=$?; "
        f"echo \"$rc {q(sha)} $(date -u +%Y-%m-%dT%H:%M:%SZ)\" > last.rc; "
        f"tail -n {TAIL_LINES} last.log; echo; echo {RC_MARK}$rc; exit 0"
    )


def parse_result(stdout: str) -> tuple[int | None, str]:
    """(exit code or None if the marker is missing, the script's output)."""
    lines = (stdout or "").rstrip("\n").splitlines()
    rc = None
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith(RC_MARK):
            try:
                rc = int(lines[i][len(RC_MARK):])
            except ValueError:
                rc = None
            lines = lines[:i]
            break
    while lines and not lines[-1].strip():
        lines.pop()
    return rc, "\n".join(lines)


def record(repo: str, sha: str, stdout: str, machine: str, timeout: int | None = None) -> dict:
    """What `fleet up` stores in state/hosts/<machine>.json and prints. Full output goes to state/logs/setup/.

    No exit code means the SSH call ended early: `fleet up` gives each script `timeout` seconds (driver-side,
    through pyinfra's per-command timeout, so the worker needs no `timeout` binary), or the connection dropped.
    """
    rc, out = parse_result(stdout)
    log = config.LOGS / "setup" / machine / f"{repo}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(out + ("\n" if out else ""))
    return {"repo": repo, "sha": sha[:12], "rc": rc, "ok": rc == 0, "output": out.splitlines()[-40:], "log": str(log),
            "timeout": timeout}


def summary_lines(rec: dict) -> list[str]:
    """Lines for the `fleet up` report under the machine's name."""
    head = f"setup {rec['repo']} @{rec['sha'][:7]}: "
    if rec.get("error"):
        return [head + f"not run: {rec['error']}"]
    if rec.get("ok"):
        tail = rec.get("output", [])[-5:]
        return [head + "ok"] + [f"    {x}" for x in tail]
    if rec.get("rc") is not None:
        why = f"FAILED (exit {rec['rc']})"
    elif rec.get("timeout"):
        why = (f"FAILED: no exit code within {rec['timeout']} s (timed out, or the connection dropped); "
               "raise [repos.<name>] setup_timeout if it needs longer")
    else:
        why = "FAILED: no exit code came back (the connection dropped?)"
    return [head + why] + [f"    {x}" for x in rec.get("output", [])[-20:]] + [f"    full output: {rec.get('log', '')}"]
