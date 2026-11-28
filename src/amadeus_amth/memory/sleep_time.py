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
import json

from . import core_memory

# Only the tail of a long day goes in; it is what consolidation hasn't seen.
TRANSCRIPT_CHARS = 30_000

CONSOLIDATE_PROMPT = (
    "You are Amadeus's sleep-time memory process. The user is away, so use the "
    "time the way a person's sleep consolidates their day: re-read what "
    "happened and reorganise what you know, so your next conversation starts "
    "from clean notes instead of raw transcript.\n\n"
    "You are given your CORE MEMORY (a short note pinned into every "
    "conversation) and the CONVERSATION since your last consolidation. Return "
    "JSON with two fields:\n"
    '- "core_memory": the complete rewritten core memory in Markdown, under '
    "{limit} characters. Keep what is still true and matters day to day (who "
    "the user is right now, what they're working towards, upcoming deadlines and "
    "commitments with dates, preferences that shape how you help). Fold in "
    "what the conversation changed. Drop what is finished, past or stale. "
    "Group it under short headings. If nothing changed, return it as it was.\n"
    '- "facts": new durable facts for long-term memory, each one '
    "self-contained sentence that makes sense on its own, dated if "
    "time-bound. Only things worth knowing weeks from now; an empty list is "
    "fine."
)

CONSOLIDATE_FORMAT = {
    "type": "object",
    "properties": {
        "core_memory": {"type": "string"},
        "facts": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["core_memory", "facts"],
}


def _transcript(turns: list[dict]) -> str:
    lines = [
        f"[{t['time']}] {'User' if t['role'] == 'user' else 'Amadeus'}: {t['text']}"
        for t in turns
    ]
    return "\n".join(lines)[-TRANSCRIPT_CHARS:]


async def consolidate(agent, turns: list[dict]) -> str:
    """Consolidate `turns` (chat-log turns) into core and long-term memory.
    Returns a one-line summary of what changed, for the logs and dashboard."""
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
                "content": f"CORE MEMORY:\n{current or '(empty)'}\n\nCONVERSATION:\n{_transcript(turns)}",
            },
        ],
        format=CONSOLIDATE_FORMAT,
    )
    if message is None:
        return "skipped: model unreachable"
    try:
        result = json.loads(message.content)
    except (TypeError, json.JSONDecodeError):
        print(f"[sleep-time] Unreadable consolidation: {message.content!r:.300}")
        return "skipped: the model's answer was not valid JSON"

    new_core = (result.get("core_memory") or "").strip()
    if new_core and new_core != current:
        core_memory.write(new_core)

    added = updated = 0
    for fact in result.get("facts") or []:
        saved = await asyncio.to_thread(agent.lt_mem.save_memory, fact)
        if saved is None:
            continue
        _, replaced = saved
        if replaced:
            updated += 1
        else:
            added += 1

    summary = (
        f"{len(turns)} turns read; core memory "
        f"{'rewritten' if new_core and new_core != current else 'unchanged'}; "
        f"{added} memories added, {updated} updated"
    )
    print(f"[sleep-time] {summary}")
    return summary
