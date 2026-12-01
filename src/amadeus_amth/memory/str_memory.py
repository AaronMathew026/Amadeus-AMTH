"""Short-term memory: the running conversation the model is sent every turn.

What goes in, and how big it is allowed to get, decides more about how the
agent behaves than any prompt does, so three rules keep it lean:

  * Size is measured in characters, not messages. The old 30-message window
    let one web_fetch (12k characters) or terminal dump (20k) ride along in
    every request until a condense, and let a tool-heavy exchange push the
    whole conversation out in one go.
  * What is committed is compacted (compact()): tool results and long tool
    arguments are cut to a preview, reasoning ("thinking") is dropped, and a
    message with a big attachment inlined keeps only its opening. The exchange
    in flight still sees everything; the next ones only need to know what
    happened.
  * Condensing summarises the *older* part and keeps the most recent
    exchanges verbatim (about a third of the budget), always cutting at the
    start of an exchange, so the thread the user is in is never reduced to a
    summary mid-conversation.
"""

import asyncio
import json
import os

import ollama

CONDENSE_PROMPT = (
    "Condense the following conversation into one compact briefing for "
    "yourself. Keep: facts about the user and their plans, decisions made, "
    "anything you promised to do or check, tasks still in progress and where "
    "they stand, files you created or changed (with paths), and the tone the "
    "conversation had. Drop greetings, small talk and anything finished that "
    "won't matter again. Write it as notes, not a story. If it starts with an "
    "earlier summary, fold that in."
)

# The whole conversation (everything after the system prompt) is condensed
# once it passes MAX_CHARS; roughly 4 characters to a token.
MAX_CHARS = int(os.getenv("STR_MEMORY_CHARS") or 60_000)
# What condensing leaves verbatim at the end.
KEEP_RECENT_CHARS = MAX_CHARS // 3
# A backstop for many tiny messages.
MAX_MESSAGES = 120

# What compact() keeps of a committed exchange.
TOOL_RESULT_KEEP = 800
TOOL_ARG_KEEP = 400
USER_KEEP = 6000


def size(message: dict) -> int:
    """A message's weight in the budget."""
    total = len(message.get("content") or "")
    if message.get("tool_calls"):
        total += len(json.dumps(message["tool_calls"], default=str))
    return total


def _cut(text: str, keep: int, note: str) -> str:
    if len(text) <= keep:
        return text
    return f"{text[:keep]}\n[… {len(text) - keep} more characters {note}]"


def _compact_call(call):
    call = call if isinstance(call, dict) else call.model_dump(exclude_none=True)
    function = dict(call.get("function") or {})
    arguments = function.get("arguments") or {}
    if isinstance(arguments, dict):
        function["arguments"] = {
            k: (v[:TOOL_ARG_KEEP] + "…[trimmed]" if isinstance(v, str) and len(v) > TOOL_ARG_KEEP else v)
            for k, v in arguments.items()
        }
    return {**call, "function": function}


def compact(message: dict) -> dict:
    """`message` as it is kept in memory once its exchange is over."""
    message = {k: v for k, v in message.items() if k not in ("thinking", "images")}
    role = message.get("role")
    content = message.get("content") or ""
    if role == "tool":
        message["content"] = _cut(content, TOOL_RESULT_KEEP, "trimmed from memory; run the tool again if you need them")
    elif role == "user":
        message["content"] = _cut(content, USER_KEEP, "trimmed from memory; attached files are still in uploads/")
    if message.get("tool_calls"):
        message["tool_calls"] = [_compact_call(c) for c in message["tool_calls"]]
    return message


