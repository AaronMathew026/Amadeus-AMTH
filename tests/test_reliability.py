"""Regressions for the faults found in the live server's log on 2026-12-01:
fenced JSON from the model, booked beats firing early, consolidation losing
conversation, duplicate routines, the midnight rollover, and gaps in the
always-refused terminal rules."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from amadeus_amth import chat_log, heartbeat as hb_module
from amadeus_amth.clock import local_now
from amadeus_amth.heartbeat import Heartbeat
from amadeus_amth.memory.str_memory import STR_Memory
from amadeus_amth.structured import parse_json
from amadeus_amth.tools.terminal_linux import AccessLevel, TerminalError, check_command


# ---- parse_json ----

@pytest.mark.parametrize("text", [
    '{"act": true, "reason": "x"}',
    '```json\n{"act": true, "reason": "x"}\n```',
    '```\n{"act": true, "reason": "x"}\n```',
    '<think>hmm {not json}</think>\n```json\n{"act": true, "reason": "x"}\n```',
    'Here you go: {"act": true, "reason": "x"} — done.',
    '{"act": true, "reason": "x"',           # cut off before the closing brace
    '{"act": true, "reason": "x',            # ...or inside the last string
    '```json\n{"act": true, "reason": "x"',  # ...inside an unclosed fence
])
def test_parse_json_reads_what_models_actually_send(text):
    assert parse_json(text) == {"act": True, "reason": "x"}


@pytest.mark.parametrize("text", [None, "", "no json here", "[1, 2]", "{broken"])
def test_parse_json_returns_none_when_there_is_no_object(text):
    assert parse_json(text) is None


# ---- booked beats ----

def test_a_booking_waits_for_its_own_time(workspace):
    beat = Heartbeat()
    beat.next_beat_at = local_now() - timedelta(seconds=1)  # the regular beat is due now
    beat.wake_in(240, "05:45 pre-wake")
    # The regular beat must not pick the booking's reason up early.
    assert beat._take_due_wakes() == []
    assert beat.wake_reason == "05:45 pre-wake"
    beat.wakes[0]["at"] = local_now() - timedelta(seconds=1)
    assert [w["reason"] for w in beat._take_due_wakes()] == ["05:45 pre-wake"]
    assert beat.wakes == []


def test_bookings_survive_a_restart_and_close_ones_merge(workspace):
    beat = Heartbeat()
    beat.wake_in(30, "first")
    beat.wake_in(30.2, "batch grew")  # within a minute: the newer reason replaces it
    beat.wake_in(90, "later")
    assert [w["reason"] for w in beat.wakes] == ["batch grew", "later"]
    again = Heartbeat()
    assert [w["reason"] for w in again.wakes] == ["batch grew", "later"]
    assert again.next_wake() <= local_now() + timedelta(minutes=31)


def test_bookings_long_overdue_after_downtime_are_dropped(workspace):
    beat = Heartbeat()
    beat.wake_in(30, "stale")
    beat.wakes[0]["at"] = local_now() - hb_module.ROUTINE_GRACE - timedelta(minutes=5)
    beat._save()
    assert Heartbeat().wakes == []


# ---- consolidation ----

class _Agent:
    def __init__(self, reply):
        self.reply = reply
        self.model = "m"
        self.lt_mem = SimpleNamespace(save_memory=lambda fact: ("id", False))

    def persona_text(self):
        return ""

    async def call_model(self, *args, **kwargs):
        return SimpleNamespace(content=self.reply)


def _chat(workspace):
    chat_log.append_log("User", "My exam moved to Friday")
    chat_log.append_log("Amadeus", "Noted.")


def test_a_failed_consolidation_leaves_the_turns_unseen(workspace, monkeypatch):
    monkeypatch.setattr(chat_log, "last_user_time", lambda: None)
    _chat(workspace)
    beat = Heartbeat()
    asyncio.run(beat._maybe_consolidate(_Agent("not json at all")))
    assert beat.consolidated.get("turns", 0) == 0  # still to read
    asyncio.run(beat._maybe_consolidate(_Agent('```json\n{"core_memory": "Exam Fri", "facts": ["Exam moved to Friday"]}\n```')))
    assert beat.consolidated["turns"] == 2
    assert "core memory rewritten" in beat.consolidated["summary"]


def test_last_user_time_looks_back_past_midnight(workspace, monkeypatch):
    yesterday = (local_now() - timedelta(days=1)).date()
    chat_log.CHAT_LOG_DIR.mkdir(parents=True, exist_ok=True)
    chat_log.log_path(yesterday).write_text("[23:50] User: still up\n", encoding="utf-8")
    chat_log.today_log().write_text("", encoding="utf-8")
    moment = chat_log.last_user_time()
    assert moment is not None and moment.date() == yesterday and (moment.hour, moment.minute) == (23, 50)


# ---- routines ----

def test_a_routine_already_sent_today_is_not_sent_again(workspace, monkeypatch):
    posted = []
    monkeypatch.setattr(hb_module.outreach, "post", lambda text, push=False: posted.append(text))

    class Agent:
        UNREACHABLE_REPLY = "x"
        prompts = []

        async def chat(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return "SKIP"

        async def remember_sent(self, sent):
            pass

    agent = Agent()
    asyncio.run(Heartbeat().run_routine(agent, hb_module.ROUTINES[0]))
    assert posted == []
    assert "Your last messages" in agent.prompts[0] or "You last reached out" in agent.prompts[0]


# ---- short-term memory ----

def test_condense_without_a_summary_keeps_the_conversation():
    class Client:
        async def chat(self, **kwargs):
            return SimpleNamespace(message=SimpleNamespace(content=""))

    mem = STR_Memory("sys", "m", Client(), max_chars=1000)
    mem.memory += [{"role": "user", "content": "a" * 300}, {"role": "assistant", "content": "b" * 300}]
    snapshot = mem.memory[1:]
    asyncio.run(mem.condense_memory(snapshot))
    assert len(mem.memory) == 3 and mem._condensing == 0


# ---- the always-refused terminal rules ----

@pytest.mark.parametrize("command", [
    "rm -rf ~/", "rm -rf $HOME/", 'rm -rf "$HOME"', "rm -rf ${HOME}", "rm -rf /home/someone/",
    "rm -rf /usr/", "rm -rf '/etc'", "rm -rf ./build /usr/", "rm --recursive /var",
    "bash -c 'rm -rf ~'", 'sh -c "rm -rf /"',
])
def test_critical_deletes_are_refused_however_written(command):
    with pytest.raises(TerminalError, match="refused at every access level"):
        check_command(command, AccessLevel.UNRESTRICTED)


@pytest.mark.parametrize("command", [
    "rm -rf build", "rm -rf ~/projects/old", "rm ~/notes.txt", "rm -rf /tmp/x",
    "rm -rf $HOME/.cache/pip", "echo 'rm -rf /'", "rm -rf /usr/local/share/foo", "bash -c 'ls ~'",
])
def test_everyday_deletes_are_not_caught_by_the_critical_rules(command):
    # They may still ask for approval (a recursive delete does, in "ask" mode),
    # but never as an always-refused command.
    try:
        check_command(command, AccessLevel.UNRESTRICTED)
    except TerminalError as e:
        assert "refused at every access level" not in str(e)
