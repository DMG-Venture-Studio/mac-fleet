import os
import sys
import tempfile
from pathlib import Path

# Point state and the per-user home at throwaway dirs before fleet_lib is imported, so no test
# reads or writes the real ~/.config/fleet, ~/.local/share/fleet or a checkout's state/.
os.environ.setdefault("FLEET_STATE", tempfile.mkdtemp(prefix="fleet-state-"))
_xdg = tempfile.mkdtemp(prefix="fleet-xdg-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_xdg, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_xdg, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_xdg, "cache")
os.environ.pop("FLEET_HOME", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
