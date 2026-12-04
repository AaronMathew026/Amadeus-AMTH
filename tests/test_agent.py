"""The agent loop against a scripted model: what gets committed, what the
model is sent, ask_user, approvals, the empty-reply fallback, and heartbeats
that leave the conversation alone."""

import asyncio
import threading
from types import SimpleNamespace

import ollama
import pytest

from amadeus_amth import agent as agent_module, outreach
from amadeus_amth.agent import LOST_THREAD_REPLY, Amadeus
from amadeus_amth.memory.lt_memory import Memory


def tool_call(name, **arguments):
    return ollama.Message.ToolCall(function=ollama.Message.ToolCall.Function(name=name, arguments=arguments))


class ScriptedClient:
    """Plays back one scripted turn per model call, recording what it was sent.
    A turn is a string (the reply) or a list of tool calls."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.sent = []

    async def chat(self, model, messages, tools=None, format=None, stream=False):
        self.sent.append(messages)
        turn = self.turns.pop(0) if self.turns else ""

        async def chunks():
            if isinstance(turn, list):
                yield SimpleNamespace(message=SimpleNamespace(content="", thinking=None, tool_calls=turn))
            else:
                yield SimpleNamespace(message=SimpleNamespace(content=turn, thinking=None, tool_calls=None))

        return chunks()


class FakeLongTerm:
    def __init__(self, memories=()):
        self.memories = list(memories)
        self.queries = []

    def retrieve_memory(self, query, top_k=5):
        self.queries.append(query)
        return self.memories

    def count(self):
        return len(self.memories)


@pytest.fixture
def make_agent(workspace):
    def build(*turns, memories=()):
        bot = Amadeus(model="test-model", lt_mem=FakeLongTerm(memories))
        bot.client = ScriptedClient(*turns)
        bot.str_mem.client = bot.client
        return bot

    return build


def committed(bot):
    return bot.str_mem.memory[1:]


def test_recalled_memories_are_sent_but_not_committed(make_agent):
    bot = make_agent("Milo's doing great.", memories=[Memory("id1", "The user's dog is Milo", "2026-06-01", 0.8)])
    reply = asyncio.run(bot.chat("how's my dog?"))
    assert reply == "Milo's doing great."
    sent_user = bot.client.sent[0][-1]["content"]
    assert "The user's dog is Milo" in sent_user
    assert all("The user's dog is Milo" not in (m.get("content") or "") for m in committed(bot))
    assert [m["role"] for m in committed(bot)] == ["user", "assistant"]


def test_short_messages_are_recalled_with_context(make_agent):
    bot = make_agent("Sure thing.", "Done.")
    asyncio.run(bot.chat("Should I book the train to Leeds for Friday morning or afternoon?"))
    asyncio.run(bot.chat("yes"))
    assert bot.lt_mem.queries[-1].endswith("yes") and "Sure thing." in bot.lt_mem.queries[-1]


def test_commit_false_leaves_the_conversation_alone(make_agent):
    bot = make_agent("logged")
    asyncio.run(bot.chat("Heartbeat.", commit=False, recall=False))
    assert committed(bot) == []
    assert bot.lt_mem.queries == []


def test_empty_reply_never_resends_an_old_one(make_agent):
    bot = make_agent("An earlier answer about trains.", "", "")
    asyncio.run(bot.chat("first"))
    reply = asyncio.run(bot.chat("second"))
    assert reply == LOST_THREAD_REPLY


def test_ask_user_ends_the_turn_with_buttons(make_agent):
    bot = make_agent([tool_call("ask_user", question="Which file?", options=["notes.md", "plan.md", "plan.md"])])
    events = []
    reply = asyncio.run(bot.chat("tidy my notes", on_event=events.append, interactive=True))
    assert reply == "Which file?"
    assert {"type": "options", "options": ["notes.md", "plan.md"]} in events
    assert len(bot.client.sent) == 1  # no second model call: the user answers next
    assert "Options offered: notes.md / plan.md" in committed(bot)[-1]["content"]


def test_ask_user_on_a_heartbeat_is_refused(make_agent):
    bot = make_agent([tool_call("ask_user", question="?", options=["a", "b"])], "Messaged them instead.")
    reply = asyncio.run(bot.chat("Heartbeat.", commit=False))
    assert reply == "Messaged them instead."
    tool_turn = bot.client.sent[1][-1]
    assert tool_turn["role"] == "tool" and tool_turn["content"].startswith("Error: ask_user only works")


def test_tool_cards_and_trimmed_commit(make_agent, monkeypatch):
    bot = make_agent([tool_call("read_file", path="big.txt")], "It's long.")
    (bot_ws := agent_module.FUNCTIONS["write_file"])("big.txt", "q" * 5000)
    events = []
    asyncio.run(bot.chat("read big.txt", on_event=events.append))
    kinds = [e["type"] for e in events]
    assert "tools" in kinds and "tool_result" in kinds
    call = next(e for e in events if e["type"] == "tools")["calls"][0]
    assert call["name"] == "read_file" and "big.txt" in call["args"]
    tool_msg = next(m for m in committed(bot) if m["role"] == "tool")
    assert len(tool_msg["content"]) < 1000  # trimmed on the way into memory
    assert len(bot.client.sent[1][-1]["content"]) == 5000  # but the exchange saw it all
    assert bot_ws


def test_risky_command_shows_an_approval_card(make_agent, monkeypatch):
    monkeypatch.setattr(agent_module.terminal_linux, "ACCESS_LEVEL", agent_module.terminal_linux.AccessLevel.MEDIUM)
    bot = make_agent([tool_call("run_command", command="rm -rf build")], "That deletes build/; OK?")
    events = []
    asyncio.run(bot.chat("clean the build", on_event=events.append, interactive=True))
    approval = next(e for e in events if e["type"] == "approval")
    assert approval["command"] == "rm -rf build" and "recursively" in approval["reason"]


def test_beats_only_keep_what_they_sent(make_agent, monkeypatch):
    monkeypatch.setattr(outreach.ntfy_tool, "send_ntfy", lambda *a, **k: "ok")
    monkeypatch.setattr(agent_module.message_tool, "quiet_now", lambda: False)
    bot = make_agent([tool_call("send_message", message="Interview's at 2, good luck!")], "Sent a good-luck message.")
    reply = asyncio.run(bot.heartbeat._run_unprompted(bot, "Heartbeat."))
    assert reply == "Sent a good-luck message."
    memory = committed(bot)
    assert len(memory) == 1 and memory[0]["role"] == "assistant"
    assert memory[0]["content"].startswith("(reached out ") and "good luck" in memory[0]["content"]


def test_stop_keeps_a_trace(make_agent):
    class Hanging(ScriptedClient):
        async def chat(self, *a, **k):
            await asyncio.sleep(10)

    async def run():
        bot = make_agent()
        bot.client = Hanging()
        task = asyncio.create_task(bot.chat("write me an essay"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return bot

    bot = asyncio.run(run())
    assert committed(bot)[-1]["content"] == agent_module.STOPPED_NOTE


def test_system_prompt_has_no_hardcoded_name(make_agent, workspace):
    (workspace / "IDENTITY.md").write_text("- **Name:** Nova", encoding="utf-8")
    bot = make_agent()
    assert "You are Amadeus" not in bot.system_prompt
    assert "courteous and precise" not in bot.system_prompt
    assert "Nova" in bot.system_prompt


# ---- heartbeat decisions ----

from datetime import timedelta  # noqa: E402

from amadeus_amth import chat_log, followups, heartbeat as heartbeat_module  # noqa: E402
from amadeus_amth.clock import local_now  # noqa: E402


def test_quiet_hours_skip_the_beat_without_a_model_call(make_agent, monkeypatch):
    monkeypatch.setattr(heartbeat_module, "quiet_now", lambda *a: True)
    bot = make_agent("should not run")
    asyncio.run(bot.heartbeat.beat(bot))
    assert bot.client.sent == []
    assert bot.heartbeat.last_beat["skipped"]


def test_triage_can_skip_a_beat(make_agent, monkeypatch):
    monkeypatch.setattr(heartbeat_module, "quiet_now", lambda *a: False)
    bot = make_agent('{"act": false, "reason": "nothing new"}', "should not run")
    bot.heartbeat.last_full_beat = local_now()
    asyncio.run(bot.heartbeat.beat(bot))
    assert len(bot.client.sent) == 1  # just the triage call
    assert bot.heartbeat.last_beat["reply"] == "skipped: nothing new"
    beats = [t["text"] for t in chat_log.read_log(include_housekeeping=True)]
    assert any("skipped: nothing new" in t for t in beats)


def test_due_task_forces_a_full_beat_and_is_run_once(make_agent, monkeypatch):
    monkeypatch.setattr(heartbeat_module, "quiet_now", lambda *a: False)
    item = followups.add("Ask how the interview went", (local_now() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M"))
    bot = make_agent("Checked in about the interview.")
    bot.heartbeat.last_full_beat = local_now()
    asyncio.run(bot.heartbeat.beat(bot))
    assert len(bot.client.sent) == 1  # no triage: straight to the full run
    beat_prompt = bot.client.sent[0][-1]["content"]
    assert "Scheduled tasks due now" in beat_prompt and item["id"] in beat_prompt
    assert followups.due_now() == []
    assert committed(bot) == []  # the beat left the conversation alone


def test_each_beat_is_told_what_the_last_one_did(make_agent, monkeypatch):
    monkeypatch.setattr(heartbeat_module, "quiet_now", lambda *a: False)
    monkeypatch.setattr(heartbeat_module, "TRIAGE", False)
    bot = make_agent("Nudged Claude to run the tests.", "Tests green; nothing to send.")
    asyncio.run(bot.heartbeat.beat(bot))
    asyncio.run(bot.heartbeat.beat(bot))
    second = bot.client.sent[1][-1]["content"]
    assert "Your last heartbeat" in second and "Nudged Claude to run the tests." in second
    # Once per beat: the system prompt leaves it out while a beat runs...
    assert "Nudged Claude" not in bot.client.sent[1][0]["content"]
    # ...and a chat still gets it there.
    asyncio.run(bot.chat("what have you been up to?"))
    assert "Tests green; nothing to send." in bot.client.sent[2][0]["content"]
    # A restart remembers it too.
    assert heartbeat_module.Heartbeat().last_full_reply == "Tests green; nothing to send."


def test_unreachable_model_leaves_followups_due(make_agent, monkeypatch):
    monkeypatch.setattr(heartbeat_module, "quiet_now", lambda *a: False)
    followups.add("Check the build", (local_now() - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M"))
    bot = make_agent()

    async def unreachable(*a, **k):
        return None

    monkeypatch.setattr(bot, "call_model", unreachable)
    asyncio.run(bot.heartbeat.beat(bot))
    assert followups.due_now()  # still waiting
    assert not bot.heartbeat._followups_ready()  # but backing off


def test_thinking_is_announced_before_the_reply(make_agent):
    bot = make_agent([tool_call("list_files")], "Here they are.")
    events = []
    asyncio.run(bot.chat("what's in my workspace?", on_event=events.append))
    kinds = [e["type"] for e in events]
    # Once before the tool round, once before the reply, ahead of any text.
    assert [e for e in events if e["type"] == "status"] == [{"type": "status", "text": "thinking"}] * 2
    assert kinds.index("status") < kinds.index("tools")
    assert kinds.index("status", kinds.index("tool_result")) < kinds.index("delta")


def test_each_tool_result_arrives_when_its_call_finishes(make_agent):
    bot = make_agent([tool_call("slow_tool"), tool_call("fast_tool")], "Both done.")
    release = threading.Event()
    events = []

    def slow_tool():
        release.wait(5)
        return "slow result"

    def fast_tool():
        return "fast result"

    functions = {**bot.modes["full"].functions, "slow_tool": slow_tool, "fast_tool": fast_tool}
    bot.modes["full"] = agent_module.ChatMode(
        label="Full agent", model="test-model", schemas=[], functions=functions,
    )

    def on_event(event):
        events.append(event)
        if event["type"] == "tool_result" and event["name"] == "fast_tool":
            release.set()  # the slow call only finishes once the fast one is reported

    reply = asyncio.run(bot.chat("go", on_event=on_event))
    assert reply == "Both done."
    results = [e["name"] for e in events if e["type"] == "tool_result"]
    assert results == ["fast_tool", "slow_tool"]
    # The model still gets the results in call order.
    assert [m["content"] for m in bot.client.sent[1] if m["role"] == "tool"] == ["slow result", "fast result"]


def test_the_system_prompt_is_reread_for_every_chat(make_agent, workspace):
    bot = make_agent("one", "two")
    asyncio.run(bot.chat("hi"))
    (workspace / "CORE_MEMORY.md").write_text("Exam on Friday.", encoding="utf-8")
    asyncio.run(bot.chat("and now?"))
    assert "Exam on Friday." in bot.client.sent[1][0]["content"]
    assert "Exam on Friday." in bot.str_mem.memory[0]["content"]


# ---- proactivity ----

def test_a_promise_with_nothing_booked_is_sent_back_to_be_scheduled(make_agent):
    promise = "Building now. I'll keep an eye on it and let you know when it's done."
    bot = make_agent(promise, [tool_call("schedule", task="Check the build", in_minutes=10)], "ok")
    reply = asyncio.run(bot.chat("kick off the build"))
    assert reply == promise  # the reply the user saw stands
    assert [i["what"] for i in followups.open_items()] == ["Check the build"]
    assert "nothing is booked" in bot.client.sent[1][-1]["content"]
    memory = [m.get("content") or "" for m in committed(bot)]
    assert not any("nothing is booked" in m for m in memory)  # the nudge isn't kept
    assert memory[-1] == promise and memory.count(promise) == 1


def test_no_nudge_for_a_booked_promise_a_plain_reply_or_a_beat(make_agent, monkeypatch):
    bot = make_agent([tool_call("schedule", task="Check the build", in_minutes=10)], "I'll check back in ten.")
    asyncio.run(bot.chat("kick off the build"))
    assert len(bot.client.sent) == 2  # booked in the same exchange: no nudge
    bot = make_agent("The build passed.")
    asyncio.run(bot.chat("did it pass?"))
    assert len(bot.client.sent) == 1
    bot = make_agent("Checked mail. I'll look again next beat.")
    asyncio.run(bot.chat("beat", commit=False))
    assert len(bot.client.sent) == 1  # beats book through their own directive


def test_every_beat_is_told_to_get_something_done(make_agent, monkeypatch):
    monkeypatch.setattr(heartbeat_module, "quiet_now", lambda *a: False)
    monkeypatch.setattr(heartbeat_module, "TRIAGE", False)
    bot = make_agent("Drafted the STAR answers in shared/star.md; next, Matillion prep.")
    asyncio.run(bot.heartbeat.beat(bot))
    prompt = bot.client.sent[0][-1]["content"]
    assert heartbeat_module.BEAT_DIRECTIVE.splitlines()[0] in prompt
    # A chat afterwards knows what the beat did.
    assert "Drafted the STAR answers" in bot.build_system_prompt()


def test_triage_is_biased_to_act():
    prompt = heartbeat_module.TRIAGE_PROMPT
    assert "most beats should be skipped" not in prompt
    assert "not a reason to skip" in prompt and "open work" in prompt


def test_every_advertised_tool_has_a_function_in_its_mode(make_agent):
    """The schemas a mode shows the model and the functions it can run are
    listed separately; one without the other is a tool the model calls and
    gets "no tool named X" for."""
    bot = make_agent()
    for key, mode in bot.modes.items():
        names = [s["function"]["name"] for s in mode.schemas]
        assert len(names) == len(set(names)), f"{key}: duplicate schema names"
        missing = set(names) - set(mode.functions)
        assert not missing, f"{key}: advertised without a function: {sorted(missing)}"
