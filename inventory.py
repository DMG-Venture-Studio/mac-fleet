"""pyinfra inventory: the machines `fleet up` picked for this run (state/targets.json)."""

import json as _json
import os as _os
import sys as _sys

_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))

from fleet_lib import config as _config  # noqa: E402

_targets = _json.loads(_config.TARGETS.read_text()) if _config.TARGETS.exists() else []

fleet = [
    (
        t["hostname"],
        {
            "ssh_hostname": t["ip"],
            "ssh_user": t["user"],
            "ssh_key": str(_config.ADMIN_KEY),
            "ssh_strict_host_key_checking": "accept-new",
            "fleet_name": t["name"],
            "fleet_hostname": t["hostname"],
        },
    )
    for t in _targets
]
