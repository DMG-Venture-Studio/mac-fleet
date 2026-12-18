"""Red: `fleet status --can-start` answers "yes" on a fleet.toml whose load limit fleet itself refuses.

A limit of zero, below zero or text is a config error: `fleet exec` refuses to run with it (exit 125, "[local]
load_max_per_core must be a number above 0"). The one-line check a script relies on instead swaps in the
default 1.5 without a word and exits 0 ("safe to start ... yes"), so the script starts a driver on the answer
of a limit nobody configured.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("bad", ["0", "-1", '"x"'])
def test_can_start_does_not_say_yes_on_an_invalid_limit(tmp_path, bad):
    conf = tmp_path / "fleet.toml"
    conf.write_text(f"[local]\nload_max_per_core = {bad}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("FLEET_")}
    env.update(FLEET_STATE=str(tmp_path / "state"), FLEET_CONFIG=str(conf), FLEET_TEST_LOAD="1.0/8",
               PYTHONPATH=str(ROOT))
    res = subprocess.run([sys.executable, "-m", "fleet_lib", "status", "--can-start"], env=env, capture_output=True,
                         text=True, timeout=60)
    assert res.returncode != 0, f"--can-start said yes with load_max_per_core = {bad}: {res.stdout!r}"
    assert "load_max_per_core" in res.stdout + res.stderr
