"""Fair test placement: rejection kinds, waiting, running here, fair share."""

import pytest

from fleet_lib.place import REJECT_KINDS, Needs, place


def view(name="w", **kw):
    v = {
        "name": name, "provisioned": True, "reachable": True, "lane_runner": True, "arch": "x86_64",
        "on_ac": True, "docker": True, "tools": {"git": True}, "lanes_capacity": 8, "lanes_running": 0,
        "mem_total_gb": 64, "mem_free_pct": 60, "load1": 1.0, "cpus": 8, "cpu_speed_limit": 100,
        "repos": [], "link": {"class": "lan", "ms": 1.0},
    }
    v.update(kw)
    return v


KIND_CASES = [
    ("not provisioned", dict(provisioned=False), {}, "misfit"),
    ("unreachable", dict(reachable=False, error="timeout"), {}, "unreachable"),
    ("no lane runner", dict(lane_runner=False), {}, "misfit"),
    ("wrong arch", dict(arch="arm64"), dict(arch="x86_64"), "misfit"),
    ("battery", dict(on_ac=False), {}, "misfit"),
    ("no docker", dict(docker=False), dict(docker=True), "misfit"),
    ("missing tool", dict(tools={"git": True}), dict(tools=["claude"]), "misfit"),
    ("old runner", dict(lane_features=[]), dict(scoped_secrets=True), "misfit"),
    ("unreadable secret", dict(secrets={"A": False}), dict(secrets=["A"]), "misfit"),
    ("unchecked secret", dict(secrets={}), dict(secrets=["A"]), "stale_probe"),
    ("zero lane capacity", dict(lanes_capacity=0), {}, "misfit"),
    ("job over threads", dict(), dict(cpus=16), "misfit"),
    ("job over total RAM", dict(), dict(ram_gb=128), "misfit"),
    ("no free lanes", dict(lanes_running=8), {}, "capacity"),
    ("threads busy", dict(lanes_running=7), dict(cpus=4), "capacity"),
    ("RAM busy", dict(mem_free_pct=5), dict(ram_gb=8), "capacity"),
    ("relayed heavy", dict(link={"class": "relay"}), dict(data="heavy"), "capacity"),
]


@pytest.mark.parametrize("label,vkw,nkw,kind", KIND_CASES, ids=[c[0] for c in KIND_CASES])
def test_each_reject_branch_has_its_kind(label, vkw, nkw, kind):
    d = place(Needs(**nkw), [view(**vkw)])
    assert d.host is None
    assert d.rejected_kinds == {"w": kind}
    assert kind in REJECT_KINDS and d.rejected["w"]
