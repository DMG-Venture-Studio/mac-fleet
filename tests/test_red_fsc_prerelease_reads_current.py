"""A release candidate is not the release: with the release out, it must not read as current."""

from test_versions import mac, market, plugin, rows, standin  # noqa: F401 - standin is the fixture


def test_a_release_candidate_is_not_current(standin):  # noqa: F811
    m = market(standin / "mp", "mac-fleet", "fleet", "1.1.0")
    mac(standin / "workers" / "w1", [plugin(version="1.1.0-rc.1")], markets=m)
    row = rows(standin)["w1", "fleet-plugin", ""]
    assert (row.version, row.latest) == ("1.1.0-rc.1", "1.1.0")
    assert row.state in ("behind", "unknown"), f"1.1.0-rc.1 reads {row.state} beside the released 1.1.0"
