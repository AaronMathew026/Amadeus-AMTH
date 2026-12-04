"""The heartbeat's calendar line: calendar_tool.upcoming() and where it goes.
gog is never run: subprocess.run is faked, and conftest points GOG_BIN at a
file that doesn't exist unless a test creates it."""

import asyncio
import subprocess
from pathlib import Path

import pytest

from amadeus_amth import heartbeat as hb_module, outreach
from amadeus_amth.clock import local_now
from amadeus_amth.tools import calendar_tool

from test_agent import make_agent  # noqa: F401 (fixture)


@pytest.fixture
def gog(tmp_path, monkeypatch):
    """An installed gog, switched on, with a fresh cache; records each run."""
    binary = tmp_path / "gog"
    binary.write_text("")
    monkeypatch.setattr(calendar_tool, "GOG", str(binary))
    monkeypatch.setattr(calendar_tool, "BEAT_CALENDAR", True)
    monkeypatch.setattr(calendar_tool, "_upcoming", None)
    runs = []
    state = {"stdout": "Fri 10:00\tFri 11:00\tLecture", "returncode": 0, "raise": None}

    def fake_run(command, capture_output, text, timeout):
        runs.append({"command": command, "timeout": timeout})
        if state["raise"]:
            raise state["raise"]
        return subprocess.CompletedProcess(command, state["returncode"], state["stdout"], "invalid_grant")

    monkeypatch.setattr(calendar_tool.subprocess, "run", fake_run)
    return runs, state


def test_upcoming_asks_for_today_and_tomorrow_read_only(gog):
    runs, _ = gog
    assert calendar_tool.upcoming() == "Fri 10:00\tFri 11:00\tLecture"
    command = runs[0]["command"]
    assert "--readonly" in command
    assert command[command.index("--from") + 1] == "today"
    assert command[command.index("--days") + 1] == "2"
    assert runs[0]["timeout"] == calendar_tool.UPCOMING_TIMEOUT


def test_upcoming_is_capped(gog):
    _, state = gog
    state["stdout"] = "\n".join(f"event {n}" for n in range(12))
    text = calendar_tool.upcoming()
    assert text.splitlines()[-1] == "(+2 more)"
    assert len(text.splitlines()) == calendar_tool.UPCOMING_LINES + 1


def test_close_calls_share_one_run_until_it_goes_stale(gog, monkeypatch):
    runs, _ = gog
    calendar_tool.upcoming()
    calendar_tool.upcoming()
    assert len(runs) == 1
    stale = calendar_tool._upcoming[0] + calendar_tool.UPCOMING_TTL + 1
    monkeypatch.setattr(calendar_tool.time, "monotonic", lambda: stale)
    calendar_tool.upcoming()
    assert len(runs) == 2


@pytest.mark.parametrize("failure", [
    {"returncode": 1},
    {"raise": subprocess.TimeoutExpired("gog", 10)},
    {"raise": PermissionError("not executable")},
])
def test_a_failing_gog_gives_none_and_is_not_retried_at_once(gog, failure):
    runs, state = gog
    state.update(failure)
    assert calendar_tool.upcoming() is None
    assert calendar_tool.upcoming() is None
    assert len(runs) == 1


def test_no_gog_or_switched_off_means_no_run(gog, monkeypatch):
    runs, _ = gog
    monkeypatch.setattr(calendar_tool, "BEAT_CALENDAR", False)
    assert calendar_tool.upcoming() is None
    monkeypatch.setattr(calendar_tool, "BEAT_CALENDAR", True)
    monkeypatch.setattr(calendar_tool, "GOG", str(Path(calendar_tool.GOG).with_name("missing")))
    assert calendar_tool.upcoming() is None
    assert runs == []


# ---- in the heartbeat ----

@pytest.fixture
def awake(monkeypatch):
    monkeypatch.setattr(hb_module, "quiet_now", lambda *a: False)
    monkeypatch.setattr(hb_module, "ROUTINES", ())


def test_triage_and_the_beat_both_see_the_calendar(make_agent, awake, monkeypatch):  # noqa: F811
    monkeypatch.setattr(calendar_tool, "upcoming", lambda: "Fri 10:00\tFri 11:00\tLecture")
    bot = make_agent('{"act": true, "reason": "lecture soon"}', "Prepped notes for the lecture.")
    bot.heartbeat.last_full_beat = local_now()  # recent, so triage really runs
    asyncio.run(bot.heartbeat.beat(bot))
    triage, beat = (sent[-1]["content"] for sent in bot.client.sent)
    for content in (triage, beat):
        assert "Their calendar, today and tomorrow:\nFri 10:00\tFri 11:00\tLecture" in content


def test_an_empty_calendar_says_so(make_agent, awake, monkeypatch):  # noqa: F811
    monkeypatch.setattr(hb_module, "TRIAGE", False)
    monkeypatch.setattr(calendar_tool, "upcoming", lambda: "")
    bot = make_agent("Nothing to do.")
    asyncio.run(bot.heartbeat.beat(bot))
    assert "Their calendar, today and tomorrow:\n(nothing on)" in bot.client.sent[0][-1]["content"]


def test_no_calendar_no_line_and_the_beat_still_runs(make_agent, awake, monkeypatch):  # noqa: F811
    monkeypatch.setattr(hb_module, "TRIAGE", False)
    monkeypatch.setattr(calendar_tool, "upcoming", lambda: None)
    bot = make_agent("Tidied the notes.")
    asyncio.run(bot.heartbeat.beat(bot))
    assert "Their calendar" not in bot.client.sent[0][-1]["content"]
    assert bot.heartbeat.last_full_reply == "Tidied the notes."


def test_quiet_hours_and_routines_never_ask_the_calendar(make_agent, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(calendar_tool, "upcoming", lambda: asked.append(1) or "Lecture")
    monkeypatch.setattr(outreach.ntfy_tool, "send_ntfy", lambda *a, **k: "ok")  # the routine's push
    monkeypatch.setattr(hb_module, "quiet_now", lambda *a: True)
    bot = make_agent("Morning! Here's your day.")
    asyncio.run(bot.heartbeat.beat(bot))          # skipped for quiet hours
    asyncio.run(bot.heartbeat.run_routine(bot, hb_module.ROUTINES[0]))
    assert asked == []
    assert "Their calendar" not in bot.client.sent[0][-1]["content"]


def test_the_suite_can_never_reach_the_real_gog():
    """conftest's GOG_BIN and BEAT_CALENDAR, as the module read them."""
    assert not Path(calendar_tool.GOG).exists()
    assert calendar_tool.BEAT_CALENDAR is False