class STR_Memory():

    def __init__(self, sys_prompt, model, client=None, max_chars: int = MAX_CHARS):
        self.model = model
        self.client = client or ollama.AsyncClient()
        self.max_chars = max_chars
        self.keep_recent_chars = max_chars // 3
        # Serializes commit's append/check: the moment a finished exchange
        # lands must be atomic, so a condense can never slice it and no other
        # writer can interleave its messages.
        self._lock = asyncio.Lock()
        # Held so the background condense isn't garbage-collected mid-flight,
        # and so only one runs at a time.
        self._condense_task = None
        # How many messages after the system prompt the running condense will
        # remove; nothing may delete inside that span meanwhile.
        self._condensing = 0
        self.memory = [{"role": "system", "content": sys_prompt}]

    def conversation_chars(self) -> int:
        return sum(size(m) for m in self.memory[1:])

    def seed(self, messages: list[dict]):
        """Start from earlier conversation (today's chat log, at startup):
        as much of its end as fits in half the budget."""
        kept, total = [], 0
        for message in reversed(messages):
            total += size(message)
            if total > self.max_chars // 2:
                break
            kept.append(message)
        kept.reverse()
        # Start at an exchange boundary, never on a dangling reply.
        while kept and kept[0].get("role") != "user":
            kept.pop(0)
        self.memory[1:1] = kept
        return len(kept)

    def _cut_index(self) -> int:
        """Where condensing should stop: the start of the earliest exchange
        that, with everything after it, fits in keep_recent_chars. If even the
        last exchange is bigger, it is kept whole anyway."""
        starts = [i for i in range(1, len(self.memory)) if self.memory[i].get("role") == "user"]
        if not starts:
            return 1
        cut, tail = starts[-1], sum(size(m) for m in self.memory[starts[-1]:])
        for start in reversed(starts[:-1]):
            span = sum(size(m) for m in self.memory[start:cut])
            if tail + span > self.keep_recent_chars:
                break
            cut, tail = start, tail + span
        return cut

    async def commit(self, exchange: list):
        """Append one finished exchange to the running memory.

        An exchange is the whole span of a single chat() call — user message,
        every tool-call turn and tool result, and the final assistant reply —
        or a message the agent sent unprompted. Committing only finished,
        self-consistent exchanges is what keeps the context valid: concurrent
        chats build on snapshots instead of sharing in-flight turns, and a
        condense can never orphan a tool-call turn a model round-trip is about
        to answer.
        """
        exchange = [compact(m) for m in exchange]
        async with self._lock:
            self.memory.extend(exchange)
            over = self.conversation_chars() > self.max_chars or len(self.memory) > MAX_MESSAGES
            if over and (self._condense_task is None or self._condense_task.done()):
                cut = self._cut_index()
                if cut > 1:
                    # Condensing is a model round-trip, so it runs in the
                    # background instead of delaying this reply.
                    snapshot = self.memory[1:cut]
                    self._condensing = len(snapshot)
                    self._condense_task = asyncio.create_task(self.condense_memory(snapshot))

    def get_memory(self):
        # Copy, not reference: a caller keeps a snapshot while commits land.
        return list(self.memory)

    def drop_last_exchange(self) -> bool:
        """Remove the last exchange (from the last user message on), for a
        regenerated reply. Refused while a condense is summarising it."""
        starts = [i for i in range(1, len(self.memory)) if self.memory[i].get("role") == "user"]
        if not starts or starts[-1] <= self._condensing:
            return False
        del self.memory[starts[-1]:]
        return True

    async def condense_memory(self, snapshot):
        # `snapshot` is the slice commit() captured: summarise exactly that,
        # and later delete exactly that. Commits only ever append, so anything
        # that lands while the round-trip is in flight stays after the summary.
        transcript = "\n".join(
            f"{m.get('role')}: {m.get('content') or ''}"
            + (f" [called {', '.join(c['function']['name'] for c in m['tool_calls'])}]" if m.get("tool_calls") else "")
            for m in snapshot
        )
        try:
            response = await self.client.chat(
                model=self.model,
                messages=[
                    {"role": "system", "content": CONDENSE_PROMPT},
                    {"role": "user", "content": transcript},
                ],
            )
            summary = (response.message.content or "").rsplit("</think>", 1)[-1].strip()
        except Exception as e:
            print(f"Condense memory error: {e}")
            summary = None

        if not summary and self.conversation_chars() < 2 * self.max_chars:
            # No summary (an error, or a thinking model that answered with
            # nothing): keep the messages rather than drop them unsummarised.
            # The next commit is still over budget, so it tries again. Only
            # once memory is twice its budget is the old part dropped anyway,
            # so a model that keeps failing can't let it grow forever.
            print("[memory] Condense produced no summary; keeping the conversation for a retry.")
            self._condensing = 0
            return
        del self.memory[1 : 1 + len(snapshot)]
        self._condensing = 0
        if summary:
            self.memory.insert(
                1,
                {"role": "system", "content": f"Summary of the earlier conversation:\n{summary}"},
            )

    def clear_memory(self):
        # Manual-reset utility. Keeps only the system prompt.
        del self.memory[1:]
