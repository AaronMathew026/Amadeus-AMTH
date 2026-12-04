"""Autonomy end to end: the heartbeat loop actually running in the background
(Heartbeat.run), against a scripted model, with the phone push captured.

The unit tests elsewhere check each decision on its own (triage, quiet hours,
a due follow-up). These check the chain: something is scheduled, the loop
wakes for it by itself, the agent runs, and the user is reached by the right
channel (live chat, phone push, or both).
"""

import asyncio
import json
import threading
import types
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from amadeus_amth import chat_log, followups, heartbeat as hb_module, outreach
from amadeus_amth.agent import Amadeus
from amadeus_amth.clock import local_now
from amadeus_amth.heartbeat import Heartbeat, Routine
from amadeus_amth.tools import heartbeat_tool, message_tool, ntfy_tool
from test_agent import FakeLongTerm, ScriptedClient, tool_call

BEAT_MARK = "[Heartbeat ·"


def _content(message):
    return (message.get("content") if isinstance(message, dict) else getattr(message, "content", "")) or ""


class RoutedClient(ScriptedClient):
    """Two scripts: one for heartbeat/routine runs, one for chats. A beat can
    start while a chat is still running (a tool call in the chat wakes the
    loop), so a single shared script would be consumed in a racy order."""

    def __init__(self, chat=(), beat=()):
        super().__init__()
        self.chat_turns, self.beat_turns = list(chat), list(beat)
        self.beat_prompts = []

    async def chat(self, model, messages, tools=None, format=None, stream=False):
        is_beat = any(BEAT_MARK in _content(m) for m in messages)
        if is_beat:
            self.beat_prompts.append(next(m for m in messages if BEAT_MARK in _content(m)))
        queue = self.beat_turns if is_beat else self.chat_turns
        self.turns = [queue.pop(0)] if queue else []
        return await super().chat(model, messages, tools, format, stream)


@pytest.fixture
def phone(monkeypatch):
    """Captures every phone push instead of sending it."""
    pushes = []

    def fake_send(message, title="", priority="default", tags=""):
        pushes.append({"message": message, "title": title, "priority": priority})
        return "Ping accepted by ntfy.sh (HTTP 200). Message id: test."

    monkeypatch.setattr(outreach.ntfy_tool, "send_ntfy", fake_send)
    return pushes


@pytest.fixture
def awake(monkeypatch):
    """Outside quiet hours, whatever the clock says."""
    monkeypatch.setattr(hb_module, "quiet_now", lambda *a, **k: False)
    monkeypatch.setattr(message_tool, "quiet_now", lambda *a, **k: False)


@pytest.fixture
def bot(workspace, monkeypatch):
    # No routines unless a test adds one: a morning brief falling due while a
    # test runs between 07:30 and 10:30 would eat the scripted turns.
    monkeypatch.setattr(hb_module, "ROUTINES", ())
    # The loop points followups.on_change at itself; put it back afterwards so
    # later tests don't poke a closed event loop.
    monkeypatch.setattr(followups, "on_change", None)
    agent = Amadeus(model="test-model", lt_mem=FakeLongTerm())
    agent.client = RoutedClient()
    agent.str_mem.client = agent.client
    return agent


