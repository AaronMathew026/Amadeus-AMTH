"""The weekly dry-run review of long-term memory."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from amadeus_amth import chat_log, heartbeat as hb_module
from amadeus_amth.clock import local_now
from amadeus_amth.heartbeat import Heartbeat
from amadeus_amth.memory import review
from amadeus_amth.memory.lt_memory import Memory


def _mem(n, days_ago, text=None):
    saved = (local_now() - timedelta(days=days_ago)).isoformat()
    return Memory(f"id-{n}", text or f"fact {n}", saved, 1.0)


class Store:
    def __init__(self, memories):
        self.memories = memories
        self.deleted = []

    def list_all(self):
        return list(self.memories)

    def delete(self, memory_id):
        self.deleted.append(memory_id)


class Agent:
    model = "m"

    def __init__(self, memories, reply='{"forget": []}'):
        self.lt_mem = Store(memories)
        self.reply = reply
        self.calls = []

    async def call_model(self, model, messages, format=None, **kwargs):
        self.calls.append(messages[-1]["content"])
        return None if self.reply is None else SimpleNamespace(content=self.reply)


def test_what_gets_reviewed():
    now = local_now()
    past = (now - timedelta(days=3)).date().isoformat()
    future = (now + timedelta(days=3)).date().isoformat()
    memories = [
        _mem(0, 5),                                  # recent: left alone
        _mem(1, 60),                                 # old
        _mem(2, 5, f"Exam on {past}"),               # recent, but its date has passed
        _mem(3, 5, f"Interview on {future}"),        # recent, date still ahead
        Memory("id-4", "no date saved", "", 1.0),    # unknown age: looked at
    ]
    assert [m.id for m in review.candidates(memories, now)] == ["id-4", "id-1", "id-2"]


def test_at_most_forty_oldest_first():
    memories = [_mem(n, 100 + n) for n in range(50)]
    picked = review.candidates(memories, local_now())
    assert len(picked) == review.MAX_CANDIDATES
    assert picked[0].id == "id-49"


def test_a_review_suggests_but_deletes_nothing(workspace):
    memories = [_mem(0, 90, "Exam on 2026-01-10"), _mem(1, 90, "The user's dog is Milo")]
    agent = Agent(memories, '{"forget": [{"id": 0, "why": "past exam"}, {"id": "7", "why": "no such"}, '
                            '{"id": "0", "why": "repeat"}, "junk"]}')
    summary = asyncio.run(review.review(agent))
    assert agent.lt_mem.deleted == []
    saved = json.loads(review.PATH.read_text(encoding="utf-8"))
    assert saved["dry_run"] is True
    assert saved["suggestions"] == [{"id": "id-0", "text": "Exam on 2026-01-10", "why": "past exam"}]
    assert summary.startswith("dry run: 1 of 2 reviewed")
    assert "[0] (saved" in agent.calls[0] and "The user's dog is Milo" in agent.calls[0]


def test_nothing_old_means_no_model_call(workspace):
    agent = Agent([_mem(0, 2)])
    assert asyncio.run(review.review(agent)).startswith("dry run: 0 of 0")
    assert agent.calls == []


@pytest.mark.parametrize("reply", [None, "not json"])
def test_a_failed_review_is_skipped(workspace, reply):
    agent = Agent([_mem(0, 90)], reply)
    assert asyncio.run(review.review(agent)).startswith("skipped")
    assert not review.PATH.exists()


# ---- on the heartbeat ----

@pytest.fixture
def quiet_user(monkeypatch):
    monkeypatch.setattr(chat_log, "last_user_time", lambda: None)


def test_it_runs_weekly_on_a_quiet_beat(workspace, quiet_user):
    beat = Heartbeat()
    agent = Agent([_mem(0, 90)])
    asyncio.run(beat._maybe_review_memory(agent))
    assert len(agent.calls) == 1 and beat.memory_review["summary"].startswith("dry run")
    asyncio.run(beat._maybe_review_memory(agent))           # within the week: not again
    assert len(agent.calls) == 1
    assert Heartbeat().memory_review == beat.memory_review  # survives a restart
    beat.memory_review["at"] = (local_now() - timedelta(days=8)).isoformat(timespec="minutes")
    asyncio.run(beat._maybe_review_memory(agent))
    assert len(agent.calls) == 2


def test_not_mid_conversation_and_not_when_off(workspace, monkeypatch):
    monkeypatch.setattr(chat_log, "last_user_time", lambda: local_now() - timedelta(minutes=2))
    agent = Agent([_mem(0, 90)])
    asyncio.run(Heartbeat()._maybe_review_memory(agent))
    monkeypatch.setattr(chat_log, "last_user_time", lambda: None)
    monkeypatch.setattr(hb_module, "MEMORY_REVIEW", False)
    asyncio.run(Heartbeat()._maybe_review_memory(agent))
    assert agent.calls == []


def test_a_failed_review_is_retried_next_beat(workspace, quiet_user):
    beat = Heartbeat()
    agent = Agent([_mem(0, 90)], reply=None)
    asyncio.run(beat._maybe_review_memory(agent))
    assert beat.memory_review == {}
    agent.reply = '{"forget": []}'
    asyncio.run(beat._maybe_review_memory(agent))
    assert beat.memory_review["summary"].startswith("dry run")
