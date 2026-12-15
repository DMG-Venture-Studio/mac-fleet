import os
import sys
import tempfile
from pathlib import Path

# Point state at a throwaway dir before fleet_lib is imported.
os.environ.setdefault("FLEET_STATE", tempfile.mkdtemp(prefix="fleet-state-"))
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
