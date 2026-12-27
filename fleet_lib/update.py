"""fleet update: bring the whole fleet current after any change, then clear the hands-on steps doctor lists.

1. Version: the fleet running here against the latest release on main (its plugin.json on GitHub).
   `fleet doctor --fix` updates the Claude Code plugin, so it points there. From a
   contributor checkout it offers `git pull --ff-only` when the checkout is clean.
2. Roll out: `fleet up` (the same code path, called, not copied) to every online worker.
3. Hands-on steps, driven by doctor findings that carry a `step`, per worker, each asked y/N first
   and only with a terminal: lock screen off, Claude sign-in for agent lanes, FileVault off.
   Passwords are typed into the worker's own prompt over `ssh -t`; fleet never sees them. The
   Claude token is read with a hidden prompt and sent to the worker over SSH stdin only.
   `--yes` never answers these. Then doctor runs again and what's left is printed.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import termios
import urllib.request
from pathlib import Path
from typing import Callable

from . import config, discover, doctor, remote, versions
from .semver import compare

PLUGIN_ID = "fleet@mac-fleet"
DEFAULT_SLUG = "DMG-Venture-Studio/mac-fleet"
MANIFEST_PATH = "plugin/.claude-plugin/plugin.json"

STEPS = {
    "screen_lock_off": "lock screen off",
    "claude_token": "Claude sign-in for agent lanes",
    "filevault_off": "FileVault off",
}
ORDER = list(STEPS)

# What `claude setup-token` prints: sk-ant-oat01-... Anything we put in secrets.env must be a bare word.
TOKEN_RE = re.compile(r"[A-Za-z0-9._\-]{20,}")

# Run on the worker with the new line on stdin. Replaces any earlier CLAUDE_CODE_OAUTH_TOKEN line,
# keeps every other line, and never lets the file be readable by others.
SAVE_TOKEN_SCRIPT = (
    'umask 077; mkdir -p "$HOME/.fleet" && f="$HOME/.fleet/secrets.env" && touch "$f" && chmod 600 "$f" && '
    '{ grep -v "^export CLAUDE_CODE_OAUTH_TOKEN=" "$f" || true; cat; } > "$f.tmp" && mv "$f.tmp" "$f"'
)

# Runs `claude setup-token` on the worker under script(1) with a wide terminal (so the token is printed
# on one line), pulls the token out of that recording on the worker and saves it there. The recording
# lives in a private temp dir that is removed on exit; the token never crosses the network or the
# clipboard. Exit 0 saved, 92 no token found in the output.
CAPTURE_TOKEN_SCRIPT = r"""umask 077
d=$(mktemp -d "${TMPDIR:-/tmp}/fleet-token.XXXXXX") || exit 90
trap 'rm -rf "$d"' EXIT INT TERM HUP
script -q "$d/s" /bin/sh -c 'stty cols 500 2>/dev/null; exec claude setup-token'
tok=$(perl -0777 -ne 's/\e\][^\a\e]*(?:\a|\e\\)//g; s/\e\[[0-9;?<>=]*[ -\/]*[@-~]//g; s/\e[()][0-9A-Za-z]//g; s/\r//g; my @m = /(sk-ant-oat01-[A-Za-z0-9_-]{20,})/g; print $m[-1] if @m' "$d/s")
rm -rf "$d"
[ -n "$tok" ] || exit 92
mkdir -p "$HOME/.fleet" && f="$HOME/.fleet/secrets.env" && touch "$f" && chmod 600 "$f" || exit 93
{ grep -v "^export CLAUDE_CODE_OAUTH_TOKEN=" "$f" || true; printf 'export CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$tok"; } > "$f.tmp" && mv "$f.tmp" "$f" || exit 93
"""
CAPTURE_NO_TOKEN = 92

# One tiny real request with the saved token, the way a lane would make it; only a verdict comes back.
VERIFY_TOKEN_SCRIPT = (
    '. "$HOME/.fleet/secrets.env" >/dev/null 2>&1; '
    'out=$(claude -p "Reply with just: ok" --model haiku --max-turns 1 --output-format json </dev/null 2>&1); '
    'case "$out" in *\'"is_error":false\'*) echo token=ok;; *401*|*nvalid*) echo token=invalid;; *) echo token=unknown;; esac'
)


# ---------- version ----------

def manifest_path(root: Path = config.ROOT) -> Path | None:
    """plugin.json of the fleet running here: in a checkout, or in the plugin copy (ROOT is plugin/cli)."""
    for p in (root / MANIFEST_PATH, root.parent / ".claude-plugin" / "plugin.json"):
        if p.is_file():
            return p
    return None


def _manifest(root: Path = config.ROOT) -> dict:
    p = manifest_path(root)
    try:
        return json.loads(p.read_text()) if p else {}
    except (OSError, ValueError):
        return {}


def running_version(root: Path = config.ROOT) -> str | None:
    return _manifest(root).get("version")


def repo_slug(root: Path = config.ROOT) -> str:
    m = re.search(r"github\.com[/:]([^/]+/[^/.]+)", _manifest(root).get("repository") or "")
    return m.group(1) if m else DEFAULT_SLUG


def get_json(url: str, timeout: float) -> dict:
    """A JSON object from a fixed https URL. However the network or the answer fails, it is an OSError or a ValueError."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 (fixed https URLs only)
            d = json.loads(r.read().decode())
    except http.client.HTTPException as e:  # cut off partway, or not HTTP: neither an OSError nor a ValueError
        raise OSError(f"the answer was cut off or garbled: {type(e).__name__}") from e
    if not isinstance(d, dict):
        raise ValueError("the answer isn't a JSON object")
    return d


def pull(root: Path) -> str:
    """`git pull --ff-only`: "" when it worked, else why not. A network that hangs is a failure like any other."""
    try:
        res = _git(root, "pull", "--ff-only", "--quiet", timeout=120)
    except (subprocess.SubprocessError, OSError) as e:
        return f"git pull --ff-only: {type(e).__name__}"
    return "" if res.returncode == 0 else f"git pull --ff-only: {(res.stderr or res.stdout).strip()[:200]}"


def latest_version(slug: str, timeout: float = 8) -> tuple[str | None, str]:
    """(version on main, how it was read) or (None, why not). Never raises; offline is normal."""
    errors = []
    gh = shutil.which("gh")
    if gh:
        try:
            res = subprocess.run([gh, "api", "-H", "Accept: application/vnd.github.raw+json",
                                  f"repos/{slug}/contents/{MANIFEST_PATH}?ref=main"],
                                 capture_output=True, text=True, timeout=timeout)
            if res.returncode == 0:
                d = json.loads(res.stdout)
                v = d.get("version") if isinstance(d, dict) else None
                if v and isinstance(v, str):
                    return v, "gh api"
            errors.append(f"gh api: {(res.stderr or res.stdout).strip()[:120] or 'no version'}")
        except (subprocess.SubprocessError, OSError, ValueError) as e:
            errors.append(f"gh api: {e}")
    url = f"https://raw.githubusercontent.com/{slug}/main/{MANIFEST_PATH}"
    try:
        v = get_json(url, timeout).get("version")
        if v and isinstance(v, str):
            return v, "raw.githubusercontent.com"
        errors.append("raw.githubusercontent.com: no version")
    except (OSError, ValueError) as e:
        errors.append(f"raw.githubusercontent.com: {e}")
    return None, "; ".join(errors)


def _git(root: Path, *args: str, timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout)


def checkout_state(root: Path = config.ROOT, fetch: bool = True) -> dict:
    """Clean? On which branch, tracking what, and how far behind it (after a fetch, if asked)?"""
    st: dict = {"path": str(root), "dirty": None, "branch": None, "upstream": None, "behind": None, "fetched": False}
    try:
        st["dirty"] = bool(_git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip())
        b = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
        st["branch"] = b.stdout.strip() if b.returncode == 0 else None
        u = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        if u.returncode != 0:
            return st
        st["upstream"] = u.stdout.strip()
        if fetch:
            st["fetched"] = _git(root, "fetch", "--quiet", timeout=30).returncode == 0
        n = _git(root, "rev-list", "--count", "HEAD..@{u}")
        st["behind"] = int(n.stdout.strip()) if n.returncode == 0 and n.stdout.strip().isdigit() else None
    except (subprocess.SubprocessError, OSError):
        pass
    return st


def version_report(root: Path = config.ROOT, fetch: bool = True) -> dict:
    running = running_version(root)
    latest, via = latest_version(repo_slug(root))
    rep = {"running": running, "latest": latest, "latest_via" if latest else "latest_error": via,
           "install": "checkout" if (root / ".git").exists() else "plugin", "behind": None}
    c = compare(running, latest)
    if c is not None:
        rep["behind"] = c < 0
    if rep["install"] == "checkout":
        rep["checkout"] = checkout_state(root, fetch=fetch)
    return rep


# ---------- prompts ----------

def has_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def flush_input() -> None:
    """Drop typed-ahead input (the tail of a paste, an extra Enter) so it can't answer the next question."""
    try:
        if sys.stdin.isatty():
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except (OSError, ValueError, termios.error):
        pass


def ask(prompt: str) -> bool:
    """y/N on the terminal. Default No; end of input is No."""
    flush_input()
    try:
        return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        print()
        return False


def _reexec(argv: list[str]) -> None:
    """Run the freshly pulled checkout's fleet in place of this process."""
    sys.stdout.flush()
    exe = str(config.ROOT / "fleet")
    os.execv(exe, [exe, *argv])


# ---------- hands-on steps ----------

def pending_steps(report: dict, only: set[str] | None = None) -> dict[str, list[str]]:
    """{host: [step, ...]} from doctor findings that carry a step, in ORDER, each at most once."""
    out: dict[str, list[str]] = {}
    for f in report.get("findings", []):
        step, host = f.get("step"), f.get("host")
        if not step or not host or step not in STEPS or (only and host not in only):
            continue
        if step not in out.setdefault(host, []):
            out[host].append(step)
    return {h: sorted(s, key=ORDER.index) for h, s in sorted(out.items())}


def by_hand(host: str, step: str) -> str:
    """The command to run yourself, for the no-terminal listing."""
    return {
        "screen_lock_off": f"ssh -t {host} 'sysadminctl -screenLock off -password -'",
        "claude_token": f"ssh -t {host} claude setup-token, then put `export CLAUDE_CODE_OAUTH_TOKEN=...` in "
                        f"~/.fleet/secrets.env there: ssh {host} 'umask 077; cat >> ~/.fleet/secrets.env' (paste, Ctrl-D)",
        "filevault_off": f"ssh -t {host} sudo fdesetup disable (only if nothing on it needs encryption at rest)",
    }[step]


def save_token(host: str, token: str) -> tuple[bool, str]:
    """Put CLAUDE_CODE_OAUTH_TOKEN in the worker's ~/.fleet/secrets.env. The token travels on stdin only."""
    line = f"export CLAUDE_CODE_OAUTH_TOKEN={shlex.quote(token)}\n".encode()
    try:
        res = remote.run(host, ["/bin/sh", "-c", SAVE_TOKEN_SCRIPT], stdin=line, timeout=30)
    except (subprocess.SubprocessError, OSError) as e:
        return False, type(e).__name__
    if res.returncode != 0:
        return False, f"exit {res.returncode}"
    return True, ""


SCREEN_LOCK_REFUSED = 242


def step_screen_lock(host: str) -> str:
    print(f"  The lock screen is on for {host}'s user. Nobody sits at a worker, so it only puts a password prompt "
          "in front of every hands-on visit.")
    print(f"  This runs `sysadminctl -screenLock off -password -` on {host}; type that Mac's password at its prompt "
          "(it goes to the worker, not to fleet).")
    if not ask("  Turn the lock screen off?"):
        return "skipped"
    for attempt in range(1, 4):
        rc = remote.interactive(host, ["sysadminctl", "-screenLock", "off", "-password", "-"])
        if rc == 0:
            return "done"
        if rc == SCREEN_LOCK_REFUSED:
            # sysadminctl prints "MKBDeviceSetGracePeriod error -14": the keybag refuses the change
            # from an SSH session even with the right password, so another try can't help.
            print("  macOS refused this over SSH (MKBDeviceSetGracePeriod error -14). That isn't your password: "
                  "this setting can only be changed from the Mac's own desktop session.")
            break
        print(f"  That didn't work (exit {rc}); possibly a mistyped password.")
        if attempt == 3 or not ask("  Try again?"):
            break
    return (f"failed (exit {rc}). Do it at the Mac or over Screen Sharing: System Settings > Lock Screen > "
            "Require password after screen saver begins > Never. Lanes work either way; it only matters for "
            "hands-on visits.")


PASTE_JUNK_RE = re.compile(r"\x1b\[20[01]~|\x1b\[[0-9;]*[A-Za-z]|\s+")


def clean_token(raw: str) -> str:
    """A pasted token minus bracketed-paste markers, escape codes, and the newlines and indents a
    terminal adds when the token wrapped across lines where it was copied from."""
    return PASTE_JUNK_RE.sub("", raw)


def read_token() -> str:
    """Read a pasted token visibly (it is already on screen above) across as many lines as the paste
    spans: a wrapped token arrives as several lines, so read until the paste is complete or an empty line."""
    print("  Paste the token and press Enter (just Enter to skip):")
    lines: list[str] = []
    while True:
        try:
            line = input("  > ")
        except EOFError:
            break
        if not line.strip():
            break
        lines.append(line)
        # One Enter is enough once the paste is complete: stop when what we have looks like a
        # whole token and the rest of a wrapped paste isn't still waiting to be read.
        if looks_complete(clean_token("".join(lines))) and not stdin_pending():
            break
    return clean_token("".join(lines))


def looks_complete(token: str) -> bool:
    return token.startswith("sk-ant-") and len(token) >= 90 and bool(TOKEN_RE.fullmatch(token))


def stdin_pending(wait: float = 0.3) -> bool:
    """Whether more pasted input is already waiting on the terminal (the next lines of a wrapped paste)."""
    try:
        return bool(select.select([sys.stdin], [], [], wait)[0])
    except (OSError, ValueError, TypeError):
        return False


def verify_token(host: str) -> str:
    """ok, invalid or unknown: one tiny real Claude request on the worker with the saved token."""
    try:
        res = remote.run(host, ["/bin/zsh", "-lc", VERIFY_TOKEN_SCRIPT], timeout=120)
    except (subprocess.SubprocessError, OSError):
        return "unknown"
    out = res.stdout.decode(errors="replace") if isinstance(res.stdout, bytes) else (res.stdout or "")
    for word in ("ok", "invalid"):
        if f"token={word}" in out:
            return word
    return "unknown"


def paste_token(host: str) -> str:
    """Fallback when the token couldn't be read from setup-token's output: the user pastes it."""
    print("  Couldn't read the token from setup-token's output. Paste it instead: select from sk-ant-oat01- "
          "to its end.")
    token = ""
    for _ in range(3):
        token = read_token()
        if not token:
            return "skipped (no token pasted)"
        if TOKEN_RE.fullmatch(token) and token.startswith("sk-ant-"):
            break
        print(f"  That doesn't look like a token (got {len(token)} characters starting {token[:7]!r}); "
              "it should start sk-ant-oat01-. Paste it again.")
        token = ""
    if not token:
        return "failed (no valid token after 3 tries; nothing saved)"
    ok, why = save_token(host, token)
    token = ""
    if not ok:
        return f"failed (couldn't write ~/.fleet/secrets.env: {why})"
    print("  Saved. The token is still in your terminal's scrollback; clear it (Cmd-K) if others can see this screen.")
    return "saved"


def step_claude_token(host: str) -> str:
    print(f"  Claude Code isn't signed in for lanes on {host}. This runs `claude setup-token` there: open the link "
          "it prints in your browser here, sign in, and paste the sign-in code back into its prompt.")
    print(f"  You don't copy the token: fleet reads it from setup-token's output on {host} and saves it in "
          "~/.fleet/secrets.env there (mode 600). It doesn't leave that Mac, and fleet never prints or logs it. "
          "Then fleet makes one tiny Claude request with it to check that it works.")
    if not ask("  Sign Claude in for lanes on this worker now?"):
        return "skipped"
    rc = remote.interactive(host, ["/bin/sh", "-c", CAPTURE_TOKEN_SCRIPT])
    if rc == CAPTURE_NO_TOKEN:
        result = paste_token(host)
        if result != "saved":
            return result
    elif rc != 0:
        return f"failed (exit {rc} while running claude setup-token or saving its token)"
    else:
        print(f"  Token saved on {host}.")
    flush_input()
    print("  Checking the token with one tiny Claude request...")
    verdict = verify_token(host)
    if verdict == "ok":
        return "done (token works)"
    if verdict == "invalid":
        return ("failed (Anthropic rejected the saved token, 401). Run `fleet update` again; "
                "revoke unused tokens at claude.ai/settings/claude-code")
    return "done (saved, but the check request gave no clear answer; `fleet doctor` re-checks sign-in)"


def step_filevault(host: str) -> str:
    print(f"  FileVault is on for {host}. After any reboot (a macOS update, a power cut, a crash) it waits at the "
          "unlock screen with no network and no SSH until someone types a password at it, so lanes stop until then.")
    print("  Turning it off lets the worker come back by itself, but its disk is no longer encrypted at rest. "
          "Only do this if nothing on it needs that (keys, client data, a browser profile).")
    print(f"  This runs `sudo fdesetup disable` on {host}; type that Mac's password at its prompts. "
          "Decryption then runs in the background.")
    if not ask("  Turn FileVault off on this worker?"):
        return "skipped"
    rc = remote.interactive(host, ["sudo", "fdesetup", "disable"])
    return "done" if rc == 0 else f"failed (exit {rc})"


STEP_FN: dict[str, Callable[[str], str]] = {
    "screen_lock_off": step_screen_lock,
    "claude_token": step_claude_token,
    "filevault_off": step_filevault,
}


def walk(pending: dict[str, list[str]]) -> list[tuple[str, str, str]]:
    """Ask about each step, per worker. Ctrl-C stops asking; the rest are left for next time."""
    results: list[tuple[str, str, str]] = []
    try:
        for host, steps in pending.items():
            print(f"\n{host}:")
            for step in steps:
                print(f"- {STEPS[step]}")
                r = STEP_FN[step](host)
                print(f"  → {r}")
                results.append((host, step, r))
    except KeyboardInterrupt:
        print("\n  Stopped. Nothing else was asked; `fleet update` picks up where this left off.")
    return results


def _filter(report: dict, only: set[str] | None) -> dict:
    if not only:
        return report
    findings = [f for f in report["findings"] if not f.get("host") or f["host"] in only]
    counts = {s: sum(f["severity"] == s for f in findings) for s in doctor.SEVERITY}
    return {**report, "findings": findings, "counts": counts,
            "versions": [r for r in report.get("versions", []) if r["mac"] in only],
            "hosts": [h for h in report.get("hosts", []) if h["name"] in only]}


# ---------- the command ----------

def run(args: argparse.Namespace, up: Callable[[argparse.Namespace], int]) -> int:
    """`fleet update`. `up` is `fleet up` (cli.cmd_up), passed in so the rollout is that exact code path."""
    only = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None
    tty = has_tty()
    rc = 0

    # 1. Version
    print("== Version")
    rep = version_report(config.ROOT, fetch=not args.check)
    running = rep["running"] or "unknown"
    if rep["latest"]:
        print(f"fleet {running} here; latest on main is {rep['latest']} ({rep['latest_via']}).")
    else:
        print(f"fleet {running} here; couldn't read the latest release ({rep['latest_error'][:160]}). Carrying on.")
    roll_out = True
    pinned = [k for k in versions.held() if k.startswith(f"{config.DRIVER}|fleet")]
    if pinned:
        print(f"fleet is pinned here ({versions.PINNED}); left alone.")
    if rep["install"] == "plugin":
        if rep["behind"] and not pinned:
            print(f"The plugin is behind. Run `fleet doctor --fix --only this-mac` (it updates {PLUGIN_ID}), "
                  "then `fleet update` again.")
            if args.check:
                pass
            elif tty or args.yes:
                roll_out = args.yes or ask(f"Roll out {running}, the older version, anyway?")
            else:
                roll_out = False
            if not roll_out and not args.check:
                print("Not rolling out the older version.")
        elif rep["behind"] is False:
            print("The plugin is current.")
    else:
        co = rep["checkout"]
        where = f"checkout {co['path']}" + (f" on {co['branch']}" if co["branch"] else "")
        if co["dirty"]:
            print(f"Running from the {where}, which has uncommitted changes; not pulling.")
        elif not co["upstream"]:
            print(f"Running from the {where}, which tracks no upstream branch; not pulling.")
        elif co["behind"] == 0:
            print(f"Running from the {where}; up to date with {co['upstream']}"
                  + ("" if co["fetched"] or args.check else " (as of the last fetch; fetching failed)") + "."
                  + (f" main has {rep['latest']}; switch to main to get it." if rep["behind"] else ""))
        elif co["behind"] is None:
            print(f"Running from the {where}; couldn't tell how far behind {co['upstream']} it is.")
        else:
            print(f"Running from the {where}; {co['behind']} commit(s) behind {co['upstream']}.")
            if not (args.check or args.no_pull or pinned) and (args.yes or (tty and ask(f"Pull them now (git pull --ff-only in {co['path']})?"))):
                before = _git(config.ROOT, "rev-parse", "HEAD").stdout.strip()
                failed = pull(config.ROOT)
                after = _git(config.ROOT, "rev-parse", "HEAD").stdout.strip()
                if failed:
                    print(f"{failed}. Carrying on with the code as it is.")
                elif after != before:
                    print(f"Pulled {before[:7]}..{after[:7]}. Restarting with the new code.")
                    argv = ["update", "--no-pull"] + (["--only", args.only] if args.only else []) + (["--yes"] if args.yes else [])
                    _reexec(argv)
                    return 0  # only reached when _reexec is stubbed
            elif not (args.check or args.no_pull or pinned):
                print("Not pulling; the rollout uses the code as it is.")

    # 2. Roll out
    print("\n== Roll out (fleet up)")
    if args.check:
        try:
            peers, _ = discover.fleet_peers(discover.tailscale_status(), config.load().prefix)
            online = [p.name for p in peers if p.online and (not only or p.name in only)]
            print(f"Would run `fleet up{' --only ' + args.only if args.only else ''}` on: {', '.join(online) or 'nothing online'}.")
        except (SystemExit, subprocess.SubprocessError, OSError, ValueError) as e:
            print(f"Would run `fleet up`; couldn't list online workers ({e}).")
    elif not roll_out:
        print("Skipped: update the plugin first.")
    else:
        rc = up(argparse.Namespace(only=args.only, plan=False, dry=False))
        if rc:
            print(f"\n`fleet up` exited {rc}; carrying on to the checks.")

    # 3. Hands-on steps
    print("\n== Checks and hands-on steps (fleet doctor)")
    cfg = config.load()
    report = doctor.run(cfg)
    pending = pending_steps(report, only)
    if not pending:
        print("No hands-on steps pending.")
    elif args.check or not tty:
        why = "--check" if args.check else "no terminal here"
        print(f"Hands-on steps pending ({why}, so nothing was asked). Run `fleet update` in a terminal to be walked "
              "through them, or by hand:")
        for host, steps in pending.items():
            for s in steps:
                print(f"  {host}: {STEPS[s]}: {by_hand(host, s)}")
    else:
        print("Each step asks first; the default is No. --yes doesn't answer these.")
        results = walk(pending)
        if any(r.startswith("done") for _, _, r in results):
            print("\n== Checking again")
            report = doctor.run(cfg)

    print("\n== What's left")
    print("\n".join(doctor.render(_filter(report, only))))
    return rc
