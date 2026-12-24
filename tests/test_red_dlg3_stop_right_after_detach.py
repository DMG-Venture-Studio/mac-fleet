"""Red: `fleet stop` right after a detached job began waiting reads as lost (122), not stopped (121).

`fleet exec --detach` prints the handle as soon as the background process that waits for a lane exists. That
process installs its stop handler only after it has imported fleet and read the job, so a stop in that time
kills it with nothing written: `fleet stop` says "stopping", then `fleet wait` says the job was lost.
Nothing is forced here: the stop is simply the next command.
"""

from fleet_lib import cli, detach, wait
from test_detach import nowhere  # noqa: F401  (fixture)
from test_offload import worker  # noqa: F401  (fixture)


def test_a_stop_right_after_the_handle_reads_stopped(nowhere, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("FLEET_TEST_LOAD", "14.0/8")  # over the limit of 12: the job waits in the background
    handle = "red-dlg3-early-stop"
    capsys.readouterr()
    rc = cli.main(["exec", "--detach", "-q", "--wait-max", "5m", "--interval", "0.1", "--id", handle, "--", "true"])
    out, err = capsys.readouterr()
    assert (rc, out) == (0, f"{handle}\n"), err
    assert detach.record(handle)["kind"] == "waiting"
    assert cli.main(["stop", handle]) == 0
    assert capsys.readouterr().out == f"{handle}: stopping\n"
    rc = cli.main(["wait", "--interval", "0.1", "--timeout", "60s", handle])
    err = capsys.readouterr().err
    assert rc == wait.STOPPED, f"fleet wait after fleet stop: rc={rc}; {err.strip()}"
