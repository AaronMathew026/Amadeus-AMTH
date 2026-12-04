"""Short-term memory (budget, compaction, condensing, regenerate) and
long-term memory (dedup, browse, edit, forget)."""

import asyncio
import hashlib
import math
from types import SimpleNamespace

from amadeus_amth.memory import str_memory
from amadeus_amth.memory.lt_memory import LongTermMemory
from amadeus_amth.memory.str_memory import STR_Memory, compact
from amadeus_amth.tools import memory_tool


class FakeClient:
    """Stands in for ollama.AsyncClient in condensing."""

    def __init__(self):
        self.calls = []

    async def chat(self, model, messages, **_):
        self.calls.append(messages)
        return SimpleNamespace(message=SimpleNamespace(content="SUMMARY"))


def exchange(n, size=100):
    return [
        {"role": "user", "content": f"q{n} " + "x" * size},
        {"role": "assistant", "content": f"a{n} " + "y" * size},
    ]


# ---- compaction ----

def test_compact_trims_tool_output_args_and_drops_thinking():
    turn = {
        "role": "assistant", "content": "", "thinking": "long reasoning",
        "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "a.md", "content": "z" * 5000}}}],
    }
    kept = compact(turn)
    assert "thinking" not in kept
    args = kept["tool_calls"][0]["function"]["arguments"]
    assert args["path"] == "a.md" and len(args["content"]) < 500

    result = compact({"role": "tool", "tool_name": "web_fetch", "content": "p" * 12_000})
    assert len(result["content"]) < 1000 and "run the tool again" in result["content"]

    short = {"role": "tool", "tool_name": "read_file", "content": "fine"}
    assert compact(short) == short


# ---- condensing ----

def test_condense_keeps_recent_exchanges_verbatim():
    async def run():
        client = FakeClient()
        mem = STR_Memory("SYSTEM", "model", client, max_chars=3000)
        for n in range(20):
            await mem.commit(exchange(n))
            if mem._condense_task:
                await mem._condense_task
        return mem, client

    mem, client = asyncio.run(run())
    assert client.calls, "the budget was passed, so a condense should have run"
    assert mem.memory[0]["content"] == "SYSTEM"
    assert mem.memory[1]["content"].startswith("Summary of the earlier conversation")
    # The last exchange is still there word for word, and the memory fits.
    assert mem.memory[-2]["content"].startswith("q19") and mem.memory[-1]["content"].startswith("a19")
    assert mem.conversation_chars() <= 3000
    # Never cut inside an exchange: after the summary, it starts on a user turn.
    assert mem.memory[2]["role"] == "user"


def test_drop_last_exchange_and_seed():
    async def run():
        mem = STR_Memory("SYSTEM", "model", FakeClient())
        await mem.commit(exchange(1))
        await mem.commit(exchange(2))
        assert mem.drop_last_exchange()
        return mem

    mem = asyncio.run(run())
    assert [m["content"][:2] for m in mem.memory[1:]] == ["q1", "a1"]

    fresh = STR_Memory("SYSTEM", "model", FakeClient())
    kept = fresh.seed([{"role": "assistant", "content": "dangling"}, *exchange(1), *exchange(2)])
    assert kept == 4 and fresh.memory[1]["role"] == "user"


def test_budget_constant_is_sane():
    assert str_memory.MAX_CHARS > str_memory.USER_KEEP


# ---- long-term memory ----

def fake_embed(text):
    """A deterministic unit vector from the words in `text`."""
    vector = [0.0] * 64
    for word in text.lower().split():
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % 64] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


def test_long_term_memory_dedup_edit_forget(tmp_path):
    store = LongTermMemory(path=str(tmp_path / "chroma"), embed_fn=fake_embed)
    first, replaced = store.save_memory("The user's dog is called Milo")
    assert not replaced
    again, replaced = store.save_memory("The user's dog is called Milo")
    assert replaced and again == first
    store.save_memory("Second year starts on September 23rd")
    assert store.count() == 2

    listed = store.list_all()
    assert {m.text for m in listed} == {"The user's dog is called Milo", "Second year starts on September 23rd"}
    assert store.resolve(first[:8]) == first

    edited = store.update(first[:8], "The user's dog is a chorkie called Milo")
    assert edited.text.startswith("The user's dog is a chorkie")
    assert store.get(first).text == edited.text

    tools = memory_tool.build_functions(store)
    found = tools["retrieve_memory"]("dog chorkie Milo")
    assert f"[{first[:8]}]" in found
    assert "Forgotten" in tools["forget_memory"](first[:8])
    assert store.count() == 1
    assert tools["forget_memory"]("nope").startswith("Error")


# ---- core memory versions ----

def test_core_memory_keeps_its_last_ten_versions(workspace):
    from amadeus_amth.memory import core_memory

    for n in range(13):
        core_memory.write(f"version {n}")
    kept = [p.read_text(encoding="utf-8").strip() for p in core_memory.history()]
    # The current text is in CORE_MEMORY.md; the ten before it are kept, oldest first.
    assert kept == [f"version {n}" for n in range(2, 12)]
    assert core_memory.read() == "version 12"
    assert core_memory.CORE_MEMORY_PATH.with_suffix(".md.bak").read_text(encoding="utf-8").strip() == "version 11"


def test_an_unchanged_rewrite_adds_no_version(workspace):
    from amadeus_amth.memory import core_memory

    core_memory.write("same")
    core_memory.write("same")
    core_memory.write("same")
    assert [p.read_text(encoding="utf-8").strip() for p in core_memory.history()] == ["same"]
