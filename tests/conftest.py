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
os.environ["TMUX_TMPDIR"] = tempfile.mkdtemp(prefix="fleet-tmux-")
_xdg = tempfile.mkdtemp(prefix="fleet-xdg-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_xdg, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_xdg, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_xdg, "cache")
os.environ.pop("FLEET_HOME", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
