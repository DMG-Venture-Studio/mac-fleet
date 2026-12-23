"""`fleet status --can-start` reads fleet.toml exactly as the runs it answers for do.

For every fleet.toml a run refuses, --can-start refuses too (exit 125) and never says yes on a default; for one
the runs accept, it answers from the limit they use.
"""

import pytest

from fleet_lib import config, status

REFUSED = {
    "limit-zero": "[local]\nload_max_per_core = 0\n",
    "limit-negative": "[local]\nload_max_per_core = -1\n",
    "limit-text": '[local]\nload_max_per_core = "x"\n',
    "limit-bool": "[local]\nload_max_per_core = true\n",
    "limit-inf": "[local]\nload_max_per_core = inf\n",
    "limit-nan": "[local]\nload_max_per_core = nan\n",
    "local-unknown-key": "[local]\nload_max = 2\n",
    "not-toml": "[local\n",
    "other-section-bad": '[lanes]\nreserve_gb = "lots"\n',
    "missing-file": None,
}


@pytest.fixture
def conf(tmp_path, monkeypatch):
    p = tmp_path / "fleet.toml"
    monkeypatch.setattr(config, "CONFIG", p)
    monkeypatch.setenv("FLEET_CONFIG", str(p))
    monkeypatch.setenv("FLEET_TEST_LOAD", "1.0/8")
    return p


@pytest.mark.parametrize("text", REFUSED.values(), ids=REFUSED.keys())
def test_can_start_refuses_every_fleet_toml_a_run_refuses(conf, text, capsys):
    if text is not None:
        conf.write_text(text)
    with pytest.raises((ValueError, OSError)):
        config.load()  # what fleet exec, run and test read first
    capsys.readouterr()
    assert status.run(can_start_only=True) == status.CONFIG_ERROR
    assert "yes" not in capsys.readouterr().out


@pytest.mark.parametrize("text,load,rc", [("", "12.0/8", 0), ("", "12.1/8", 1),
                                          ("[local]\nload_max_per_core = 2.0\n", "14.0/8", 0),
                                          ("[local]\nload_max_per_core = 1.0\n", "9.0/8", 1)])
def test_can_start_answers_from_the_limit_a_run_uses(conf, monkeypatch, text, load, rc):
    conf.write_text(text)
    monkeypatch.setenv("FLEET_TEST_LOAD", load)
    assert status.run(can_start_only=True) == rc
