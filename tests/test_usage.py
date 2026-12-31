"""`fleet usage`: plan limits kept from Claude Code's status line JSON."""

import io
import json
import sys

import pytest

from fleet_lib import cli, config, usage

NOW = 1_800_000_000
DAY = 86400
RESET = NOW + 5 * DAY  # two days into the week


def payload(week=None, five=None, resets=RESET):
    limits = {}
    if week is not None:
        limits["seven_day"] = {"used_percentage": week, "resets_at": resets}
    if five is not None:
        limits["five_hour"] = {"used_percentage": five, "resets_at": NOW + 3600}
    return {"model": {"id": "x"}, "rate_limits": limits}


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE", tmp_path)
    return tmp_path


def week(now=NOW):
    return usage.report("me", now)[0]["windows"]["seven_day"]


def test_use_left_and_pace():
    usage.record(payload(30), now=NOW)
    w = week()
    assert (w["used_pct"], w["left_pct"], w["resets_at"]) == (30, 70, RESET)
    assert (w["pct_per_day"], w["at_reset_pct"], w["runs_out_at"]) == (15, 105, NOW + round(70 / 15 * DAY))


def test_a_plan_without_a_5_hour_limit_shows_none():
    usage.record(payload(30), now=NOW)
    assert usage.report("me", NOW)[0]["windows"]["five_hour"] is None
    assert "5-hour" not in usage.text(usage.report("me", NOW))


def test_an_idle_session_repeating_an_old_reading_does_not_lower_it():
    usage.record(payload(30), now=NOW)
    usage.record(payload(12, resets=RESET + 1), now=NOW + 60)
    assert week(NOW + 60)["used_pct"] == 30


def test_last_weeks_reading_is_not_this_weeks():
    usage.record(payload(90, resets=RESET - 7 * DAY), now=NOW - 3 * DAY)
    assert week()["ended"] and "no reading since" in usage.text(usage.report("me", NOW))
    usage.record(payload(4), now=NOW)
    usage.record(payload(90, resets=RESET - 7 * DAY), now=NOW + 5)
    assert week(NOW + 5)["used_pct"] == 4


def test_no_pace_in_the_first_hours_of_a_window():
    usage.record(payload(2, resets=NOW + 7 * DAY - 600), now=NOW)
    assert week()["at_reset_pct"] is None


def test_an_unchanged_reading_is_not_kept_every_time(state):
    for s in range(50):
        usage.record(payload(30), now=NOW + s)
    assert len(usage.readings("me")) == 1
    usage.record(payload(30), now=NOW + usage.REPEAT_S + 1)
    assert week(NOW + usage.REPEAT_S + 1)["age_s"] == 0


def test_a_line_cut_off_by_a_crash_loses_only_itself(state):
    usage.record(payload(30), now=NOW)
    with (state / "usage" / "me.jsonl").open("a") as f:
        f.write('{"ts": 18')
    usage.record(payload(31), now=NOW + 5)
    assert [r["windows"]["seven_day"]["pct"] for r in usage.readings("me")] == [30, 31]


def test_a_long_history_is_trimmed(monkeypatch):
    monkeypatch.setattr(usage, "PRUNE_BYTES", 10)
    usage.record(payload(9), now=NOW - usage.KEEP_S - 1)
    usage.record(payload(30), now=NOW)
    assert len(usage.readings("me")) == 1


@pytest.mark.parametrize("raw", ["", "not json", "[]", "{}", '{"rate_limits": null}',
                                 '{"rate_limits": {"seven_day": {"used_percentage": null, "resets_at": 5}}}',
                                 '{"rate_limits": {"seven_day": {"used_percentage": NaN, "resets_at": 5}}}'])
def test_record_never_fails_a_session(raw, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    assert cli.main(["usage", "record"]) == 0
    assert capsys.readouterr().out.strip() == "" and usage.report() == []


def test_the_commands(monkeypatch, capsys):
    assert cli.main(["usage"]) == 0
    assert "statusLine" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload(30, five=55, resets=4_000_000_000))))
    assert cli.main(["usage", "record", "--account", "gerry"]) == 0
    assert capsys.readouterr().out.startswith("week 30% (resets ")
    assert cli.main(["usage", "--json"]) == 0
    (got,) = json.loads(capsys.readouterr().out)
    assert got["account"] == "gerry" and got["windows"]["seven_day"]["left_pct"] == 70


def test_an_account_name_cannot_leave_the_folder():
    with pytest.raises(ValueError):
        usage.record(payload(30), account="../x", now=NOW)
