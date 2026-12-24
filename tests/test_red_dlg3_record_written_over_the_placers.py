"""Red: a queued job that starts quickly can't be collected, because its first record is written over the new one.

`fleet exec --detach` starts the background process that waits for room, then writes the `waiting` record again
with that process's id. On a busy Mac the command can be held off the processor between the two. If the process has
found room by then, the late write turns the job's `local` (or `lane`) record back into `waiting`: the job runs,
but `fleet wait` fails on its record and nothing hands its output back.
"""

import subprocess
from types import SimpleNamespace

from fleet_lib import cli, detach
from test_detach import _wait, nowhere  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)


def test_a_job_that_starts_before_the_command_goes_on_is_collected(nowhere, monkeypatch, capsys):  # noqa: F811
    def held_off(argv, env=None, **kw):
        """The command gets no processor time after the start, for at most 10 s; meanwhile the Mac quiets down."""
        proc = subprocess.Popen(argv, env={**env, "FLEET_TEST_LOAD": "1.0/8"}, **kw)
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            pass
        return proc

    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")  # over the limit of 12: the job is queued
    handle = "red3-overwritten"
    with monkeypatch.context() as m:
        m.setattr(detach, "subprocess", SimpleNamespace(**{**vars(subprocess), "Popen": held_off}))
        rc = cli.main(["exec", "--detach", "-q", "--wait-max", "60s", "--interval", "0.1", "--id", handle, "--", "echo ran"])
    assert rc == 0, capsys.readouterr().err
    rc, out, err = _wait("--timeout", "60s", handle, capsys=capsys)
    assert (rc, out) == (0, "ran\n"), (rc, out, err)
