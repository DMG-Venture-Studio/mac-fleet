"""A proof script whose temp folder fails to appear stops before its cleanup can delete anything.

An empty `mktemp -d` once made proof_fair_placement.sh take the repository root for its temp folder,
and its cleanup's `rm -rf "$tmp"` deleted the whole checkout. Each proof runs here in a throwaway copy
of the repository with an mktemp that fails, as it does in a sandbox that cannot write its TMPDIR."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PROOFS = sorted(p.name for p in (ROOT / "tests").glob("proof_*.sh"))


@pytest.mark.parametrize("proof", PROOFS)
def test_proof_stops_when_its_temp_folder_cannot_be_made(tmp_path, proof):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    shutil.copy(ROOT / "tests" / proof, repo / "tests" / proof)
    fleet = repo / "fleet"
    fleet.write_text("#!/bin/sh\necho '{}'\n")
    fleet.chmod(0o755)
    canary = repo / "canary"
    canary.write_text("still here")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "mktemp").write_text("#!/bin/sh\necho 'mktemp: Operation not permitted' >&2\nexit 1\n")
    (stubs / "mktemp").chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"}
    res = subprocess.run(["sh", str(repo / "tests" / proof)], cwd=repo, env=env,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode != 0
    assert "mktemp -d failed" in res.stderr
    assert canary.read_text() == "still here" and fleet.exists()
