"""Red lane (detach-and-fast-tests): no test checks the session-start script's own default cut-off.

The script promises to give up on `fleet status` after FLEET_HOOK_TIMEOUT seconds, default 1.5
(plugin/README.md: "cut off at 1.5 s"), so a slow `fleet` never holds up the start of a Claude session.
This gate changed every test of the script to set FLEET_HOOK_TIMEOUT itself (60 for the real-`fleet`
cases, 1.0 for the fake slow ones), so the default is no longer exercised anywhere: a script whose default
is 60 s, which would hold every session start for a minute behind a slow `fleet`, passes the whole suite.

This copies the code and the tests that run the script into a scratch folder twice, changes only the
script's default from 1.5 to 60 in one of them, and runs those tests in both. Some test must fail with the
changed default that passes with the real one.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _copy(dest: Path) -> Path:
    ignore = shutil.ignore_patterns("__pycache__", ".pytest_cache", "test_red_dfast_*")  # this lane's own files
    for d in ("fleet_lib", "plugin", "tests", "worker", "adapters"):
        shutil.copytree(ROOT / d, dest / d, ignore=ignore, symlinks=True)
    shutil.copy(ROOT / "pyproject.toml", dest / "pyproject.toml")
    return dest


def _failures(copy: Path) -> set[str]:
    files = sorted(str(p.relative_to(copy)) for p in (copy / "tests").glob("test_*.py")
                   if "session-start" in p.read_text())
    assert files, "no test file runs the session-start script"
    res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rf", "-p", "no:cacheprovider", *files],
                         cwd=copy, capture_output=True, text=True, timeout=900)
    assert "passed" in res.stdout or "failed" in res.stdout, res.stdout[-2000:] + res.stderr[-2000:]
    return {line.split()[1] for line in res.stdout.splitlines() if line.startswith("FAILED ")}


def test_the_suite_notices_a_session_start_script_whose_default_cut_off_is_a_minute(tmp_path):
    real = _copy(tmp_path / "real")
    changed = _copy(tmp_path / "changed")
    script = changed / "plugin" / "hooks" / "session-start.sh"
    mutated, n = re.subn(r"\$\{FLEET_HOOK_TIMEOUT:-[0-9.]+\}", "${FLEET_HOOK_TIMEOUT:-60}", script.read_text())
    assert n == 1, "could not find the script's default cut-off to change"
    script.write_text(mutated)

    caught = _failures(changed) - _failures(real)
    assert caught, "no test fails when the session-start script's default cut-off is 60 s instead of 1.5 s"
