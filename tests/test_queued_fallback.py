"""A queued detached job whose hand-off fails ends as one that never waited does: it runs here when it certainly did
not start on the worker and may run here, and never when it may have started."""

import pytest

from fleet_lib import detach, lanes, loadguard
from test_detach import _place_in_process, _stop_self, _wait
from test_offload import worker  # noqa: F401  (fixture)

NOT_STARTED = lanes.HandoffError("w1: no answer", started=False)


def _place(monkeypatch, handle, error, remote_only=False):
    def dispatch(*a, **k):
        raise error

    start = detach.start_waiting
    monkeypatch.setattr(lanes, "dispatch", dispatch)
    monkeypatch.setattr(detach, "start_waiting", lambda *a: start(*a, remote_only))
    _place_in_process(monkeypatch, handle, ["echo", "ran"], "w1")


@pytest.mark.parametrize("name,error,remote_only,busy,want", [
    ("free", NOT_STARTED, False, False, (0, "ran\n")),
    ("busy", NOT_STARTED, False, True, (120, "")),
    ("remote", NOT_STARTED, True, False, (125, "")),
    ("unknown", lanes.HandoffError("w1: no answer", started=None), False, False, (125, "")),
    ("refused", lanes.LaneError("bad job"), False, False, (125, "")),
])
def test_a_failed_hand_off_ends_as_for_a_job_that_never_waited(worker, monkeypatch, capsys, name, error, remote_only,  # noqa: F811
                                                                busy, want):
    monkeypatch.chdir(worker)
    if busy:
        def admit(*a):
            raise loadguard.MainMacBusy("load")
        monkeypatch.setattr(loadguard, "admit", admit)
    _place(monkeypatch, f"qf-{name}", error, remote_only)
    assert _wait("--timeout", "60s", f"qf-{name}", capsys=capsys)[:2] == want


def test_a_stop_while_it_then_waits_for_this_mac_acts_at_once(worker, monkeypatch, capsys):  # noqa: F811
    class Exited(BaseException):
        pass

    def exited(_code):
        raise Exited

    monkeypatch.chdir(worker)
    monkeypatch.setattr(detach.os, "_exit", exited)
    monkeypatch.setattr(loadguard, "admit", lambda *a: _stop_self())
    with pytest.raises(Exited):
        _place(monkeypatch, "qf-stop", NOT_STARTED)
    assert _wait("--timeout", "60s", "qf-stop", capsys=capsys)[:2] == (121, "")
