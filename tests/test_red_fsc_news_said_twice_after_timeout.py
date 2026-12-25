"""Two sessions start together after an update whose first session timed out: one of them says the changelog line."""

import os
import time
from pathlib import Path

from fleet_lib import status


def test_only_one_of_two_sessions_takes_over_a_lapsed_claim(tmp_path, monkeypatch):
    marker = tmp_path / "announced" / "9.9.9"
    marker.parent.mkdir()
    marker.touch()  # claimed by a session that timed out, long enough ago
    old = time.time() - 60
    os.utime(marker, (old, old))
    claims = []
    real = Path.unlink

    def unlink(self, *a, **kw):
        if self == marker and not claims:
            claims.append(None)  # the other session gets here first, and claims
            claims[0] = status.claim_news(marker, time.time())
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", unlink)
    claims.append(status.claim_news(marker, time.time()))
    assert claims.count(True) <= 1, "both sessions say the line"
