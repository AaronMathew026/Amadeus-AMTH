"""Check-ins booked a day before the user's deadlines.

Deadlines used to live only as prose in core memory, so whether anyone
noticed one in time depended on a beat happening to read it. Sleep-time
consolidation (memory/sleep_time.py) now also lists the future deadlines it
read about, and book() turns each into one scheduled task (followups.py)
24 hours before it. The morning of the deadline belongs to the morning brief.

A check-in is skipped when it can't help (the deadline is past, the slot is
less than an hour away, or the deadline is more than 30 days out) or is
covered already: booked for this deadline before (open or closed, so a
cancelled one stays cancelled), or a one-off task the agent booked itself
falls due within an hour of it. A deadline that moved drops its old
check-in and books a new one.

Each check-in carries {"name", "due"} under "deadline": the deadline's
normalised text and due time, which is how it is recognised later.
"""

import re
from datetime import datetime, timedelta

from . import followups
from .clock import coerce, local_now, stamp

LEAD = timedelta(hours=24)            # how long before the deadline
MIN_NOTICE = timedelta(minutes=60)    # a slot closer than this is skipped
COVERED_WINDOW = timedelta(minutes=60)
HORIZON = timedelta(days=30)
MAX_PER_PASS = 5
WHAT_CHARS = 200

TASK = (
    "Deadline in 24 h: {what} (due {due}). Check they're on track and help "
    "with the next step; message them only if it helps."
)


def _parse(text) -> datetime | None:
    """'YYYY-MM-DD HH:MM' in the user's time, or 'YYYY-MM-DD', read as 23:59
    (coursework convention: a day-only deadline ends with the day)."""
    text = str(text or "").strip()
    try:
        due = datetime.fromisoformat(text)
    except ValueError:
        return None
    if len(text) <= 10:
        due = due.replace(hour=23, minute=59)
    return coerce(due)


def _name(what: str) -> str:
    return re.sub(r"\W+", " ", what.lower()).strip()


def _due(item: dict) -> datetime:
    return coerce(datetime.fromisoformat(item["due"]))


def book(entries, now: datetime | None = None) -> int:
    """Book check-ins for consolidation's `deadlines` ([{"what", "due"}]);
    returns how many were booked. Anything malformed is ignored."""
    if not isinstance(entries, list):
        return 0
    now = now or local_now()
    booked = 0
    for entry in entries[:MAX_PER_PASS]:
        if not isinstance(entry, dict):
            continue
        what = str(entry.get("what") or "").strip()[:WHAT_CHARS]
        due = _parse(entry.get("due"))
        if not what or due is None or not now < due <= now + HORIZON:
            continue
        name, due_key = _name(what), due.isoformat(timespec="minutes")
        items = followups.all_items()
        ours = [i for i in items if (i.get("deadline") or {}).get("name") == name]
        for old in ours:
            if old["status"] == "open" and old["deadline"]["due"] != due_key:
                followups.resolve(old["id"], outcome=f"deadline moved to {stamp(due)}", status="dropped")
        if any(i["deadline"]["due"] == due_key for i in ours):
            continue
        slot = due - LEAD
        if slot < now + MIN_NOTICE:
            continue
        if any(
            i["status"] == "open" and not i.get("every") and not i.get("deadline")
            and abs(_due(i) - slot) <= COVERED_WINDOW
            for i in items
        ):
            continue
        followups.add(
            TASK.format(what=what, due=stamp(due)), slot,
            deadline={"name": name, "due": due_key},
        )
        booked += 1
    return booked