async def wait_until(condition, timeout=5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out waiting for the heartbeat loop")
        await asyncio.sleep(0.02)


async def with_loop(agent, scenario, before=None):
    """Run `scenario` while the real heartbeat loop runs in the background.
    `before` runs first, on the loop, before the heartbeat starts."""
    if before is not None:
        before()
    task = asyncio.create_task(agent.heartbeat.run(agent))
    try:
        await asyncio.sleep(0.05)  # let it plan and fall asleep
        return await scenario()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def proactive_lines():
    return [t["text"] for t in chat_log.read_log() if t["proactive"]]


# ---- the loop wakes itself ----

def test_a_new_followup_wakes_the_sleeping_loop_and_reaches_the_phone(bot, phone, awake):
    async def scenario():
        assert bot.client.sent == []  # next regular beat is an hour away
        item = followups.add("Ask how the dentist went", local_now().strftime("%Y-%m-%d %H:%M"))
        bot.client.beat_turns = [
            [tool_call("send_message", message="How did the dentist go?"),
             tool_call("resolve_followup", id=item["id"], outcome="asked")],
            "Checked in about the dentist.",
        ]
        await wait_until(lambda: bot.heartbeat.last_beat is not None)
        return item

    item = asyncio.run(with_loop(bot, scenario))
    assert [p["message"] for p in phone] == ["How did the dentist go?"]  # nobody had the chat open
    assert len(bot.client.sent) == 2  # no triage: a due follow-up goes straight to a full run
    assert "Follow-ups due now" in _content(bot.client.beat_prompts[0])
    assert followups.all_items()[0]["status"] == "done"
    assert bot.heartbeat.last_full_beat is not None
    assert any("dentist" in line for line in proactive_lines())
    remembered = [m["content"] for m in bot.str_mem.memory[1:]]
    assert len(remembered) == 1 and remembered[0].startswith("(reached out ")


def test_a_followup_scheduled_in_chat_is_delivered_by_the_loop(bot, phone, awake):
    """The whole chain: the user mentions something, the agent writes a
    follow-up, the background loop wakes for it and checks in by itself."""
    due = local_now().strftime("%Y-%m-%d %H:%M")  # stands in for "tomorrow, after the interview"
    bot.client.chat_turns = [
        [tool_call("add_followup", what="Ask how the Google interview went", due=due)],
        "Good luck! I'll check in afterwards.",
    ]
    bot.client.beat_turns = [
        [tool_call("send_message", message="How did the Google interview go?")],
        "Asked about the interview.",
    ]

    async def scenario():
        reply = await bot.chat("I've got my Google interview at 2pm tomorrow")
        await wait_until(lambda: phone)
        await wait_until(lambda: bot.heartbeat.last_beat is not None)
        return reply

    reply = asyncio.run(with_loop(bot, scenario))
    assert reply == "Good luck! I'll check in afterwards."
    assert phone[0]["message"] == "How did the Google interview go?"
    # Raised once: surfaced, so the next beat doesn't ask again.
    assert followups.due_now() == [] and followups.all_items()[0]["surfaced"]


def test_a_booked_wake_runs_in_quiet_hours_and_reads_back_its_reason(bot, phone, monkeypatch):
    monkeypatch.setattr(hb_module, "quiet_now", lambda *a, **k: True)
    monkeypatch.setattr(message_tool, "quiet_now", lambda *a, **k: True)
    bot.client.beat_turns = [
        [tool_call("send_message", message="The build failed.", urgent=True)],
        "Told them about the build.",
    ]

    async def scenario():
        bot.heartbeat.wake_in(0.01, "Check whether the overnight build finished")  # ~0.6 s
        await wait_until(lambda: bot.heartbeat.last_beat is not None)

    asyncio.run(with_loop(bot, scenario))
    prompt = _content(bot.client.beat_prompts[0])
    assert "You asked to be woken for this: Check whether the overnight build finished" in prompt
    assert phone == [{"message": "The build failed.", "title": phone[0]["title"], "priority": "high"}]
    assert bot.heartbeat.wakes == []  # used up


def test_the_agent_books_its_own_wake_and_it_survives_a_restart(bot, phone, awake):
    bot.client.chat_turns = [
        [tool_call("wake_me_in", minutes=30, reason="See if the deploy finished")],
        "I'll check back in half an hour.",
    ]
    asyncio.run(bot.chat("Keep an eye on the deploy for me"))
    booked = bot.heartbeat.wakes
    assert len(booked) == 1 and booked[0]["reason"] == "See if the deploy finished"
    assert timedelta(minutes=29) < booked[0]["at"] - local_now() <= timedelta(minutes=30)

    # A restart (new Heartbeat) reloads it from workspace/state/heartbeat.json.
    restarted = Heartbeat()
    assert [w["reason"] for w in restarted.wakes] == ["See if the deploy finished"]

    # Time passes: the booking is due, and the loop runs it.
    bot.heartbeat.wakes[0]["at"] = local_now() - timedelta(seconds=1)
    bot.client.beat_turns = [[tool_call("send_message", message="Deploy's done.")], "Reported the deploy."]

    async def scenario():
        await wait_until(lambda: bot.heartbeat.last_beat is not None)

    asyncio.run(with_loop(bot, scenario))
    assert "See if the deploy finished" in _content(bot.client.beat_prompts[0])
    assert phone[0]["message"] == "Deploy's done."


def test_a_watch_keeps_running_remembers_its_last_run_and_stops_when_told(bot, phone, monkeypatch):
    # Quiet hours and triage would both have skipped a plain beat: a watch runs anyway.
    monkeypatch.setattr(hb_module, "quiet_now", lambda *a, **k: True)
    bot.client.chat_turns = [
        [tool_call("watch_every", minutes=5, task="Read tmux session cc and steer Claude to production")],
        "Watching it every five minutes.",
    ]
    asyncio.run(bot.chat("Liaise with cc every 5 minutes until I say stop"))
    [watch] = bot.heartbeat.watches()
    assert watch["id"] in bot.build_system_prompt()  # a chat knows what is set

    # A restart keeps it, even one that outlasted the grace window.
    watch["at"] = local_now() - timedelta(hours=5)
    bot.heartbeat._save()
    assert [w["id"] for w in Heartbeat().watches()] == [watch["id"]]

    bot.client.beat_turns = [
        "Claude asked about tests; told it to run them.",
        [tool_call("stop_watch", id=watch["id"])],
        "Build shipped; stopped watching.",
    ]

    async def scenario():
        await wait_until(lambda: bot.heartbeat.last_beat is not None)
        [rebooked] = bot.heartbeat.watches()  # not used up
        assert timedelta(minutes=4) < rebooked["at"] - local_now() <= timedelta(minutes=5)
        assert "told it to run them" in rebooked["last"]
        # The next run is handed what the last one did, and can stop the watch.
        rebooked["at"] = local_now() - timedelta(seconds=1)
        bot.heartbeat.poke()
        await wait_until(lambda: not bot.heartbeat.watches())

    asyncio.run(with_loop(bot, scenario))
    prompt = _content(bot.client.beat_prompts[-1])
    assert "Standing watch" in prompt and "told it to run them" in prompt


def test_a_routine_buzzes_the_phone_even_with_the_chat_open_and_runs_once(bot, phone, awake, monkeypatch):
    slot = local_now() - timedelta(minutes=1)
    if slot.date() != local_now().date():
        pytest.skip("too close to midnight for a same-day slot")
    routine = Routine("test_brief", "Morning brief", slot.strftime("%H:%M"), None, "morning-brief")
    monkeypatch.setattr(hb_module, "ROUTINES", (routine,))
    bot.client.beat_turns = ["Morning! Lecture at 10, gym at 6."]

    queues = []

    def open_chat():  # the chat is open on a device before the brief is due
        queues.append(outreach.subscribe())

    async def scenario():
        try:
            await wait_until(lambda: phone and not queues[0].empty())
            return queues[0].get_nowait()
        finally:
            outreach.unsubscribe(queues[0])

    live = asyncio.run(with_loop(bot, scenario, before=open_chat))
    assert live["type"] == "message" and live["text"] == "Morning! Lecture at 10, gym at 6."
    assert phone[0]["message"] == "Morning! Lecture at 10, gym at 6."  # pushed anyway, like an alarm
    # Marked as run today, and saved: a restart doesn't send it again.
    slot_after_restart = Heartbeat()._routine_slots()[0][1]
    assert slot_after_restart.date() > local_now().date()


def test_the_loop_survives_a_beat_that_crashes(bot, monkeypatch, awake):
    calls = []

    async def flaky_beat(agent):
        calls.append(local_now())
        if len(calls) == 1:
            raise RuntimeError("boom")
        bot.heartbeat._take_due_wakes()
        bot.heartbeat.last_beat = {"at": "now", "reply": "ok", "skipped": False}

    async def fast_sleep(seconds):  # the 60 s back-off after an error
        await asyncio.sleep(0)

    fake_asyncio = types.SimpleNamespace(**{k: getattr(asyncio, k) for k in dir(asyncio) if not k.startswith("__")})
    fake_asyncio.sleep = fast_sleep
    monkeypatch.setattr(hb_module, "asyncio", fake_asyncio)
    monkeypatch.setattr(bot.heartbeat, "beat", flaky_beat)

    async def scenario():
        bot.heartbeat.wake_in(0.001, "check")
        await wait_until(lambda: len(calls) >= 2)

    asyncio.run(with_loop(bot, scenario))
    assert len(calls) == 2  # crashed once, carried on


# ---- how a message reaches the user ----

def test_delivery_picks_the_channel(workspace, phone):
    async def run():
        results = {"closed": outreach.post("Nobody's watching")}
        queue = outreach.subscribe()
        try:
            results["open"] = outreach.post("You're here")
            results["open+push"] = outreach.post("Brief", push=True)
            results["urgent"] = outreach.post("Now!", urgent=True)
            await asyncio.sleep(0)
            results["live"] = [queue.get_nowait()["text"] for _ in range(3)]
        finally:
            outreach.unsubscribe(queue)
        return results

    r = asyncio.run(run())
    assert r["closed"] == "Message saved to the chat and pushed to their phone."
    assert r["open"] == "Message shown live in the chat."
    assert r["open+push"] == "Message shown live in the chat and pushed to their phone."
    assert r["live"] == ["You're here", "Brief", "Now!"]
    assert [p["message"] for p in phone] == ["Nobody's watching", "Brief"]  # "Now!" was shown live
    assert len(proactive_lines()) == 4  # every one is in the chat log


def test_a_failed_push_is_reported_back_to_the_agent(workspace, monkeypatch):
    monkeypatch.delenv("TOPIC_URL", raising=False)
    result = outreach.post("Anyone there?")
    assert result.startswith("Message saved to the chat and phone push failed")
    assert "TOPIC_URL is not set" in result


def test_send_message_holds_back_in_quiet_hours_unless_urgent(workspace, phone, monkeypatch):
    monkeypatch.setattr(message_tool, "quiet_now", lambda *a, **k: True)
    assert message_tool.send_message("fyi").startswith("Not sent: it's quiet hours")
    assert phone == []
    assert "pushed to their phone" in message_tool.send_message("Your flight's cancelled", urgent=True)
    assert phone[0]["priority"] == "high"


def test_the_agent_paces_itself_or_asks_when_it_may_not(workspace, phone):
    hb = Heartbeat()
    tools = heartbeat_tool.build_functions(hb)
    assert tools["set_heartbeat"](2, "too fast").startswith("Error")
    assert "Heartbeat set to every 15 minutes" in tools["set_heartbeat"](15, "exam tonight")
    assert hb.interval == 15 and hb.last_change["by"] == "Amadeus"
    assert timedelta(minutes=14) < hb.next_beat_at - local_now() <= timedelta(minutes=15)

    hb.set_agent_can_adjust(False)
    result = tools["set_heartbeat"](120, "quiet weekend")
    assert "went to the user as a request" in result and hb.interval == 15
    assert hb.request["minutes"] == 120
    assert "every 120 minutes" in phone[-1]["message"]  # they were asked
    hb.answer_request(apply=True)
    assert hb.interval == 120 and hb.request is None


# ---- the wire ----

def test_ntfy_push_wire_format(monkeypatch):
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received["path"] = self.path
            received["headers"] = dict(self.headers)
            received["body"] = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
            payload = json.dumps({"id": "abc123", "event": "message"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("TOPIC_URL", f"http://127.0.0.1:{server.server_port}/my-topic")
        result = ntfy_tool.send_ntfy("Lecture moved to 11 🙂", title="Amadeus", priority="high", tags="speech_balloon")
    finally:
        server.shutdown()
    assert result.startswith("Ping accepted") and "abc123" in result
    assert received["path"] == "/my-topic"
    assert received["body"] == "Lecture moved to 11 🙂"
    assert received["headers"]["Priority"] == "high"
    assert received["headers"]["Tags"] == "speech_balloon"
