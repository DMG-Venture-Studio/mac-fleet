"""Harness: the fix's updating child with a stand-in `fleet up` that installs the lane runner the real one would."""

import os
import shutil
import sys
import time
from pathlib import Path

from fleet_lib import fix, versions


def up(args) -> int:
    home = Path(os.environ["FLEET_FAKE_HOME"]) / args.only
    while (home / "up.slow").exists():
        time.sleep(0.05)
    if (home / "up.fail").exists():
        return 1
    shutil.copy(versions.lane_source(args.only), home / ".fleet" / "bin" / "lane")
    return 0


sys.exit(fix.child(sys.argv[1], up))
