"""Check-ins booked a day before the deadlines consolidation reads about."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from amadeus_amth import deadlines, followups
from amadeus_amth.clock import coerce, local_now
from amadeus_amth.memory import sleep_time

FMT = "%Y-%m-%d %H:%M"


@pytest.fixture
def now(workspace, monkeypatch):
    monkeypatch.setattr(followups, "on_change", None)
    return local_now().replace(second=0, microsecond=0)


def _in_days(now, days, hour=12):
    return (now + timedelta(days=days)).replace(hour=hour, minute=0)


def _due(item):
    return coerce(datetime.fromisoformat(item["due"]))


def test_a_deadline_gets_one_check_in_a_day_before(now):
    due = _in_days(now, 3)
    assert deadlines.book([{"what": "History essay", "due": due.strftime(FMT)}], now=now) == 1
    [task] = followups.open_items()
    assert _due(task) == due - timedelta(hours=24)
    assert "History essay" in task["what"] and task["what"].startswith("Deadline in 24 h")
    assert not task["every"]


def test_a_date_without_a_time_means_the_end_of_that_day(now):
    day = (now + timedelta(days=3)).date()
    deadlines.book([{"what": "Lab report", "due": day.isoformat()}], now=now)
    [task] = followups.open_items()
    assert _due(task) == coerce(datetime.combine(day - timedelta(days=1), datetime.min.time())).replace(hour=23, minute=59)


@pytest.mark.parametrize("due", [
    lambda now: now - timedelta(hours=2),                         # already past
    lambda now: now + timedelta(hours=10),                        # the slot would be in the past
    lambda now: now + timedelta(hours=24, minutes=30),            # the slot is under an hour away
    lambda now: now + timedelta(days=40),                         # too far ahead to book now
])
def test_slots_that_cannot_help_are_skipped(now, due):
    assert deadlines.book([{"what": "Quiz", "due": due(now).strftime(FMT)}], now=now) == 0
    assert followups.open_items() == []


def test_junk_entries_are_ignored(now):
    junk = ["essay", None, {"what": ""}, {"what": "x", "due": "next Monday"}, {"due": "2026-12-20"}, 5]
    assert deadlines.book(junk, now=now) == 0
    assert deadlines.book(None, now=now) == 0
    assert deadlines.book("not a list", now=now) == 0


def test_the_same_deadline_is_never_booked_twice(now):
    entry = {"what": "History essay", "due": _in_days(now, 3).strftime(FMT)}
    deadlines.book([entry], now=now)
    assert deadlines.book([{**entry, "what": "  history ESSAY! "}], now=now) == 0
    assert len(followups.open_items()) == 1


def test_a_cancelled_check_in_is_not_booked_again(now):
    entry = {"what": "History essay", "due": _in_days(now, 3).strftime(FMT)}
    deadlines.book([entry], now=now)
    followups.resolve(followups.open_items()[0]["id"], status="dropped")
    assert deadlines.book([entry], now=now) == 0
    assert followups.open_items() == []


def test_a_task_the_agent_booked_near_the_slot_covers_it(now):
    due = _in_days(now, 3)
    followups.add("Ask how the essay is going", due - timedelta(hours=24) + timedelta(minutes=40))
    assert deadlines.book([{"what": "History essay", "due": due.strftime(FMT)}], now=now) == 0


def test_a_repeating_task_near_the_slot_does_not_cover_it(now):
    due = _in_days(now, 3)
    followups.add("Watch the tmux session", due - timedelta(hours=24), every=15)
    assert deadlines.book([{"what": "History essay", "due": due.strftime(FMT)}], now=now) == 1


def test_a_moved_deadline_moves_its_check_in(now):
    first, moved = _in_days(now, 3), _in_days(now, 5)
    deadlines.book([{"what": "History essay", "due": first.strftime(FMT)}], now=now)
    assert deadlines.book([{"what": "History essay", "due": moved.strftime(FMT)}], now=now) == 1
    [task] = followups.open_items()
    assert _due(task) == moved - timedelta(hours=24)
    old = next(i for i in followups.all_items() if i["status"] == "dropped")
    assert "moved" in old["outcome"]


def test_at_most_five_per_pass(now):
    entries = [{"what": f"Deadline {n}", "due": _in_days(now, 2 + n).strftime(FMT)} for n in range(8)]
    assert deadlines.book(entries, now=now) == deadlines.MAX_PER_PASS


def test_consolidation_books_what_it_lists(now):
    due = _in_days(now, 3).strftime(FMT)

    class Agent:
        model = "m"
        lt_mem = SimpleNamespace(save_memory=lambda fact: ("id", False))

        def persona_text(self):
            return ""

        async def call_model(self, model, messages, format=None, **kwargs):
            assert "deadlines" in format["properties"]
            assert "deadlines" not in format["required"]
            return SimpleNamespace(content=(
                '{"core_memory": "Essay due", "facts": [], '
                f'"deadlines": [{{"what": "History essay", "due": "{due}"}}]}}'
            ))

    turns = [{"day": now.date().isoformat(), "role": "user", "time": "10:00", "text": f"essay due {due}"}]
    summary = asyncio.run(sleep_time.consolidate(Agent(), turns))
    assert summary.endswith("1 deadline check-in booked")
    assert len(followups.open_items()) == 1
