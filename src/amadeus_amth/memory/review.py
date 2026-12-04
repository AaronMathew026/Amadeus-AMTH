"""A weekly look over long-term memory for facts that have gone stale.

Long-term memory only ever grows: a near-duplicate replaces its twin when it
is saved, but nothing looks back. "Exam on 2026-11-20" is still recalled in
December. Once a week, on a quiet beat (heartbeat.py), one structured call
reads the memories most likely to be stale (saved over a month ago, or naming
a date already past) and says which it would forget, and why.

A dry run: nothing is deleted. The suggestions are saved to
workspace/state/memory_review.json, with each memory's id and text, for the
user to act on (the dashboard's memory browser deletes by id). Applying them
automatically is a later decision.
"""

import asyncio
import re
from datetime import date, datetime, timedelta

from ..clock import coerce, local_now
from ..state import save_json
from ..structured import parse_json
from ..tools.workspace_tool import WORKSPACE_ROOT

PATH = WORKSPACE_ROOT / "state" / "memory_review.json"

MIN_AGE = timedelta(days=30)   # younger memories are left alone, unless dated in the past
MAX_CANDIDATES = 40            # oldest first

_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")

PROMPT = (
    "You are reviewing your own long-term memory for facts that are no longer "
    "worth keeping. Today is {today}. Each memory below is numbered, with the "
    "date it was saved. Suggest forgetting only a memory that is clearly "
    "stale: an event or deadline that has passed and no longer matters, a "
    "plan or state that later memories or the date show is over, or a "
    "duplicate of another listed memory. Keep anything still true or useful "
    "weeks from now: who the user is, preferences, lasting facts. When in "
    "doubt, keep it.\n"
    'Return JSON: {{"forget": [{{"id": <the number>, "why": "a few words"}}]}}; '
    "an empty list is fine."
)

FORMAT = {
    "type": "object",
    "properties": {
        "forget": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": ["integer", "string"]}, "why": {"type": "string"}},
                "required": ["id", "why"],
            },
        },
    },
    "required": ["forget"],
}


def _saved_at(memory) -> datetime | None:
    try:
        return coerce(datetime.fromisoformat(memory.saved))
    except (TypeError, ValueError):
        return None


def _names_a_past_date(text: str, today: date) -> bool:
    for found in _DATE.findall(text):
        try:
            if date.fromisoformat(found) < today:
                return True
        except ValueError:
            continue
    return False


def candidates(memories, now: datetime) -> list:
    """The memories worth a look: saved over MIN_AGE ago (or with no readable
    save date), or naming a date already past. Oldest first, at most
    MAX_CANDIDATES."""
    def stale(m):
        saved = _saved_at(m)
        return saved is None or now - saved >= MIN_AGE or _names_a_past_date(m.text, now.date())

    picked = [m for m in memories if stale(m)]
    picked.sort(key=lambda m: m.saved or "")
    return picked[:MAX_CANDIDATES]


async def review(agent, now: datetime | None = None) -> str:
    """Run the review and save its suggestions; returns a one-line summary.
    One starting with "skipped" means it didn't run and should be retried."""
    now = now or local_now()
    try:
        memories = await asyncio.to_thread(agent.lt_mem.list_all)
    except Exception as e:  # the store is down, or this agent has none
        return f"skipped: could not list long-term memory ({e!r})"
    picked = candidates(memories, now)
    suggestions = []
    if picked:
        listing = "\n".join(f"[{n}] (saved {(m.saved or '?')[:10]}) {m.text}" for n, m in enumerate(picked))
        message = await agent.call_model(
            agent.model,
            [
                {"role": "system", "content": PROMPT.format(today=now.date().isoformat())},
                {"role": "user", "content": listing},
            ],
            format=FORMAT,
        )
        if message is None:
            return "skipped: model unreachable"
        result = parse_json(message.content)
        if result is None:
            return "skipped: the model's answer was not valid JSON"
        seen = set()
        for entry in result.get("forget") or []:
            if not isinstance(entry, dict):
                continue
            n = str(entry.get("id", "")).strip().strip("[]")
            if not n.isdigit() or int(n) >= len(picked) or n in seen:
                continue
            seen.add(n)
            memory = picked[int(n)]
            suggestions.append({"id": memory.id, "text": memory.text, "why": str(entry.get("why") or "").strip()})
    save_json(PATH, {
        "at": now.isoformat(timespec="minutes"),
        "reviewed": len(picked),
        "total": len(memories),
        "dry_run": True,
        "suggestions": suggestions,
    })
    summary = f"dry run: {len(suggestions)} of {len(picked)} reviewed suggested for forgetting ({len(memories)} in store)"
    print(f"[memory review] {summary}")
    return summary
