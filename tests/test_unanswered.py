"""Questions the agent asked that the user never answered: found in the chat
log, and handed to beats, the pre-check and routines."""

import asyncio
from datetime import datetime, timedelta

import pytest

from amadeus_amth import chat_log, heartbeat as hb_module, outreach
from amadeus_amth.clock import local_now

from test_agent import make_agent  # noqa: F401 (fixture)

NOW = None  # set per test: one clock for writing and reading


def _at(minutes_ago: float) -> datetime:
    return (NOW - timedelta(minutes=minutes_ago)).replace(second=0, microsecond=0)


def _log(moment: datetime, speaker: str, text: str):
    chat_log.CHAT_LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(chat_log.log_path(moment.date()), "a", encoding="utf-8") as f:
        f.write(f"[{moment:%H:%M}] {speaker}: {text}\n")


def _asked(minutes_ago, text="Did the interview go well?"):
    _log(_at(minutes_ago), "Amadeus", f"{chat_log.PROACTIVE_MARK} {text}")


@pytest.fixture(autouse=True)
def clock(workspace):
    global NOW
    NOW = local_now().replace(second=0, microsecond=0)


def _texts():
    return [q["text"] for q in chat_log.unanswered(now=NOW)]


def test_what_counts_as_an_unanswered_question():
    _log(_at(120), "User", "I have an interview at 2")
    _log(_at(100), "Amadeus", "Good luck! Want me to prep anything?")          # a reply: not counted
    _asked(90, "Heads up: the library closes at 6.")                            # no question
    _asked(80, "How did it go?")                                                # counted
    _log(_at(60), "Amadeus", f"Which file?\n{chat_log.OPTIONS_MARK} a.md | b.md")  # buttons: counted
    found = chat_log.unanswered(now=NOW)
    assert [q["text"] for q in found] == ["How did it go?", "Which file?"]
    assert found[1]["options"] == ["a.md", "b.md"]


def test_a_reply_from_the_user_answers_everything_before_it():
    _asked(90, "How did it go?")
    _log(_at(70), "User", "fine thanks")
    assert _texts() == []
    _asked(50, "Want the notes as a PDF?")
    assert _texts() == ["Want the notes as a PDF?"]


def test_too_fresh_or_too_old_is_left_out():
    _log(NOW - timedelta(hours=50), "Amadeus", f"{chat_log.PROACTIVE_MARK} Still up?")
    _asked(10, "Ready for the quiz?")
    assert _texts() == []


def test_at_most_three_the_latest():
    for n, minutes in enumerate((150, 140, 130, 120, 110)):
        _asked(minutes, f"Question {n}?")
    assert _texts() == ["Question 2?", "Question 3?", "Question 4?"]


def test_last_nights_question_is_still_open_this_morning():
    late = datetime.combine(NOW.date() - timedelta(days=1), datetime.min.time(), NOW.tzinfo).replace(hour=22, minute=10)
    _log(late, "Amadeus", f"{chat_log.PROACTIVE_MARK} Are you still revising?")
    assert _texts() == ["Are you still revising?"]


# ---- in the heartbeat ----

LINE = "Questions you asked them that are still unanswered"


@pytest.fixture
def awake(monkeypatch):
    monkeypatch.setattr(hb_module, "quiet_now", lambda *a: False)
    monkeypatch.setattr(hb_module, "ROUTINES", ())


def test_beats_and_the_pre_check_see_open_questions(make_agent, awake):  # noqa: F811
    _asked(90, "How did the interview go?")
    bot = make_agent('{"act": true, "reason": "open question"}', "Followed up.")
    bot.heartbeat.last_full_beat = local_now()
    asyncio.run(bot.heartbeat.beat(bot))
    for sent in bot.client.sent:
        content = sent[-1]["content"]
        assert LINE in content and "How did the interview go?" in content


def test_routines_see_them_too(make_agent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(outreach.ntfy_tool, "send_ntfy", lambda *a, **k: "ok")
    _asked(90, "Shall I book the gym slot?")
    bot = make_agent("Morning! One thing from yesterday...")
    asyncio.run(bot.heartbeat.run_routine(bot, hb_module.ROUTINES[0]))
    content = bot.client.sent[0][-1]["content"]
    assert LINE in content and "Shall I book the gym slot?" in content


def test_no_open_questions_no_line(make_agent, awake, monkeypatch):  # noqa: F811
    monkeypatch.setattr(hb_module, "TRIAGE", False)
    bot = make_agent("Nothing to do.")
    asyncio.run(bot.heartbeat.beat(bot))
    assert LINE not in bot.client.sent[0][-1]["content"]


def test_the_pre_check_counts_an_unanswered_question_as_a_reason():
    assert "unanswered for hours and still matters" in hb_module.TRIAGE_PROMPT
