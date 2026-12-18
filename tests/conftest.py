import os
import sys
import tempfile
from pathlib import Path

# Point state and the per-user home at throwaway dirs before fleet_lib is imported, so no test
# reads or writes the real ~/.config/fleet, ~/.local/share/fleet or a checkout's state/.
# Start from no FLEET_* at all: inside a fleet lane (fleet test on a worker) the lane's own
# FLEET_LANE, FLEET_STATE and the rest would leak in, and FLEET_LANE makes fleet refuse to start
# lanes, so a test that drains a queue would wait forever. State is always throwaway. (`fleet
# test`'s own plugin has already read its FLEET_TEST_* settings by the time this runs.)
for _k in [k for k in os.environ if k.startswith("FLEET_")]:
    del os.environ[_k]
os.environ["FLEET_STATE"] = tempfile.mkdtemp(prefix="fleet-state-")
# A private tmux server: inside a lane, the default server is the worker's real one, where test
# lanes share the real lanes' id format and stopping one by name could kill a real lane.
os.environ.pop("TMUX", None)
os.environ.pop("TMUX_PANE", None)
# Under /tmp, not TMPDIR: tmux's socket path must fit macOS's 104-byte limit, and a nested TMPDIR (a proof
# runner's own temp folder) pushed it to 119 so no tmux test could start.
os.environ["TMUX_TMPDIR"] = tempfile.mkdtemp(prefix="fleet-tmux-", dir="/tmp" if os.access("/tmp", os.W_OK) else None)
_xdg = tempfile.mkdtemp(prefix="fleet-xdg-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_xdg, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_xdg, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_xdg, "cache")
os.environ.pop("FLEET_HOME", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


import pytest  # noqa: E402 - after the environment above is set


@pytest.fixture(autouse=True)
def _no_real_machine_load(monkeypatch):
    """Every test sees a quiet 8-core Mac and a process that fails if it reads the real load."""
    monkeypatch.setenv("FLEET_TEST_LOAD", "0.0/8")

    def real_load(*_):
        raise AssertionError("a test read the real machine's load: set FLEET_TEST_LOAD instead")

    monkeypatch.setattr(os, "getloadavg", real_load)
