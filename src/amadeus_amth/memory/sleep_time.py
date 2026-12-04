"""Sleep-time memory consolidation, after Letta's "Sleep-time Compute" paper.

The paper's idea: an agent's idle time is free compute. Instead of only
thinking when a message arrives, a second "sleep-time" pass runs between
conversations, re-reads what happened and reorganises memory ahead of time,
so the next conversation starts with tidy, pre-digested context rather than
raw transcript. The primary agent never waits on it.

Here that pass rides the heartbeat (heartbeat.py). On a beat after the user
has gone quiet, if there is conversation it hasn't seen yet, one model call reads
that conversation next to the current core memory and returns

  * core_memory: the rewritten pinned note (memory/core_memory.py), the
    paper's "learned context": still-true facts kept, new ones folded in,
    finished or stale ones dropped;
  * facts: durable one-liners for long-term memory, which dedupes them
    against what is already stored.

No tools and no tool loop: one structured call, so it is cheap and cannot
wander off doing things while the user is away.
"""

import asyncio
from datetime import date

from .. import deadlines, feedback as feedback_log
from ..structured import parse_json
from . import core_memory

# Only the end of a long stretch goes in: past this, the oldest days are cut
# first.
TRANSCRIPT_CHARS = 30_000

CONSOLIDATE_PROMPT = (
    "You are your own sleep-time memory process. The user is away, so use the "
    "time the way a person's sleep consolidates their day: re-read what "
    "happened and reorganise what you know, so your next conversation starts "
    "from clean notes instead of raw transcript.\n\n"
    "You are given your CORE MEMORY (a short note pinned into every "
    "conversation) and the CONVERSATION since your last consolidation, under a "
    "dated heading for each day, so you can tell when things were said. Return "
    "JSON with two fields:\n"
    '- "core_memory": the complete rewritten core memory in Markdown, under '
    "{limit} characters. Keep what is still true and matters day to day (who "
    "the user is right now, what they're working towards, upcoming deadlines and "
    "commitments with dates, preferences that shape how you help). Weight it "
    "the way your persona files rank things: how the user is doing (sleep, "
    "stress, mood), university deadlines, exams and coursework, placement "
    "steps, and goals or promises they've set themselves. Fold in "
    "what the conversation changed. Drop what is finished, past or stale. "
    "Group it under short headings, one of them \"Open loops\": work in "
    "progress with the next concrete step on each (yours or theirs), promises "
    "you made, and standing orders the user gave you, so your heartbeats know "
    "what to move forward. If nothing changed, return it as it was.\n"
    '- "facts": new durable facts for long-term memory, each one '
    "self-contained sentence that makes sense on its own, dated if "
    "time-bound. Only things worth knowing weeks from now; an empty list is "
    "fine.\n"
    '- "deadlines" (optional): future deadlines and dated events in the '
    'conversation or core memory, each {{"what", "due"}}, with "due" as '
    '"YYYY-MM-DD HH:MM", or "YYYY-MM-DD" when no time was given. A check-in '
    "is booked the day before each. Leave out anything past or uncertain.\n\n"
    "If FEEDBACK is included, it is the user rating your replies. Turn any "
    "lasting lesson in it (length, tone, format, what they found useful) into "
    "a line under a 'How they like replies' heading in core memory, merged "
    "with what is already there."
)

CONSOLIDATE_FORMAT = {
    "type": "object",
    "properties": {
        "core_memory": {"type": "string"},
        "facts": {"type": "array", "items": {"type": "string"}},
        "deadlines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"what": {"type": "string"}, "due": {"type": "string"}},
                "required": ["what", "due"],
            },
        },
    },
    "required": ["core_memory", "facts"],
}


def _heading(day: str) -> str:
    if not day:
        return ""
    try:
        return f"--- {day} ({date.fromisoformat(day):%a}) ---"
    except ValueError:
        return f"--- {day} ---"


def _transcript(turns: list[dict]) -> str:
    """The turns as text, under a heading per day (each turn's "day"). Over
    TRANSCRIPT_CHARS the end is kept: whole days are dropped oldest first, and
    a day kept only in part keeps its heading, so every line can be dated."""
    days: dict[str, list[str]] = {}
    for t in turns:
        days.setdefault(t.get("day") or "", []).append(
            f"[{t['time']}] {'User' if t['role'] == 'user' else 'You'}"
            f"{' (reached out)' if t.get('proactive') else ''}: {t['text']}"
        )
    chunks, budget = [], TRANSCRIPT_CHARS
    for day, lines in reversed(days.items()):
        heading, body = _heading(day), "\n".join(lines)
        prefix = f"{heading}\n" if heading else ""
        if len(prefix) + len(body) <= budget:
            chunks.append(prefix + body)
            budget -= len(prefix) + len(body) + 1  # and the newline joining it
            continue
        room = budget - len(prefix)
        if room > 0:
            chunks.append(prefix + body[-room:])
        break
    return "\n".join(reversed(chunks))


async def consolidate(agent, turns: list[dict], feedback: list[dict] | None = None) -> str:
    """Consolidate `turns` (chat-log turns), and any reply `feedback` given
    since the last pass, into core and long-term memory. Returns a one-line
    summary of what changed, for the logs and dashboard."""
    current = core_memory.read()
    # The persona files (IDENTITY.md, SOUL.md, USER.md) come along like on
    # every other run: who Amadeus is, and who the user is, shapes what is
    # worth remembering.
    instructions = CONSOLIDATE_PROMPT.format(limit=core_memory.CORE_MEMORY_LIMIT)
    persona = agent.persona_text()
    if persona:
        instructions += f"\n\nWho you are, and who the user is:\n{persona}"
    message = await agent.call_model(
        agent.model,
        [
            {"role": "system", "content": instructions},
            {
                "role": "user",
                "content": (
                    f"CORE MEMORY:\n{current or '(empty)'}\n\n"
                    f"CONVERSATION:\n{_transcript(turns) or '(nothing new)'}"
                    + (f"\n\nFEEDBACK:\n{feedback_log.for_prompt(feedback)}" if feedback else "")
                ),
            },
        ],
        format=CONSOLIDATE_FORMAT,
    )
    if message is None:
        return "skipped: model unreachable"
    result = parse_json(message.content)
    if result is None:
        print(f"[sleep-time] Unreadable consolidation: {message.content!r:.300}")
        return "skipped: the model's answer was not valid JSON"

    new_core = str(result.get("core_memory") or "").strip()
    if new_core and new_core != current:
        core_memory.write(new_core)

    added = updated = 0
    facts = result.get("facts")
    for fact in facts if isinstance(facts, list) else []:
        if not isinstance(fact, str) or not fact.strip():
            continue
        saved = await asyncio.to_thread(agent.lt_mem.save_memory, fact)
        if saved is None:
            continue
        _, replaced = saved
        if replaced:
            updated += 1
        else:
            added += 1

    booked = await asyncio.to_thread(deadlines.book, result.get("deadlines"))

    summary = (
        f"{len(turns)} turns read"
        + (f", {len(feedback)} ratings" if feedback else "")
        + "; core memory "
        f"{'rewritten' if new_core and new_core != current else 'unchanged'}; "
        f"{added} memories added, {updated} updated"
        + (f"; {booked} deadline check-in{'s' if booked != 1 else ''} booked" if booked else "")
    )
    print(f"[sleep-time] {summary}")
    return summary
