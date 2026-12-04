"""A beat or routine that tells the user it will do something later, and
books nothing behind it, gets one nudge to schedule it."""

import asyncio

import pytest

from amadeus_amth import followups, heartbeat as hb_module, outreach
from amadeus_amth.tools import message_tool

from test_agent import make_agent, tool_call  # noqa: F401 (fixture)

PROMISE_TEXT = "The build is still running; I'll check back on it in an hour."


@pytest.fixture
def awake(monkeypatch):
    monkeypatch.setattr(hb_module, "quiet_now", lambda *a, **k: False)
    monkeypatch.setattr(message_tool, "quiet_now", lambda *a, **k: False)
    monkeypatch.setattr(hb_module, "TRIAGE", False)
    monkeypatch.setattr(hb_module, "ROUTINES", ())
    monkeypatch.setattr(followups, "on_change", None)
    monkeypatch.setattr(outreach.ntfy_tool, "send_ntfy", lambda *a, **k: "ok")


def _nudges(bot):
    return [s for s in bot.client.sent if "[Not from the user]" in (s[-1].get("content") or "")]


def test_a_promise_with_nothing_booked_gets_one_nudge(make_agent, awake):  # noqa: F811
    bot = make_agent(
        [tool_call("send_message", message=PROMISE_TEXT)],
        "Build still running; told them I'd look again.",
        [tool_call("schedule", task="Check the build", in_minutes=60)],   # the nudge books it
        "ok",
    )
    asyncio.run(bot.heartbeat.beat(bot))
    [nudge] = _nudges(bot)
    assert PROMISE_TEXT in nudge[-1]["content"]
    assert [i["what"] for i in followups.open_items()] == ["Check the build"]
    # The nudge's "ok" is not the beat's note for next time.
    assert bot.heartbeat.last_full_reply == "Build still running; told them I'd look again."


def test_a_promise_the_beat_booked_itself_needs_no_nudge(make_agent, awake):  # noqa: F811
    bot = make_agent(
        [tool_call("send_message", message=PROMISE_TEXT),
         tool_call("schedule", task="Check the build", in_minutes=60)],
        "Booked a look in an hour.",
    )
    asyncio.run(bot.heartbeat.beat(bot))
    assert _nudges(bot) == [] and len(bot.client.sent) == 2


def test_no_promise_no_nudge(make_agent, awake):  # noqa: F811
    bot = make_agent([tool_call("send_message", message="The build passed.")], "Told them.")
    asyncio.run(bot.heartbeat.beat(bot))
    assert _nudges(bot) == [] and len(bot.client.sent) == 2


def test_a_promise_that_was_never_sent_needs_no_nudge(make_agent, awake, monkeypatch):  # noqa: F811
    monkeypatch.setattr(message_tool, "quiet_now", lambda *a, **k: True)   # held back overnight
    bot = make_agent([tool_call("send_message", message=PROMISE_TEXT)], "Held it for the morning.")
    asyncio.run(bot.heartbeat.beat(bot))
    assert _nudges(bot) == []


def test_never_more_than_one_nudge(make_agent, awake):  # noqa: F811
    bot = make_agent(
        [tool_call("send_message", message=PROMISE_TEXT)],
        "Told them.",
        [tool_call("send_message", message="I'll let you know how it goes.")],   # promises again
        "ok",
        "a second nudge would get this",
    )
    asyncio.run(bot.heartbeat.beat(bot))
    assert len(_nudges(bot)) == 1
    assert len(bot.client.sent) == 4


def test_a_routine_that_promises_gets_the_same_nudge(make_agent, awake):  # noqa: F811
    bot = make_agent(
        "Morning! Lecture at 10, essay due Friday. I'll check in after your lecture.",
        [tool_call("schedule", task="Check in after the lecture", at="2099-01-01 11:30")],
        "ok",
    )
    asyncio.run(bot.heartbeat.run_routine(bot, hb_module.Routine("morning_brief", "Morning brief", "07:30", None, "morning-brief")))
    [nudge] = _nudges(bot)
    assert "I'll check in after your lecture" in nudge[-1]["content"]
    assert [i["what"] for i in followups.open_items()] == ["Check in after the lecture"]
