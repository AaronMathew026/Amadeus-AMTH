"""Scheduled tasks: what the agent has booked itself to do later, on its own.

One store for everything with a time attached (tools/heartbeat_tool.py's
schedule / cancel):

  * a one-off, at a time: "ask how the interview went at 15:30", "check the
    build in 20 minutes";
  * a repeating one, every N minutes until cancelled: "read the Claude Code
    session in tmux every 5 minutes and steer it to a production build".

    {"id", "what", "due", "created", "status", "every", "last", "outcome"}

The heartbeat wakes when one falls due (heartbeat.py) and runs a full beat
for it, quiet hours included (send_message still holds non-urgent pushes
back at night). After the beat a one-off is closed, with the beat's log line
as its outcome; a repeating one is rebooked `every` minutes on, with that log
line kept as `last` and handed to its next run, since beats don't keep their
own conversation. Open tasks are listed in the system prompt with their ids,
so a chat knows what is booked and can cancel it.

Stored as JSON in workspace/state/followups.json (the name predates the
merge). Tools run in worker threads, hence the lock.
"""

import json
import secrets
import threading
from datetime import datetime, timedelta

from .clock import coerce, local_now, stamp
from .tools.workspace_tool import WORKSPACE_ROOT

PATH = WORKSPACE_ROOT / "state" / "followups.json"

# Closed tasks are kept this long, for the dashboard, then dropped.
KEEP_CLOSED = timedelta(days=30)
# How many open ones go into the system prompt.
PROMPT_LIMIT = 10
# How much of a run's log line is kept for the next run.
NOTE_CHARS = 600

_lock = threading.Lock()

# Called after any change, from whatever thread made it. The heartbeat sets it
# so a task due before the next beat wakes the loop to re-plan.
on_change = None


def _changed():
    if on_change is not None:
        on_change()


def parse_due(text: str) -> datetime:
    """'2026-12-02 14:00', '2026-12-02T14:00' or '2026-12-02' (09:00), in the
    user's local time."""
    text = (text or "").strip()
    try:
        due = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(
            f"'{text}' is not a date and time like '2026-12-02 14:00'."
        ) from None
    if len(text) <= 10:  # a date alone
        due = due.replace(hour=9, minute=0)
    return coerce(due)


def _load() -> list[dict]:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def _save(items: list[dict]):
    now = local_now()
    keep = [
        item for item in items
        if item["status"] == "open"
        or now - coerce(datetime.fromisoformat(item.get("closed") or item["created"])) < KEEP_CLOSED
    ]
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(keep, indent=2), encoding="utf-8")


def _due(item: dict) -> datetime:
    return coerce(datetime.fromisoformat(item["due"]))


def add(what: str, due: str | datetime, every: int | None = None) -> dict:
    """Book a task for `due`; with `every` (minutes) it repeats until cancelled."""
    what = what.strip()
    if not what:
        raise ValueError("say what to do.")
    when = coerce(due) if isinstance(due, datetime) else parse_due(due)
    item = {
        "id": secrets.token_hex(3),
        "what": what,
        "due": when.isoformat(timespec="minutes"),
        "created": local_now().isoformat(timespec="minutes"),
        "status": "open",
        "every": every or None,
        "last": "",
        "outcome": "",
    }
    with _lock:
        items = _load()
        items.append(item)
        _save(items)
    _changed()
    return item


def resolve(item_id: str, outcome: str = "", reschedule_to: str = "", status: str = "done") -> dict:
    """Close a task (done, or dropped), or move it to a new time."""
    with _lock:
        items = _load()
        item = next((i for i in items if i["id"] == item_id.strip()), None)
        if item is None:
            raise ValueError(f"there is no scheduled task with id '{item_id}'.")
        if reschedule_to:
            item["due"] = parse_due(reschedule_to).isoformat(timespec="minutes")
            item["status"] = "open"
        else:
            item["status"] = status
            item["closed"] = local_now().isoformat(timespec="minutes")
        if outcome:
            item["outcome"] = outcome.strip()
        _save(items)
    _changed()
    return dict(item)


def open_items() -> list[dict]:
    with _lock:
        items = [i for i in _load() if i["status"] == "open"]
    return sorted(items, key=_due)


def all_items() -> list[dict]:
    with _lock:
        return sorted(_load(), key=_due)


def due_now(now: datetime | None = None) -> list[dict]:
    """Open tasks whose time has come."""
    now = now or local_now()
    return [i for i in open_items() if _due(i) <= now]


def mark_ran(ids: list[str], note: str, started: datetime):
    """After the beat that ran them: close one-offs, rebook repeating ones.
    A task the beat itself cancelled or moved (its due now after `started`)
    is left as the agent set it."""
    if not ids:
        return
    now = local_now()
    note = f"{now:%H:%M} {note.strip()[:NOTE_CHARS]}"
    with _lock:
        items = _load()
        for item in items:
            if item["id"] not in ids or item["status"] != "open" or _due(item) > started:
                continue
            if item.get("every"):
                item["due"] = (now + timedelta(minutes=item["every"])).isoformat(timespec="minutes")
                item["last"] = note
            else:
                item["status"] = "done"
                item["closed"] = now.isoformat(timespec="minutes")
                item["outcome"] = item.get("outcome") or note
        _save(items)
    _changed()


def next_due() -> datetime | None:
    """The earliest due time among open tasks."""
    times = [_due(i) for i in open_items()]
    return min(times) if times else None


def describe(item: dict) -> str:
    line = f"[{item['id']}] due {stamp(_due(item))}: {item['what']}"
    if item.get("every"):
        line += f" (repeats every {item['every']} min until cancelled)"
    return line


def prompt_section() -> str:
    items = open_items()
    if not items:
        return ""
    lines = []
    for i in items[:PROMPT_LIMIT]:
        line = f"- {describe(i)}"
        if i.get("last"):
            line += f"\n  Last run: {i['last'][:300]}"
        lines.append(line)
    if len(items) > PROMPT_LIMIT:
        lines.append(f"(+{len(items) - PROMPT_LIMIT} more)")
    return (
        "Your scheduled tasks (schedule / cancel). Each runs as a heartbeat "
        "when due:\n" + "\n".join(lines)
    )
